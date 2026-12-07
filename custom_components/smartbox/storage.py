"""Adapter mapping for the neutral storage semantics.

The decoded storage rules live in ``smartbox.device.storage``; this module
maps its neutral intents to Home Assistant's ``HVACMode``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.climate import HVACMode  # type: ignore[attr-defined]
from smartbox.device.storage import (
    available_modes as _available_modes,
    current_mode as _current_mode,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


def available_modes(
    node_type: str, pid: str | None, setup: Mapping[str, object]
) -> list[HVACMode]:
    """Return the HA modes the app exposes for this storage controller."""
    return [
        HVACMode(intent.value) for intent in _available_modes(node_type, pid, setup)
    ]


def current_mode(
    node_type: str,
    pid: str | None,
    setup: Mapping[str, object],
    status: Mapping[str, object],
) -> HVACMode | None:
    """Return the app's current storage mode as an HA mode."""
    intent = _current_mode(node_type, pid, setup, status)
    return HVACMode(intent.value) if intent is not None else None


__all__ = [
    "available_modes",
    "current_mode",
]
