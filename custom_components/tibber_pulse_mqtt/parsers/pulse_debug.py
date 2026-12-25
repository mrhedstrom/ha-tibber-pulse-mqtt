from __future__ import annotations

import json

# Plain-text messages the Pulse itself publishes on its data topic, for example
# "Debug: No HAN data", "Debug: Reboot reason 7" and "Hello". They carry no meter data.
PULSE_DEBUG_PREFIX = "Debug:"
PULSE_HELLO = "Hello"

MAX_PULSE_DEBUG_LENGTH = 200


def parse_pulse_debug_text(payload: bytes) -> str | None:
    """Return the text of a Pulse debug message, or None if the payload is something else.

    The match is strict: the whole payload must be short printable text that starts
    with ``Debug:`` or is exactly ``Hello``, so binary frames never match.
    """
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        return None
    if len(payload) > MAX_PULSE_DEBUG_LENGTH + 2:
        return None

    try:
        text = bytes(payload).decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        return None

    if not text or len(text) > MAX_PULSE_DEBUG_LENGTH or not text.isprintable():
        return None
    if text == PULSE_HELLO or text.startswith(PULSE_DEBUG_PREFIX):
        return text
    return None


def parse_batching_answer(payload: bytes) -> bool | None:
    """Read the answer to ``batching_enable`` and ``batching_disable``.

    It is JSON such as ``{"batching": "enabled"}``; the answer to ``batching_disable`` also
    has the timeout. Returns True for enabled, False for disabled (paused) and None if the
    payload is something else.
    """
    if not payload.startswith(b"{") or len(payload) > MAX_PULSE_DEBUG_LENGTH:
        return None
    try:
        answer = json.loads(payload)
    except ValueError:
        return None
    return {"enabled": True, "disabled": False}.get(str(answer.get("batching")))
