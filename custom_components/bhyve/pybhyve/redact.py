"""Hide personal details in data written to the log."""

from typing import Any

from .const import TO_REDACT

REDACTED = "**REDACTED**"


def redact(data: Any) -> Any:
    """Return a copy of the data with the values of private keys hidden."""
    if isinstance(data, dict):
        return {
            key: REDACTED if key in TO_REDACT and value else redact(value)
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [redact(item) for item in data]
    return data
