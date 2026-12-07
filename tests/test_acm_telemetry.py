"""Storage-heater telemetry and live-flag entity tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from smartbox.device.storage import _WATER_STORAGE_CODE as WATER_STORAGE_CODE

from custom_components.smartbox.binary_sensor import (
    Charging,
    LowBattery,
    PirPresence,
    WindowDetection,
    _build_node_binary_sensors,
)
from custom_components.smartbox.const import ENERGY_NODE_TYPES, SmartboxNodeType
from custom_components.smartbox.sensor import (
    TargetChargeSensor,
    _build_node_sensors,
    _format_charging_days,
    _format_charging_slot,
)

if TYPE_CHECKING:
    from custom_components.smartbox.identity import SmartboxNodeInfo

from tests.stack import (
    NoopFanout,
    engine_with_node,
    make_device,
    make_node,
    node_with,
    session_for,
)

DEV = "device_1"
ADDR = 1

STATUS = {
    "sync_status": "ok",
    "target_charge_per": 80,
    "charge_level": 40,
    "charging": True,
    "window_open": False,
    "french_rule_pir_state": True,
    "low_batt": False,
}

SETUP = {
    "charging_conf": {
        "slot_1": {"start": 420, "end": 540},
        "slot_2": {"start": 0, "end": 0},
        "active_days": [True, True, False, True, False, False, True],
    }
}


_DEVICE = make_device(
    dev_id=DEV,
    name="Box",
    home_id="home_1",
    reseller=SimpleNamespace(web_url="https://web_url/", name="Test API name"),
)


def _node(
    node_type: str = "acm",
    *,
    pid: str = "0109",
    setup: dict | None = None,
    status: dict | None = None,
) -> SmartboxNodeInfo:
    return make_node(
        _DEVICE,
        node_type=node_type,
        addr=ADDR,
        name="Node",
        pid=pid,
        fw_version="1.9",
        setup=SETUP if setup is None else setup,
        status=STATUS if status is None else status,
    )


def _entity(cls, status=None, setup=None, *, node_type="acm"):
    """Build one node entity over a hand-built engine world."""
    engine = engine_with_node(
        dev_id=DEV,
        node_type=node_type,
        addr=ADDR,
        status=STATUS if status is None else status,
        setup=SETUP if setup is None else setup,
    )
    node = _node(
        node_type,
        setup=SETUP if setup is None else setup,
        status=STATUS if status is None else status,
    )
    return cls(
        node,
        MagicMock(),
        SimpleNamespace(session=session_for(engine, node)),
        NoopFanout(),
    )


def test_target_charge_and_charging_schedule_attributes() -> None:
    sensor = _entity(TargetChargeSensor)
    assert sensor.native_value == 80
    assert sensor.extra_state_attributes == {
        "charging_slot_1": "07:00-09:00",
        "charging_slot_2": "disabled",
        "charging_days": ["sun", "mon", "wed", "sat"],
    }


def test_target_charge_skips_malformed_slots_and_days() -> None:
    setup = {
        "charging_conf": {
            "slot_1": {"start": "x", "end": 9},
            "slot_2": {"start": 9, "end": 9},
            "active_days": [True],
        }
    }
    sensor = _entity(TargetChargeSensor, setup=setup)
    attributes = sensor.extra_state_attributes
    assert "charging_slot_1" not in attributes
    assert attributes["charging_slot_2"] == "disabled"
    assert "charging_days" not in attributes


def test_target_charge_renders_overnight_slots() -> None:
    setup = {
        "charging_conf": {
            "slot_1": {"start": 1320, "end": 720},
            "slot_2": {"start": 1320, "end": 0},
        }
    }
    sensor = _entity(TargetChargeSensor, setup=setup)
    assert sensor.extra_state_attributes == {
        "charging_slot_1": "22:00-12:00",
        "charging_slot_2": "22:00-00:00",
    }


def test_live_flags() -> None:
    assert _entity(Charging).is_on is True
    assert _entity(WindowDetection).is_on is False
    assert _entity(PirPresence).is_on is True
    assert _entity(LowBattery, node_type="thm").is_on is False


def test_live_flag_is_none_before_status() -> None:
    assert _entity(PirPresence, status={}).is_on is None
    assert _entity(TargetChargeSensor, status={}).native_value is None


def test_live_flags_use_the_apps_strict_true_comparison() -> None:
    assert _entity(WindowDetection, status={"window_open": "false"}).is_on is False
    assert _entity(Charging, status={"charging": 0}).is_on is False
    assert _entity(PirPresence, status={"french_rule_pir_state": "true"}).is_on is False


def test_unknown_wire_type_gets_no_binary_sensors() -> None:
    node = _node("towel_rail_heater")
    assert (
        _build_node_binary_sensors(node, MagicMock(), _runtime_for(node), NoopFanout())
        == []
    )


def test_charging_helpers_reject_malformed_schedule() -> None:
    assert _format_charging_slot({}, "slot_1") is None
    assert _format_charging_slot({"slot_1": {"start": "7", "end": 8}}, "slot_1") is None
    assert (
        _format_charging_slot({"slot_1": {"start": 9, "end": 9}}, "slot_1")
        == "disabled"
    )
    assert (
        _format_charging_slot({"slot_1": {"start": 60, "end": 1440}}, "slot_1")
        == "01:00-00:00"
    )
    assert (
        _format_charging_slot({"slot_1": {"start": True, "end": 8}}, "slot_1") is None
    )
    assert (
        _format_charging_slot({"slot_1": {"start": 1440, "end": 0}}, "slot_1") is None
    )
    assert (
        _format_charging_slot({"slot_1": {"start": 0, "end": 1441}}, "slot_1") is None
    )
    assert _format_charging_days({"active_days": [True]}) is None


def test_thermostat_gets_temperature_and_its_own_schedule_but_no_energy() -> None:
    runtime = SimpleNamespace(
        services=SimpleNamespace(schedule=[], thermostat_schedule=[])
    )
    groups = _build_node_sensors(_node("thm"), MagicMock(), runtime, NoopFanout())
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert classes == {"TemperatureSensor", "ThermostatScheduleSensor"}
    assert runtime.services.schedule == []
    assert len(runtime.services.thermostat_schedule) == 1


def test_thm_28_gets_the_heater_schedule_not_the_thermostat_one() -> None:
    """The Tevolve floor thermostat uses the heater int-slot programme."""
    node = _node("thm", pid="0128")
    runtime = SimpleNamespace(
        services=SimpleNamespace(schedule=[], thermostat_schedule=[])
    )
    groups = _build_node_sensors(node, MagicMock(), runtime, NoopFanout())
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert classes == {"TemperatureSensor", "ScheduleSensor", "BoostEndTimeSensor"}
    assert len(runtime.services.schedule) == 1
    assert runtime.services.thermostat_schedule == []


def test_water_storage_has_no_generic_heater_schedule() -> None:
    """2A uses ON/OFF_AUTO profiles this integration does not model."""
    node = _node("acm")
    node = node_with(node, pid="082A")
    runtime = SimpleNamespace(
        services=SimpleNamespace(
            schedule=[], thermostat_schedule=[], charging=[], boost=[]
        )
    )
    groups = _build_node_sensors(node, MagicMock(), runtime, NoopFanout())
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert "ScheduleSensor" not in classes
    assert runtime.services.schedule == []


def test_unknown_wire_type_gets_no_sensors() -> None:
    runtime = SimpleNamespace(
        services=SimpleNamespace(schedule=[], thermostat_schedule=[])
    )
    assert (
        _build_node_sensors(
            _node("towel_rail_heater"), MagicMock(), runtime, NoopFanout()
        )
        == []
    )


def test_energy_node_types_exclude_thermostats() -> None:
    assert SmartboxNodeType.THM not in ENERGY_NODE_TYPES
    assert SmartboxNodeType.HTR in ENERGY_NODE_TYPES
    assert SmartboxNodeType.ACM in ENERGY_NODE_TYPES
    assert SmartboxNodeType.PMO in ENERGY_NODE_TYPES


def _runtime_for(node: SmartboxNodeInfo) -> SimpleNamespace:
    """Build a runtime whose engine world holds this node's status."""
    engine = engine_with_node(
        dev_id=DEV,
        node_type=node.node_type,
        addr=ADDR,
        status=node.status,
        setup=node.setup,
    )
    return SimpleNamespace(session=session_for(engine, node))


