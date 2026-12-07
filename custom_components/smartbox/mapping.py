"""Wire mapping helpers: the status/setup-shaped rules the entities share.

Pure functions the platforms call at runtime: the setpoint/mode/preset decision,
schedule normalization and slot math, RTC and boost time decoding, unit
resolution. Single-source, so the same conversion is
not re-implemented per platform, with the wire rules cited from
``docs/api-contract.md``. The one side effect is
:func:`warn_unknown_once`, the bounded warning entity properties use for an
unmodelled wire value.

The write decisions return an INTENT (which named operation, with domain
values), not a wire body: the body belongs to
:mod:`smartbox.protocol.writes`, which owns every wire shape the API accepts.

Entity availability gates live in :mod:`custom_components.smartbox.identity`:
they run on the discovery identity objects, not on wire dicts.
"""

from functools import lru_cache
import logging
from typing import TYPE_CHECKING, Any, Literal

# HA's component root re-exports these public names without __all__;
# mypy strict's no_implicit_reexport cannot see that re-export.
from homeassistant.components.climate import (  # type: ignore[attr-defined]
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.util import dt as dt_util
from smartbox.device.profile import is_htr_mod_node
from smartbox.device.schedule import (
    boost_end_datetime as _boost_end_datetime,
    current_prog_profile as _current_prog_profile,
    next_prog_change as _next_prog_change,
    rtc_time_to_datetime as _rtc_time_to_datetime,
)
from smartbox.device.setpoint import (
    htr_mod_setpoint_limits as _htr_mod_setpoint_limits,
    is_node_off,
    target_temperature as _target_temperature,
)
from smartbox.device.storage import StorageActivity, storage_activity
from smartbox.protocol.values import bounded_repr

from .const import (
    GITHUB_ISSUES_URL,
    PRESET_FROST,
    PRESET_SCHEDULE,
    PRESET_SELF_LEARN,
    SmartboxNodeType,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from smartbox.device import HtrModPolicy

_LOGGER = logging.getLogger(__name__)

ProgDict = dict[str, list[int]]


@lru_cache(maxsize=32)
def _warn_unknown(kind: str, value: str) -> None:
    """Log one unknown wire value, bounded so a firmware loop cannot flood."""
    _LOGGER.warning(
        "Unknown smartbox %s %s - please report to %s",
        kind,
        value,
        GITHUB_ISSUES_URL,
    )


def warn_unknown_once(kind: str, value: object) -> None:
    """Log an unmodelled wire value once per distinct value.

    Modes and ``selected_temp`` are evaluated on every state write, so logging
    each time would flood the log while the firmware keeps reporting the same
    unmodelled value. The cache is bounded: a new value still warns, and an old
    one warns again after eviction.
    """
    _warn_unknown(kind, bounded_repr(value))


def get_temperature_unit(status: dict[str, Any]) -> UnitOfTemperature | None:
    """Get the unit of temperature; an unknown/ill-typed value reads as None.

    Entity properties call this while rendering state, so malformed
    server data must not raise there; the caller falls back to Celsius.
    """
    if "units" not in status:
        return None
    unit = status["units"]
    if unit == "C":
        return UnitOfTemperature.CELSIUS
    if unit == "F":
        return UnitOfTemperature.FAHRENHEIT
    return None


def rtc_time_to_datetime(rtc: dict[str, Any] | None) -> datetime | None:
    """Convert a device RTC payload into a local datetime, or None.

    The zero-indexed month and the malformed-value rule live in
    ``smartbox.device.schedule``; Home Assistant's default timezone is the
    local frame here.
    """
    return _rtc_time_to_datetime(rtc, dt_util.DEFAULT_TIME_ZONE)


def get_boost_end_datetime(
    boost_end_min: int,
    boost_end_day: int | None = None,
    *,
    now: datetime | None = None,
) -> datetime | None:
    """Return the local datetime at which the node boost ends.

    ``boost_end_day`` is the end weekday and every client ignores it; it stays
    in the signature for callers that still pass it.
    """
    del boost_end_day
    return _boost_end_datetime(boost_end_min, now if now is not None else dt_util.now())


def check_status_key(key: str, node_type: str, status: dict[str, Any]) -> None:
    """Raise KeyError for a required status key (report-link message).

    Cross-module contract: climate.py imports this for its preset gates.
    """
    if key not in status:
        # keep the key + node identity; never embed the status dict
        # (server-controlled, can be huge)
        msg = (
            f"'{key}' not found in {node_type} - please report to {GITHUB_ISSUES_URL}."
        )
        raise KeyError(msg)


def get_target_temperature(
    node_type: str,
    status: dict[str, Any],
    prog: ProgDict | None = None,
    model_code: str | None = None,
) -> float | None:
    """Get the target temperature, or None when the node has none.

    The wire rules live in ``smartbox.device.setpoint``; a missing or
    unmodelled status key keeps the integration's report link, because it
    means the vendor sent a shape we do not know yet.
    """
    try:
        return _target_temperature(
            node_type, status, prog, model_code, now=dt_util.now()
        )
    except KeyError as err:
        detail = err.args[0] if err.args else "status"
        msg = f"{detail} for {node_type} - please report to {GITHUB_ISSUES_URL}"
        raise KeyError(msg) from err


def htr_mod_setpoint_limits(
    status: dict[str, Any], policy: HtrModPolicy
) -> tuple[float, float] | None:
    """Return the editable setpoint range for the selected profile."""
    return _htr_mod_setpoint_limits(status, policy)


def _htr_model_code(model_code: str | None) -> str | None:
    """Normalize the entity's product code the way the PID decoder does."""
    return model_code.strip().upper() if model_code else None


def _is_htr_mod(node_type: str, model_code: str | None) -> bool:
    """Whether the node uses htr_mod control.

    The htr_mod wire keeps its historical surface before the PID arrives;
    ``0A`` is htr_mod on any wire, while ``FF`` is htr_mod only on that wire.
    """
    return is_htr_mod_node(_htr_model_code(model_code), node_type)


def acm_activity(status: Mapping[str, Any], pid: str | None) -> StorageActivity | None:
    """Return the neutral storage activity; controller rules live in the library."""
    return storage_activity(SmartboxNodeType.ACM, pid, status)


def get_hvac_mode(
    node_type: str,
    status: dict[str, Any],
    model_code: str | None = None,
) -> HVACMode | None:
    """Get the mode of HVAC."""
    if status.get("boost", False):
        return HVACMode.HEAT
    check_status_key("mode", node_type, status)
    if is_node_off(node_type, status, _htr_model_code(model_code)):
        return HVACMode.OFF
    mode = status["mode"]
    mapped = (
        {
            "manual": HVACMode.HEAT,
            "auto": HVACMode.AUTO,
            "modified_auto": HVACMode.AUTO,
            "self_learn": HVACMode.AUTO,
            "presence": HVACMode.AUTO,
            # Vendor-app modes this integration does not model: keep the
            # entity usable rather than raising while a vendor-app change
            # lands.
            "easy": HVACMode.HEAT,
            "setback": HVACMode.HEAT,
        }.get(mode)
        if isinstance(mode, str)
        else None
    )
    if mapped is not None:
        return mapped
    # A firmware mode this integration does not model: keep the entity usable
    # and report it once, instead of raising from every state write. The
    # isinstance guard above also keeps an ill-typed mode from raising out of
    # the property.
    warn_unknown_once("node mode", mode)
    return None


_HVAC_MODE_TO_NEUTRAL: dict[str, str] = {
    "off": "off",
    "heat": "manual",
    "auto": "auto",
}
_PRESET_TO_COMMAND: dict[str, tuple[Literal["mode", "profile"], str]] = {
    PRESET_SCHEDULE: ("mode", "auto"),
    PRESET_SELF_LEARN: ("mode", "self_learn"),
    PRESET_ACTIVITY: ("mode", "presence"),
    PRESET_COMFORT: ("profile", "comfort"),
    PRESET_ECO: ("profile", "eco"),
    PRESET_FROST: ("profile", "frost"),
}


def hvac_mode_to_neutral(hvac_mode: str) -> str:
    """Translate a Home Assistant HVACMode onto its neutral domain mode."""
    mode = _HVAC_MODE_TO_NEUTRAL.get(str(hvac_mode))
    if mode is None:
        msg = f"Unsupported hvac mode {hvac_mode}"
        raise ValueError(msg)
    return mode


def preset_mode_command(
    node_type: str,
    preset_mode: str,
    model_code: str | None = None,
) -> tuple[Literal["mode", "profile"], str]:
    """Translate an HA preset onto a neutral ``("mode" | "profile", name)`` command."""
    if not _is_htr_mod(node_type, model_code):
        msg = f"{node_type} nodes do not support preset {preset_mode}"
        raise ValueError(msg)
    # PRESET_HOME and PRESET_AWAY are not handled via status updates
    if preset_mode in (PRESET_HOME, PRESET_AWAY, PRESET_NONE):
        msg = f"Preset {preset_mode} is registry-only, not a status update"
        raise ValueError(msg)
    command = _PRESET_TO_COMMAND.get(preset_mode)
    if command is None:
        msg = f"Unsupported preset {preset_mode} for node type {node_type}"
        raise ValueError(msg)
    return command


def get_current_prog_profile(prog: ProgDict, now: datetime) -> int | None:
    """Return the profile index the schedule asks for at local time ``now``."""
    return _current_prog_profile(prog, now)


def get_next_prog_change(prog: ProgDict, now: datetime) -> datetime | None:
    """Return the local datetime at which the schedule next changes profile."""
    return _next_prog_change(prog, now)
