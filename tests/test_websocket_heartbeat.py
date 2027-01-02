"""
Test that a websocket connection that died is noticed, and loses no command.

These run the real OrbitWebsocket and aiohttp client against a real aiohttp
websocket server on localhost. A server that stops answering protocol pings
stands in for a connection that died without closing (for example after a
network or cloud outage): before the heartbeat, receive() waited on it forever
and live updates stopped until Home Assistant restarted.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.bhyve.pybhyve import websocket as websocket_module
from custom_components.bhyve.pybhyve.errors import WebsocketError
from custom_components.bhyve.pybhyve.websocket import OrbitWebsocket

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

HEARTBEAT = 0.5


class FakeOrbitEvents:
    """A websocket endpoint that records each connection's handshake."""

    def __init__(self, *, answer_pings: bool, lose: int = 0, die: int = 0) -> None:
        """
        Initialize; with answer_pings False the server ignores pings.

        The first "lose" connections break when a command arrives, before the
        server has read it. The first "die" ones stop answering once connected,
        without closing.
        """
        self.answer_pings = answer_pings
        self.lose = lose
        self.die = die
        self.handshakes: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.heartbeat: float | None = None
        self.gone = asyncio.Event()

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        """Accept a connection and read until it closes."""
        ws = web.WebSocketResponse(autoping=self.answer_pings, heartbeat=self.heartbeat)
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(msg.data)
                if data.get("event") == "app_connection":
                    self.handshakes.append(data)
                    if len(self.handshakes) <= self.die:
                        await ws.pong(b"connected")
                        await self.gone.wait()
                        break
                elif data.get("event") != "ping":
                    if len(self.handshakes) <= self.lose:
                        assert request.transport is not None
                        request.transport.abort()
                        break
                    self.commands.append(data)
        return ws


@pytest.fixture
async def connect(
    socket_enabled: None,  # noqa: ARG001
) -> AsyncIterator[Any]:
    """Return a function that runs OrbitWebsocket against a local server."""
    servers: list[TestServer] = []
    sessions: list[aiohttp.ClientSession] = []
    sockets: list[OrbitWebsocket] = []

    async def _connect(events: FakeOrbitEvents) -> OrbitWebsocket:
        app = web.Application()
        app.router.add_get("/v1/events", events.handle)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        session = aiohttp.ClientSession()
        sessions.append(session)
        orbit = OrbitWebsocket(
            token="token",
            loop=asyncio.get_running_loop(),
            session=session,
            url=str(server.make_url("/v1/events")).replace("http", "ws", 1),
            async_callback=AsyncMock(),
        )
        sockets.append(orbit)
        orbit.start()
        return orbit

    with (
        patch.object(websocket_module, "WS_HEARTBEAT", HEARTBEAT),
        patch.object(websocket_module, "RECONNECT_DELAY", 0.05),
        patch.object(websocket_module, "WS_CLOSE_TIMEOUT", 0.1),
    ):
        yield _connect
        for orbit in sockets:
            await asyncio.wait_for(orbit.stop(), 1)
        # aiohttp may schedule one last heartbeat check while a connection is
        # closing; it finds the connection closed and stops. Let it run out.
        await asyncio.sleep(HEARTBEAT * 3)
        for session in sessions:
            await session.close()
        for server in servers:
            await server.close()


async def wait_for(condition: Any, within: float = 5.0) -> None:
    """Wait until condition() is true, or fail."""
    async with asyncio.timeout(within):
        while not condition():  # noqa: ASYNC110 - polling server-side state
            await asyncio.sleep(0.02)


async def test_silent_connection_is_replaced(connect: Any) -> None:
    """A connection whose pings go unanswered is closed and reconnected."""
    events = FakeOrbitEvents(answer_pings=False)

    await connect(events)
    await wait_for(lambda: len(events.handshakes) >= 2)

    # Each new connection authenticates again with the session token.
    assert events.handshakes[1] == {
        "event": "app_connection",
        "orbit_session_token": "token",
    }


async def test_healthy_connection_is_kept(connect: Any) -> None:
    """A connection that answers pings stays up across many heartbeats."""
    events = FakeOrbitEvents(answer_pings=True)

    orbit = await connect(events)
    await wait_for(lambda: len(events.handshakes) == 1)
    await asyncio.sleep(HEARTBEAT * 4)

    assert len(events.handshakes) == 1
    assert orbit.state == websocket_module.STATE_RUNNING


WATER = {"event": "change_mode", "device_id": "1", "mode": "manual"}
START = {**WATER, "stations": [{"run_time": 5}]}
STOP = {**WATER, "stations": []}
MODE_OFF = {"event": "change_mode", "device_id": "1", "mode": "off"}
RAIN_DELAY = {"event": "rain_delay", "device_id": "1", "delay": 24}