def test_thermostat_binary_sensor_gating() -> None:
    node = _node(
        "thm",
        setup={},
        # batt_level/error_code are not app-backed; presence is a panel-touch
        # artifact. Only the generic low_batt shell field is honoured, and the
        # entity exists before the field arrives.
        status={"presence": True, "error_code": 0, "batt_level": 6},
    )
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert classes == {"LowBattery"}


def test_storage_heater_binary_sensor_gating() -> None:
    node = _node(
        "acm",
        setup={
            "extra_options": {"pir_enabled": True},
            "factory_options": {"true_radiant_available": True},
        },
        status={"french_rule_pir_state": False, "charging": True},
    )
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert classes == {
        "Charging",
        "PirPresence",
        "TrueRadiantActive",
        "WindowDetection",
    }


def test_helki_resistor_indicator_needs_the_capability() -> None:
    """The Helki RESISTOR flag follows status.heating and the factory key."""
    node = _node(
        "acm",
        pid="081C0000",
        setup={"factory_options": {"resistor_available": True}},
        status={"heating": True},
    )
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    entities = {
        type(entity).__name__: entity for entities, _ in groups for entity in entities
    }
    assert entities["Resistor"].is_on is True
    assert entities["Resistor"].entity_registry_enabled_default is False

    node = node_with(node, setup={"factory_options": {}})
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    assert "Resistor" not in {
        type(entity).__name__ for entities, _ in groups for entity in entities
    }


