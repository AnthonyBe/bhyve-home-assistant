"""Orbit BHyve websocket transport."""

import json
import logging
from asyncio import (
    AbstractEventLoop,
    Event,
    Future,
    TimerHandle,
    ensure_future,
    timeout,
)
from collections.abc import Awaitable, Callable
from math import ceil
from typing import Any

import aiohttp
from aiohttp import ClientWebSocketResponse, WSMsgType

from .const import WEB_HOST
from .errors import WebsocketError
from .redact import redact

_LOGGER = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)

STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_STOPPED = "stopped"

RECONNECT_DELAY = 5
MAX_RECONNECT_DELAY = 300

# Protocol-level ping interval, in seconds. aiohttp closes the connection when
# no pong arrives within half of it, so a connection that silently died is
# noticed and reconnected. The app-level {"event": "ping"} keeps the session
# alive but nothing checks for a reply, so it cannot detect a dead connection.
WS_HEARTBEAT = 30

# How long to wait for the server's goodbye when closing, in seconds. A dead
# connection never gets one, and a new one only starts after this
WS_CLOSE_TIMEOUT = 1

# How long the server has to confirm a command before the connection counts as
# dead, and how long sending can take in all, with a new connection, in seconds
CONFIRM_TIMEOUT = 5
SEND_TIMEOUT = 20

HTTP_SERVER_ERROR_MIN = 500
HTTP_SERVER_ERROR_MAX = 600


