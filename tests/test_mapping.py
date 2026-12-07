"""Pure mapping-function tables.

Plain pytest, no HA harness: the functions under test are HA-free except
the climate enums. Raise-path rows assert exception TYPES, never
messages.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from zoneinfo import ZoneInfo

from homeassistant.components.climate import (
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
import pytest
from smartbox.device.profile import htr_mod_policy
from smartbox.device.storage import StorageActivity

from custom_components.smartbox.const import (
    PRESET_FROST,
    PRESET_SCHEDULE,
    PRESET_SELF_LEARN,
    SmartboxNodeType,
)
from custom_components.smartbox.mapping import (
    _warn_unknown,
    acm_activity,
    get_boost_end_datetime,
    get_current_prog_profile,
    get_hvac_mode,
    get_next_prog_change,
    get_target_temperature,
    get_temperature_unit,
    htr_mod_setpoint_limits,
    hvac_mode_to_neutral,
    preset_mode_command,
    rtc_time_to_datetime,
)

# --- storage active semantics ---


def test_acm_activity_maps_the_library_result():
    """The adapter exposes the neutral activity; controller rules live in the library."""
    assert acm_activity({"active": True}, "08140000") is StorageActivity.ACTIVE
    assert acm_activity({"active": False}, "08140000") is StorageActivity.IDLE
    assert acm_activity({"charging": True}, "081C0000") is StorageActivity.ACTIVE
    assert (
        acm_activity({"venting": True, "heating": False}, "08250000")
        is StorageActivity.FAN
    )


# --- htr_mod policy & setpoint limits ---


@pytest.mark.parametrize("model_code", ["0A", "ff", "FF", None])
def test_htr_mod_policy_is_the_haverland_one(model_code):
    """Both Haverland product codes, and an unread version, get the policy."""
    policy = htr_mod_policy(model_code)
    assert policy is not None
    assert policy.step_c == 1.0
    assert policy.comfort_c == (18.0, 28.0)
    assert policy.eco_max_c == 18.0
    assert policy.eco_min_c == 10.0  # comfort floor - largest offset
    assert policy.offset_c == (4, 8)


def test_htr_mod_policy_dispatches_on_the_product_code():
    # The app routes both Haverland codes to the same controller class.
    assert htr_mod_policy("0A") is htr_mod_policy("ff")
    assert htr_mod_policy("1C") is None
    assert htr_mod_policy("17") is None


def test_htr_mod_setpoint_limits():
    policy = htr_mod_policy(None)
    assert policy is not None
    # Comfort and eco share the union: the builder picks the profile from the
    # target, so the 18 C boundary is crossable from either one.
    assert htr_mod_setpoint_limits({"selected_temp": "comfort"}, policy) == (
        10.0,
        28.0,
    )
    assert htr_mod_setpoint_limits({"selected_temp": "eco"}, policy) == (10.0, 28.0)
    assert htr_mod_setpoint_limits(
        {"selected_temp": "ice", "ice_temp": "7"}, policy
    ) == (
        7.0,
        7.0,
    )
    assert htr_mod_setpoint_limits({"selected_temp": "off"}, policy) == (
        10.0,
        28.0,
    )
    assert htr_mod_setpoint_limits({}, policy) is None


def test_htr_mod_setpoint_limits_convert_for_fahrenheit_nodes():
    """The bounds sit on the integer Fahrenheit grid the wire stores."""
    policy = htr_mod_policy(None)
    assert policy is not None
    limits = htr_mod_setpoint_limits({"selected_temp": "comfort", "units": "F"}, policy)
    assert limits is not None
    assert limits == (50.0, 82.0)


# --- HA enum to neutral command tables ---


def test_hvac_mode_to_neutral_maps_supported_and_rejects_unknown():
    assert hvac_mode_to_neutral(HVACMode.OFF) == "off"
    assert hvac_mode_to_neutral(HVACMode.HEAT) == "manual"
    assert hvac_mode_to_neutral(HVACMode.AUTO) == "auto"
    with pytest.raises(ValueError, match="Unsupported hvac mode"):
        hvac_mode_to_neutral("blah")


def test_preset_mode_command_htr_mod_table():
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_SCHEDULE) == (
        "mode",
        "auto",
    )
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_SELF_LEARN) == (
        "mode",
        "self_learn",
    )
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_ACTIVITY) == (
        "mode",
        "presence",
    )
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_COMFORT) == (
        "profile",
        "comfort",
    )
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_ECO) == (
        "profile",
        "eco",
    )
    assert preset_mode_command(SmartboxNodeType.HTR_MOD, PRESET_FROST) == (
        "profile",
        "frost",
    )
    # 0A is htr_mod on any wire.
    assert preset_mode_command(
        SmartboxNodeType.HTR, PRESET_COMFORT, model_code="0A"
    ) == ("profile", "comfort")


@pytest.mark.parametrize(
    ("node_type", "preset"),
    [
        (SmartboxNodeType.HTR, PRESET_SCHEDULE),
        (SmartboxNodeType.ACM, PRESET_ACTIVITY),
        (SmartboxNodeType.PMO, PRESET_ECO),
        (SmartboxNodeType.HTR_MOD, "fake_preset"),
    ],
)
def test_preset_mode_command_unsupported_raises(node_type, preset):
    with pytest.raises(ValueError):
        preset_mode_command(node_type, preset)


@pytest.mark.parametrize("preset", [PRESET_HOME, PRESET_AWAY, PRESET_NONE])
def test_preset_mode_command_registry_only_presets_raise(preset):
    # HOME/AWAY/NONE are handled outside the status-update path
    with pytest.raises(ValueError, match="registry-only"):
        preset_mode_command(SmartboxNodeType.HTR_MOD, preset)


# --- get_hvac_mode / get_temperature_unit: literal tables ---


@pytest.mark.parametrize(
    ("node_type", "status", "expected"),
    [
        (SmartboxNodeType.HTR, {"mode": "off"}, HVACMode.OFF),
        (SmartboxNodeType.HTR, {"mode": "manual"}, HVACMode.HEAT),
        (SmartboxNodeType.HTR, {"mode": "auto"}, HVACMode.AUTO),
        (SmartboxNodeType.HTR, {"mode": "modified_auto"}, HVACMode.AUTO),
        (SmartboxNodeType.ACM, {"mode": "auto"}, HVACMode.AUTO),
        (SmartboxNodeType.ACM, {"mode": "manual"}, HVACMode.HEAT),
        # boost wins over the stored mode (the node is heating right now)
        (SmartboxNodeType.HTR, {"mode": "off", "boost": True}, HVACMode.HEAT),
        (SmartboxNodeType.HTR_MOD, {"on": True, "mode": "auto"}, HVACMode.AUTO),
        (SmartboxNodeType.HTR_MOD, {"on": True, "mode": "manual"}, HVACMode.HEAT),
        (SmartboxNodeType.HTR_MOD, {"on": True, "mode": "self_learn"}, HVACMode.AUTO),
        (SmartboxNodeType.HTR_MOD, {"on": True, "mode": "presence"}, HVACMode.AUTO),
        (SmartboxNodeType.HTR_MOD, {"on": False, "mode": "auto"}, HVACMode.OFF),
        (SmartboxNodeType.HTR_MOD, {"on": False, "mode": "manual"}, HVACMode.OFF),
    ],
)
def test_get_hvac_mode_literal_table(node_type, status, expected):
    """Literal per-branch expectations.

    ``tests/test_climate.py`` compares the entity state against this same
    function, so only a table like this one protects the wire-to-mode
    mapping itself.
    """
    assert get_hvac_mode(node_type, status) is expected


def test_get_hvac_mode_unknown_mode_degrades(caplog):
    """An unmodelled mode renders unknown and warns only once."""
    _warn_unknown.cache_clear()
    with caplog.at_level(logging.WARNING, logger="custom_components.smartbox.mapping"):
        assert get_hvac_mode(SmartboxNodeType.HTR, {"mode": "blah"}) is None
        assert get_hvac_mode(SmartboxNodeType.HTR, {"mode": "blah"}) is None
    assert caplog.text.count("Unknown smartbox node mode 'blah'") == 1


def test_get_hvac_mode_ill_typed_mode_degrades(caplog):
    """A non-string mode renders unknown instead of raising from the property."""
    _warn_unknown.cache_clear()
    with caplog.at_level(logging.WARNING, logger="custom_components.smartbox.mapping"):
        assert get_hvac_mode(SmartboxNodeType.HTR, {"mode": ["bogus"]}) is None
    assert "Unknown smartbox node mode ['bogus']" in caplog.text


@pytest.mark.parametrize("mode", ["easy", "setback"])
def test_get_hvac_mode_known_vendor_modes_degrade(mode):
    """Modes the app knows but HA does not model stay usable."""
    assert get_hvac_mode(SmartboxNodeType.HTR, {"mode": mode}) is HVACMode.HEAT


def test_get_temperature_unit_literal_table():
    assert get_temperature_unit({"units": "C"}) is UnitOfTemperature.CELSIUS
    assert get_temperature_unit({"units": "F"}) is UnitOfTemperature.FAHRENHEIT
    assert get_temperature_unit({}) is None
    # malformed server data reads as unknown; entity properties must not raise
    assert get_temperature_unit({"units": "K"}) is None
    assert get_temperature_unit({"units": 7}) is None


# --- get_current_prog_profile / get_next_prog_change boundaries ---


def _prog(day: int, slots: list[int]) -> dict[str, list[int]]:
    return {str(day): slots}


def test_current_prog_profile_boundaries():
    zone = dt_util.DEFAULT_TIME_ZONE
    now = datetime(2023, 10, 10, 1, 30, tzinfo=zone)  # Tuesday
    day = _prog(2, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])  # Tue = key 2
    # 01:30 falls in slot 0 -> its profile wins
    assert get_current_prog_profile(day, now) == 1
    # the slot's last second still applies
    now_prev = datetime(2023, 10, 10, 1, 59, 59, tzinfo=zone)
    assert get_current_prog_profile(day, now_prev) == 1
    # exactly on the boundary the next slot starts
    assert get_current_prog_profile(day, datetime(2023, 10, 10, 2, 0, tzinfo=zone)) == 2
    # the day's final slot runs to 24:00
    assert (
        get_current_prog_profile(day, datetime(2023, 10, 10, 23, 59, tzinfo=zone)) == 12
    )
    # hourly slots: hour 1 -> index 1
    assert get_current_prog_profile(_prog(2, list(range(24))), now) == 1
    # no schedule for today -> None
    assert get_current_prog_profile(_prog(0, [0]), now) is None
    assert get_current_prog_profile({}, now) is None
    # degenerate day arrays: longer than a day, or empty -> None
    assert get_current_prog_profile(_prog(2, list(range(1441))), now) is None
    assert get_current_prog_profile(_prog(2, []), now) is None


def test_current_prog_profile_uses_sunday_first_weekday_keys():
    """Day key 0 is Sunday, key 1 Monday, key 6 Saturday."""
    zone = dt_util.DEFAULT_TIME_ZONE
    prog = {"0": [0] * 24, "1": [1] * 24, "6": [2] * 24}
    assert (
        get_current_prog_profile(prog, datetime(2026, 2, 16, 12, 0, tzinfo=zone)) == 1
    )  # Monday
    assert (
        get_current_prog_profile(prog, datetime(2026, 2, 21, 12, 0, tzinfo=zone)) == 2
    )  # Saturday
    assert (
        get_current_prog_profile(prog, datetime(2026, 2, 22, 12, 0, tzinfo=zone)) == 0
    )  # Sunday


def test_next_prog_change_boundaries():
    zone = dt_util.DEFAULT_TIME_ZONE
    prog = _prog(2, [1] * 12 + [2] * 12)  # Tuesday, change at 12:00 local
    now = datetime(2023, 10, 10, 1, 30, tzinfo=zone)
    change = get_next_prog_change(prog, now)
    assert change == datetime(2023, 10, 10, 12, 0, tzinfo=zone)
    # Tuesday evening: no differing slot left today or until next Tuesday
    now_evening = datetime(2023, 10, 10, 13, 0, tzinfo=zone)
    assert get_next_prog_change(prog, now_evening) == datetime(
        2023,
        10,
        17,
        0,
        0,
        tzinfo=zone,
    )
    # a programme that never changes -> None
    uniform = {str(d): [1] * 24 for d in range(7)}
    assert get_next_prog_change(uniform, now) is None
    # empty programme -> None
    assert get_next_prog_change({}, now) is None


# --- rtc_time_to_datetime ---


def test_rtc_time_to_datetime_september_is_zero_indexed():
    # live-verified wire shape: September reports n=8
    rtc = {"d": 27, "h": 9, "m": 55, "n": 8, "s": 24, "w": 0, "y": 2026}
    assert rtc_time_to_datetime(rtc) == datetime(
        2026,
        9,
        27,
        9,
        55,
        24,
        tzinfo=dt_util.DEFAULT_TIME_ZONE,
    )


def test_rtc_time_to_datetime_november_live_frame():
    # 2026-11-24 frame: n=10 -> November under the 0-indexed reading.
    rtc = {"d": 24, "h": 22, "m": 11, "n": 10, "s": 6, "w": 2, "y": 2026}
    assert rtc_time_to_datetime(rtc).month == 11


def test_rtc_time_to_datetime_december_extrapolation():
    # n=11 -> December follows the same rule; 1-indexed 12 yields None.
    rtc = {"d": 31, "h": 23, "m": 59, "n": 11, "s": 59, "w": 0, "y": 2026}
    assert rtc_time_to_datetime(rtc).month == 12
    assert rtc_time_to_datetime({**rtc, "n": 12}) is None


@pytest.mark.parametrize(
    "rtc",
    [
        None,
        {},
        {"y": 2026},  # missing keys
        {"d": 27, "h": 9, "m": 55, "n": 13, "s": 24, "y": 2026},  # month 14
        {"d": 31, "h": 9, "m": 55, "n": 1, "s": 24, "y": 2026},  # Feb 31st
        {"d": "x", "h": 9, "m": 55, "n": 8, "s": 24, "y": 2026},
    ],
)
def test_rtc_time_to_datetime_malformed_returns_none(rtc):
    assert rtc_time_to_datetime(rtc) is None


# --- get_boost_end_datetime ---


@pytest.fixture
def fixed_utcnow(monkeypatch):
    fixed = datetime(2023, 10, 10, 1, 0, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "now", lambda: fixed)
    return fixed


def test_boost_end_datetime_later_today(fixed_utcnow):
    boost_end = get_boost_end_datetime(90)  # 01:30 UTC
    assert boost_end == datetime(2023, 10, 10, 1, 30, tzinfo=UTC)


def test_boost_end_datetime_already_passed_rolls_to_tomorrow(fixed_utcnow):
    boost_end = get_boost_end_datetime(30)  # 00:30 UTC, already past
    assert boost_end == datetime(2023, 10, 11, 0, 30, tzinfo=UTC)


def test_boost_end_datetime_exactly_now_stays_today(fixed_utcnow):
    boost_end = get_boost_end_datetime(60)  # 01:00 UTC == now
    assert boost_end == datetime(2023, 10, 10, 1, 0, tzinfo=UTC)


def test_boost_end_datetime_is_local(fixed_utcnow):
    assert get_boost_end_datetime(90).tzinfo is dt_util.DEFAULT_TIME_ZONE
    # malformed / out-of-range minute values render unknown, never raise
    assert get_boost_end_datetime("garbage") is None
    assert get_boost_end_datetime(-1) is None
    assert get_boost_end_datetime(1440) is None


def test_boost_end_datetime_is_home_local_and_ignores_the_weekday():
    """boost_end_day is the end weekday, not a day offset."""
    paris = ZoneInfo("Europe/Paris")
    now = datetime(2026, 11, 22, 13, 49, tzinfo=paris)
    assert get_boost_end_datetime(889, 0, now=now) == now.replace(
        hour=14, minute=49, second=0, microsecond=0
    )
    # 1 = Monday, not "tomorrow": the end is still today.
    assert get_boost_end_datetime(889, 1, now=now) == now.replace(
        hour=14, minute=49, second=0, microsecond=0
    )
    # 2026-11-26 is Thursday (4); a 60-minute boost at 15:07 ends 16:07 today.
    thursday = datetime(2026, 11, 26, 15, 7, tzinfo=paris)
    assert get_boost_end_datetime(967, 4, now=thursday) == thursday.replace(
        hour=16, minute=7, second=0, microsecond=0
    )
    assert get_boost_end_datetime(0, 0, now=now) == now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1)
    assert get_boost_end_datetime(1440) is None


def test_acm_target_is_none_while_off():
    assert get_target_temperature("acm", {"mode": "off", "stemp": "21.0"}) is None
    assert get_target_temperature("acm", {"mode": "manual", "stemp": "21.0"}) == 21.0
    # Storage telemetry may omit stemp on the classic/accumulator families.
    assert get_target_temperature("acm", {"mode": "manual"}) is None
    assert get_target_temperature("acm", {"mode": "off"}) is None


def test_boost_target_is_visible_while_the_wire_mode_is_off():
    """The app's boost mode owns the target before status.mode is read."""
    frame = {"mode": "off", "boost": True, "stemp": "20.0"}
    assert get_target_temperature("htr", dict(frame)) == 20.0
    assert get_target_temperature("acm", dict(frame)) == 20.0