def test_water_storage_gets_level_binaries_instead_of_charging() -> None:
    node = _node(
        "acm",
        pid=f"08{WATER_STORAGE_CODE}0000",
        setup={},
        status={"charging": True, "charge_level": 50},
    )
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    entities = {
        type(entity).__name__: entity for entities, _ in groups for entity in entities
    }
    assert set(entities) == {
        "ExtraEnergyActive",
        "WaterFullyReady",
        "WaterReady",
        "WindowDetection",
    }
    assert entities["WaterReady"].is_on is True
    assert entities["WaterFullyReady"].is_on is False

    node = node_with(node, status={"charging": False, "charge_level": 100})
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    entities = {
        type(entity).__name__: entity for entities, _ in groups for entity in entities
    }
    assert entities["WaterReady"].is_on is False
    assert entities["WaterFullyReady"].is_on is True

    # No status body and a body without charge_level both render unknown.
    for status in ({}, {"charging": False}):
        node = node_with(node, status=status)
        groups = _build_node_binary_sensors(
            node, MagicMock(), _runtime_for(node), NoopFanout()
        )
        entities = {
            type(entity).__name__: entity
            for entities, _ in groups
            for entity in entities
        }
        assert entities["WaterReady"].is_on is None
        assert entities["WaterFullyReady"].is_on is None


def test_pir_presence_needs_the_setup_gate() -> None:
    node = _node(
        "htr",
        setup={"extra_options": {"pir_enabled": False}},
        status={"french_rule_pir_state": True},
    )
    groups = _build_node_binary_sensors(
        node, MagicMock(), _runtime_for(node), NoopFanout()
    )
    classes = {type(entity).__name__ for entities, _ in groups for entity in entities}
    assert "PirPresence" not in classes
    assert "LowBattery" not in classes