# pylint: disable=too-many-instance-attributes
class OrbitWebsocket:
    """
    Websocket transport, session handling, message generation.

    Inspired by https://github.com/Kane610/deconz/blob/master/pydeconz/websocket.py.
    """

    # pylint: disable=too-many-arguments
    def __init__(
        self,
        token: str,
        loop: AbstractEventLoop,
        session: aiohttp.ClientSession,
        url: str,
        async_callback: Callable[[Any], Awaitable[None]],
    ) -> None:
        """Create resources for websocket communication."""
        # Public so the client can hand over a refreshed session token.
        self.token: str = token
        self._loop = loop
        self._session: aiohttp.ClientSession = session
        self._url: str = url
        self._async_callback = async_callback
        self._state: str = STATE_STOPPED

        self._heartbeat_cb: TimerHandle | None = None
        self._heartbeat: int = 25
        self._ws: ClientWebSocketResponse | None = None
        self._closing: bool = False
        self._reconnect_delay: int = RECONNECT_DELAY
        # Keep the delayed retry handle so an integration unload can cancel it.
        self._reconnect_cb: TimerHandle | None = None
        # Set while a connection is ready for commands
        self._connected = Event()
        # Commands waiting to hear that the server has them, by their ping
        self._unconfirmed: dict[bytes, Future[None]] = {}
        # Whether the server has ever answered a ping
        self._answers_pings = False
        self._messages = 0
        # What was last asked of each kind for each device. An older command that
        # is still waiting is not sent if it differs, so a stop is never undone.
        self._latest: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._close_tasks: set[Future[Any]] = set()

    def _confirm_sent(self, ping: bytes) -> None:
        """Tell the command that this ping followed that the server has it."""
        self._answers_pings = True
        future = self._unconfirmed.get(ping)
        if future is not None and not future.done():
            future.set_result(None)

    def _connection_lost(self) -> None:
        """Tell waiting commands that the connection closed."""
        self._connected.clear()
        for future in self._unconfirmed.values():
            if not future.done():
                future.set_exception(ConnectionResetError("Connection lost"))

    def _cancel_heartbeat(self) -> None:
        if self._heartbeat_cb is not None:
            self._heartbeat_cb.cancel()
            self._heartbeat_cb = None

    def _cancel_reconnect(self) -> None:
        if self._reconnect_cb is not None:
            self._reconnect_cb.cancel()
            self._reconnect_cb = None

    def _reset_heartbeat(self) -> None:
        self._cancel_heartbeat()

        when = ceil(self._loop.time() + self._heartbeat)
        self._heartbeat_cb = self._loop.call_at(when, self._send_heartbeat)

    def _send_heartbeat(self) -> None:
        if self._ws is not None and not self._ws.closed:
            # fire-and-forget a task is not perfect but maybe ok for
            # sending ping. Otherwise we need a long-living heartbeat
            # task in the class.
            self._loop.create_task(self._ping())

    async def _ping(self) -> None:
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.send_str(json.dumps({"event": "ping"}))
            except ConnectionResetError:
                _LOGGER.debug("Connection reset while sending ping")
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Error sending ping: %s", err)
            # Keep pinging while the connection is open, even after a failed send.
            if not self._ws.closed:
                self._reset_heartbeat()

    @property
    def state(self) -> str:
        """Returns the state of the websocket."""
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        self._state = value

    def start(self) -> None:
        """Start the websocket."""
        self._cancel_reconnect()
        if self._closing:
            _LOGGER.info("Websocket closed intentionally, not starting")
            return

        if self.state != STATE_RUNNING:
            self.state = STATE_STARTING
        self._loop.create_task(self.running())

    async def running(self) -> None:  # noqa: PLR0912, PLR0915
        """Start websocket connection."""
        background_tasks = set()
        try:
            if self._ws is None or self._ws.closed or self.state != STATE_RUNNING:
                async with self._session.ws_connect(
                    self._url,
                    origin=WEB_HOST,
                    headers={"User-Agent": _USER_AGENT},
                    heartbeat=WS_HEARTBEAT,
                    timeout=aiohttp.ClientWSTimeout(ws_close=WS_CLOSE_TIMEOUT),
                    # Pongs confirm commands, and autoping would hide them
                    autoping=False,
                ) as self._ws:
                    if self._closing:
                        # stop() ran while this was connecting, when there was
                        # nothing for it to close. Leaving the block closes it.
                        _LOGGER.debug("Websocket stopped while connecting")
                        return

                    _LOGGER.info("Authenticating websocket")
                    await self._ws.send_str(
                        json.dumps(
                            {
                                "event": "app_connection",
                                "orbit_session_token": self.token,
                            }
                        )
                    )

                    # The pong shows that this server can confirm commands
                    await self._ws.ping(b"connected")

                    _LOGGER.info("Websocket connected")

                    self._reset_heartbeat()
                    # The endpoint recovered; future disconnects should retry quickly.
                    self._reconnect_delay = RECONNECT_DELAY

                    self.state = STATE_RUNNING
                    self._connected.set()

                    while True:
                        if self.state == STATE_STOPPED:
                            _LOGGER.debug("Websocket is stopped, exiting loop")
                            break

                        msg = await self._ws.receive()

                        if msg.type == WSMsgType.PING:
                            await self._ws.pong(msg.data)

                        elif msg.type == WSMsgType.PONG:
                            self._confirm_sent(bytes(msg.data))

                        elif msg.type == WSMsgType.TEXT:
                            # Only traffic postpones the keepalive. Re-arming it on
                            # a close or error left a timer behind after stop().
                            self._reset_heartbeat()
                            data = self._parse(msg.data)
                            if data is None:
                                continue
                            self._log_message(data)
                            task = ensure_future(self._async_callback(data))
                            # Add task to the set to create a strong reference, and
                            # discard when finished so it can be garbage collected
                            background_tasks.add(task)
                            task.add_done_callback(background_tasks.discard)

                        elif msg.type == WSMsgType.CLOSE:
                            _LOGGER.debug("Websocket received CLOSE message, ignoring")
                            break

                        elif msg.type == WSMsgType.CLOSING:
                            _LOGGER.debug("Websocket given up, reconnecting")
                            break

                        elif msg.type == WSMsgType.CLOSED:
                            _LOGGER.error("websocket connection closed")
                            break

                        elif msg.type == WSMsgType.ERROR:
                            _LOGGER.error(
                                "websocket error: %s", self._ws.exception() or "Unknown"
                            )
                            break

                    if self._ws.closed:
                        _LOGGER.info("Websocket closed? %s", self._ws.closed)
                        self._cancel_heartbeat()
                        self.state = STATE_STOPPED

                    if self._ws.exception():
                        _LOGGER.warning(
                            "Websocket exception: %s", self._ws.exception() or "Unknown"
                        )
                        self.state = STATE_STOPPED

        except aiohttp.ClientResponseError as err:
            if HTTP_SERVER_ERROR_MIN <= err.status < HTTP_SERVER_ERROR_MAX:
                _LOGGER.warning(
                    "Orbit websocket endpoint returned HTTP %s; retrying with backoff",
                    err.status,
                )
            else:
                _LOGGER.error("Unexpected websocket HTTP error %s", err)  # noqa: TRY400
            self.state = STATE_STOPPED
            self.retry()

        except aiohttp.ClientConnectorError:
            _LOGGER.warning("Client connection error; state: %s", self.state)
            self.state = STATE_STOPPED
            self.retry()

        # pylint: disable=broad-except
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Unexpected error %s", err)  # noqa: TRY400
            self.state = STATE_STOPPED
            self.retry()

        else:
            if self._closing:
                _LOGGER.info("Websocket closed intentionally, not reconnecting")
            else:
                _LOGGER.info("Reconnecting websocket; state: %s", self.state)
                self.retry()

        finally:
            if self._ws is None or self._ws.closed:
                self._connection_lost()

    @staticmethod
    def _log_message(data: dict[str, Any]) -> None:
        """Log a message, without personal details or its long watering plan."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        program = data.get("program")
        if isinstance(program, dict) and "watering_plan" in program:
            data = {**data, "program": {**program, "watering_plan": "<removed>"}}
        _LOGGER.debug("msg received:\n%s", json.dumps(redact(data), indent=2))

    @staticmethod
    def _parse(text: str) -> dict[str, Any] | None:
        """Return a message's data, or None for one that isn't a JSON object."""
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            # Skip it: raising would drop a connection that still works
            _LOGGER.debug("Ignoring a websocket message that isn't a JSON object")
            return None
        return data

    async def stop(self) -> None:
        """Close websocket connection."""
        _LOGGER.info("Closing websocket connection; state: %s --> STOPPED", self.state)
        self._closing = True
        self.state = STATE_STOPPED
        self._cancel_heartbeat()
        self._cancel_reconnect()
        # Wake the commands waiting for a connection, as none is coming
        self._connected.set()
        if self._ws is not None:
            await self._ws.close()

    def retry(self) -> None:
        """Retry to connect to Orbit."""
        if self._closing:
            _LOGGER.info("Websocket closed intentionally, not scheduling reconnect")
            return

        if self.state != STATE_STARTING:
            _LOGGER.info(
                "Reconnecting to Orbit in %i; state: %s",
                self._reconnect_delay,
                self.state,
            )
            self.state = STATE_STARTING
            # Track the delayed start so stop() can prevent stale reconnects.
            self._reconnect_cb = self._loop.call_later(
                self._reconnect_delay, self.start
            )
            self._reconnect_delay = min(
                self._reconnect_delay * 2,
                MAX_RECONNECT_DELAY,
            )
        else:
            _LOGGER.info("Ignoring websocket retry; state: %s", self.state)

    async def send(self, payload: dict[str, Any]) -> None:
        """
        Send a command, and wait until the server has it.

        A connection can be dead for a while before anything notices. Writing to
        it works, but the command is lost. So a ping follows each command: the
        server answers in order, so its pong means the command arrived too. If
        none comes, the command goes out once more on a new connection.

        A command can arrive twice if only its pong was lost. That starts the
        same watering again, seconds later. A command that a newer one for the
        device has replaced is not sent again, as that could undo a stop.

        Raises WebsocketError when the command could not be sent, so callers
        do not report it as sent when it was dropped.
        """
        self._messages += 1
        ping = str(self._messages).encode()
        # Watering and the device's auto or off mode use the same event, but
        # don't replace each other
        kind = (
            payload.get("device_id"),
            payload.get("event"),
            payload.get("mode") == "manual",
        )
        request = {key: item for key, item in payload.items() if key != "timestamp"}
        self._latest[kind] = request
        text = json.dumps(payload)

        try:
            async with timeout(SEND_TIMEOUT):
                for _ in range(2):
                    if not self._closing:
                        await self._connected.wait()
                    if self._closing:
                        msg = "The connection to B-hyve was closed"
                        raise WebsocketError(msg)
                    if self._latest[kind] != request:
                        msg = "A newer command replaced it"
                        raise WebsocketError(msg)
                    if await self._send_confirmed(text, ping):
                        return
        except TimeoutError as err:
            msg = "There is no connection to B-hyve"
            raise WebsocketError(msg) from err

        msg = "The connection to B-hyve was lost twice"
        raise WebsocketError(msg)

    async def _send_confirmed(self, text: str, ping: bytes) -> bool:
        """Send text, and return whether the server has it."""
        ws = self._ws
        if ws is None:
            return False

        confirmed: Future[None] = Future()
        self._unconfirmed[ping] = confirmed
        try:
            await ws.send_str(text)
            await ws.ping(ping)
            async with timeout(CONFIRM_TIMEOUT):
                await confirmed
        except TimeoutError:
            if not self._answers_pings:
                _LOGGER.warning("B-hyve doesn't confirm commands, so one may be lost")
                return True
            _LOGGER.info("No answer from B-hyve, so reconnecting")
        except (aiohttp.ClientError, ConnectionError) as err:
            _LOGGER.info("Connection lost while sending a command: %s", err)
        else:
            return True
        finally:
            del self._unconfirmed[ping]

        self._give_up(ws)
        return False

    def _give_up(self, ws: ClientWebSocketResponse) -> None:
        """
        Close a dead connection, so that the receive loop makes a new one.

        Closing wakes the loop, but then waits for an answer from the server, so
        it runs by itself.
        """
        if self._ws is ws:
            self._connected.clear()
        if not ws.closed:
            task = ensure_future(ws.close())
            self._close_tasks.add(task)
            task.add_done_callback(self._close_tasks.discard)