def test_get_target_temperature_returns_none_for_malformed_numbers():
    """Entity read paths must not raise on a malformed wire number."""
    assert (
        get_target_temperature("htr", {"mode": "manual", "stemp": "not-a-number"})
        is None
    )
    assert (
        get_target_temperature(
            "htr_mod",
            {
                "mode": "manual",
                "on": True,
                "selected_temp": "comfort",
                "comfort_temp": "bad",
                "eco_offset": "4.0",
            },
        )
        is None
    )
    assert (
        get_target_temperature(
            "htr_mod",
            {
                "mode": "manual",
                "on": True,
                "selected_temp": "eco",
                "comfort_temp": "20.0",
                "eco_offset": "bad",
            },
        )
        is None
    )


def test_htr_mod_auto_target_prefers_the_device_profile(monkeypatch):
    """AUTO reports the device's selected_temp profile when it has one."""
    monkeypatch.setattr(
        "custom_components.smartbox.mapping.dt_util.now",
        lambda: datetime(2026, 11, 23, 5, 0, tzinfo=UTC),  # Monday, slot 5
    )
    status = {
        "mode": "auto",
        "on": True,
        "comfort_temp": "21.0",
        "eco_offset": "4.0",
        "ice_temp": "7.0",
        "selected_temp": "comfort",
    }
    # The programme says eco, the device says comfort: the device wins.
    assert get_target_temperature("htr_mod", status, {"1": [2] * 24}) == 21.0
    assert (
        get_target_temperature(
            "htr_mod", {**status, "selected_temp": "eco"}, {"1": [3] * 24}
        )
        == 17.0
    )
    assert (
        get_target_temperature(
            "htr_mod", {**status, "selected_temp": "ice"}, {"1": [3] * 24}
        )
        == 7.0
    )
    assert (
        get_target_temperature(
            "htr_mod", {**status, "selected_temp": "off"}, {"1": [3] * 24}
        )
        is None
    )


