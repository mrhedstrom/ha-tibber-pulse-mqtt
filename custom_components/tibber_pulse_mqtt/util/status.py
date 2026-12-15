"""Case-insensitive access to the fields of a Pulse STATUS message.

Pulse firmware versions do not agree on the case of the STATUS keys: most send ``ID``,
``Build`` and ``Hw``, while a Pulse KM (firmware 171-bf0ceecb) sends ``id``. The STATUS
data itself is kept as received; only the lookups ignore case.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def status_get(status: Mapping[str, Any] | None, *names: str) -> Any:
    """Return the first non-empty STATUS value among ``names``, ignoring key case.

    ``names`` are tried in order, so ``status_get(status, "hwmodel", "Hw")`` prefers
    ``hwmodel`` and falls back to ``Hw``. Returns None when none of them has a value.
    """
    if not status:
        return None
    lowered = {str(key).casefold(): value for key, value in status.items()}
    for name in names:
        value = lowered.get(name.casefold())
        if value:
            return value
    return None


def filter_status(status: Mapping[str, Any] | None, allowed: Iterable[str]) -> dict[str, Any]:
    """Return the STATUS fields named in ``allowed``, ignoring key case.

    The result uses the spelling from ``allowed`` so attribute names stay the same
    whatever case the firmware sends.
    """
    if not status:
        return {}
    canonical = {name.casefold(): name for name in allowed}
    return {
        canonical[str(key).casefold()]: value
        for key, value in status.items()
        if str(key).casefold() in canonical
    }