async def running(connect: Any, **kwargs: Any) -> tuple[FakeOrbitEvents, Any]:
    """Return a server, and a websocket connected to it."""
    events = FakeOrbitEvents(**{"answer_pings": True, **kwargs})
    orbit = await connect(events)
    await wait_for(orbit._connected.is_set)
    await asyncio.sleep(0.05)
    return events, orbit


async def test_command_is_confirmed(connect: Any) -> None:
    """Sending waits until the server has the command, and sends it only once."""
    events, orbit = await running(connect)

    await orbit.send(START)

    assert events.commands == [START]
    assert len(events.handshakes) == 1


async def test_command_on_a_broken_connection_is_sent_again(connect: Any) -> None:
    """Commands sent as the connection breaks go out on the next one, in order."""
    events, orbit = await running(connect, lose=1)

    await asyncio.gather(orbit.send(START), orbit.send(RAIN_DELAY))

    assert len(events.handshakes) == 2
    assert events.commands == [START, RAIN_DELAY]


async def test_command_on_a_silently_dead_connection_is_sent_again(
    connect: Any,
) -> None:
    """A connection that doesn't confirm a command is replaced straight away."""
    with patch.object(websocket_module, "CONFIRM_TIMEOUT", 0.1):
        events, orbit = await running(connect, die=1)

        # aiohttp's heartbeat alone takes longer to notice
        async with asyncio.timeout(HEARTBEAT):
            await orbit.send(START)

    assert len(events.handshakes) == 2
    assert events.commands == [START]
    events.gone.set()


@pytest.mark.parametrize("fault", ["lose", "die"])
async def test_command_lost_twice_fails(connect: Any, fault: str) -> None:
    """A command that is lost again is reported, not tried for ever."""
    with patch.object(websocket_module, "CONFIRM_TIMEOUT", 0.1):
        events, orbit = await running(connect, **{fault: 99})

        with pytest.raises(WebsocketError, match="lost twice"):
            await orbit.send(START)

    assert events.commands == []
    events.gone.set()


async def test_stop_replaces_a_start_that_was_lost(connect: Any) -> None:
    """Watering doesn't start after the user has stopped it."""
    events, orbit = await running(connect, lose=1)
    start = asyncio.create_task(orbit.send(START))
    await wait_for(lambda: not orbit._connected.is_set())

    await orbit.send(STOP)

    with pytest.raises(WebsocketError, match="newer command replaced it"):
        await start
    assert events.commands == [STOP]


@pytest.mark.parametrize(
    "commands",
    [
        pytest.param([{**STOP, "timestamp": 1}, {**STOP, "timestamp": 2}], id="same"),
        pytest.param([MODE_OFF, STOP], id="mode and stop"),
        pytest.param([STOP, {**START, "device_id": "2"}], id="other device"),
    ],
)
async def test_commands_that_agree_are_all_sent(
    connect: Any, commands: list[dict[str, Any]]
) -> None:
    """
    Only a command that asks for something else replaces an older one.

    Closing two zones of a timer sends the same stop twice, for example.
    """
    events, orbit = await running(connect, lose=1)

    await asyncio.gather(*(orbit.send(command) for command in commands))

    assert events.commands == commands


async def test_command_fails_without_a_new_connection(connect: Any) -> None:
    """A command is reported as failed if the connection doesn't come back."""
    _, orbit = await running(connect, lose=99)

    with (
        patch.object(orbit, "retry"),
        patch.object(websocket_module, "SEND_TIMEOUT", 0.3),
        pytest.raises(WebsocketError, match="no connection to B-hyve"),
    ):
        await orbit.send(START)


async def test_unloading_ends_a_waiting_command(connect: Any) -> None:
    """A command doesn't wait for a connection that will never come."""
    _, orbit = await running(connect, lose=99)
    with patch.object(orbit, "retry"):
        command = asyncio.create_task(orbit.send(START))
        await wait_for(lambda: not orbit._connected.is_set())
        await orbit.stop()

        async with asyncio.timeout(1):
            with pytest.raises(WebsocketError, match="was closed"):
                await command
            with pytest.raises(WebsocketError, match="was closed"):
                await orbit.send(START)


async def test_server_that_never_confirms(
    connect: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """If the server never answers pings, commands still work, with a warning."""
    with patch.object(websocket_module, "CONFIRM_TIMEOUT", 0.1):
        events, orbit = await running(connect, answer_pings=False)

        await orbit.send(START)

    assert events.commands == [START]
    assert len(events.handshakes) == 1
    assert "doesn't confirm commands" in caplog.text


async def test_server_pings_are_answered(connect: Any) -> None:
    """A ping from the server gets its pong, so the server keeps the connection."""
    events = FakeOrbitEvents(answer_pings=True)
    events.heartbeat = HEARTBEAT
    orbit = await connect(events)
    await wait_for(lambda: len(events.handshakes) == 1)
    await asyncio.sleep(HEARTBEAT * 4)

    assert len(events.handshakes) == 1
    assert orbit.state == websocket_module.STATE_RUNNING