def test_htr_mod_auto_target_falls_back_to_the_programme(monkeypatch):
    """Without selected_temp AUTO reads the slot, the app's getAutoModeTemp."""
    monkeypatch.setattr(
        "custom_components.smartbox.mapping.dt_util.now",
        lambda: datetime(2026, 11, 23, 5, 0, tzinfo=UTC),  # Monday, slot 5
    )
    status = {
        "mode": "auto",
        "on": True,
        "comfort_temp": "21.0",
        "eco_offset": "4.0",
        "ice_temp": "7.0",
    }
    assert get_target_temperature("htr_mod", status, {"1": [3] * 24}) == 21.0
    assert get_target_temperature("htr_mod", status, {"1": [2] * 24}) == 17.0
    assert get_target_temperature("htr_mod", status, {"1": [1] * 24}) == 7.0
    assert get_target_temperature("htr_mod", status, {"1": [0] * 24}) is None
    # An unmodelled label falls back too; the device keeps working.
    bogus = {**status, "selected_temp": "bogus"}
    assert get_target_temperature("htr_mod", bogus, {"1": [3] * 24}) == 21.0


def test_htr_mod_manual_unexpected_profile_still_reports():
    """Outside AUTO an unmodelled selected_temp is a malformed state."""
    status = {
        "mode": "manual",
        "on": True,
        "selected_temp": "bogus",
        "comfort_temp": "21.0",
        "eco_offset": "4.0",
    }
    with pytest.raises(KeyError, match="selected_temp"):
        get_target_temperature("htr_mod", status)


def test_htr_mod_manual_off_profile_is_off():
    """selected_temp off is OFF in manual with no target temperature."""
    status = {
        "mode": "manual",
        "on": True,
        "selected_temp": "off",
        "units": "C",
        "comfort_temp": "20.0",
        "eco_offset": "4.0",
        "ice_temp": "7.0",
    }
    assert get_hvac_mode("htr_mod", status) == HVACMode.OFF
    assert get_target_temperature("htr_mod", status) is None
