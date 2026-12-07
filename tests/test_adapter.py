"""Tests for the part-2 adapter: fan-out routing and entity base availability.

The fan-out and entity base are HA-free (plain pytest); availability rendering
is tested without a hass fixture (the base reads the session store directly and
Entity construction needs no harness).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from smartbox.core.engine import SmartboxEngine
from smartbox.core.state import (
    Change,
    DeviceChange,
    DeviceRemoved,
    NodeAdded,
    NodeChange,
    NodeRemoved,
    NodeState,
    node_key,
)
from smartbox.protocol.events import Snapshot, Update
from smartbox.session import CatalogChanged, CatalogDiff

from custom_components.smartbox.adapter import EngineChangeFanOut, SmartboxAdapterEntity
from custom_components.smartbox.const import CONF_DISPLAY_ENTITY_PICTURES
from custom_components.smartbox.services import ServiceTargets
from tests.stack import session_for

DEV = "dev1"
KEY = node_key("htr", 1)


async def _run(engine: SmartboxEngine, change: Change) -> None:
    """Deliver one change through the engine's real notify path."""
    # _notify is the engine's subscriber pump; fan-out routing (not the
    # ingestion path) is under test here.
    await engine._notify([change])


# --- fan-out ---


@pytest.mark.asyncio
async def test_fanout_routes_matching_node_change() -> None:
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    hits: list[Any] = []
    misses: list[Any] = []
    fanout.register_node(DEV, KEY, hits.append)
    fanout.register_node(DEV, node_key("htr", 2), misses.append)

    change = NodeChange(DEV, KEY, "status", NodeState())
    await _run(engine, change)

    assert hits == [change]
    assert misses == []


async def test_fanout_registration_change_during_dispatch_does_not_skip() -> None:
    """Dispatch iterates a snapshot of the registrations.

    A callback may register or unregister (an entity added or removed from a
    state-changed listener); iterating the live list would shift it under the
    loop and silently skip the next registration.
    """
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    calls: list[str] = []
    unregister_second: list[Any] = []
    dropped: list[bool] = []

    def first(_change: Change) -> None:
        calls.append("first")
        if not dropped:
            dropped.append(True)
            unregister_second[0]()  # drops the SECOND registration mid-dispatch

    fanout.register_node(DEV, KEY, first)
    unregister_second.append(
        fanout.register_node(DEV, KEY, lambda _change: calls.append("second"))
    )

    change = NodeChange(DEV, KEY, "status", NodeState())
    await _run(engine, change)

    # the snapshot still had two entries, so the second one ran even though
    # the first callback removed it from the live list
    assert calls == ["first", "second"]

    # and a registration made during dispatch is served by the NEXT change
    fanout.register_node(DEV, KEY, lambda _change: calls.append("third"))
    await _run(engine, change)
    assert calls == ["first", "second", "first", "third"]


@pytest.mark.asyncio
async def test_fanout_device_registration_skips_node_changes() -> None:
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    hits: list[Any] = []
    fanout.register_device(DEV, hits.append)

    node_change = NodeChange(DEV, KEY, "status", NodeState())
    dev_change = DeviceChange(DEV, "away", NodeState())
    await _run(engine, node_change)
    await _run(engine, dev_change)

    assert hits == [dev_change]


@pytest.mark.asyncio
async def test_fanout_node_registrations_receive_device_changes() -> None:
    """A node entity hears its device's changes.

    Device slots render inside node entities - climate's PRESET_AWAY reads the
    device away flag - so routing device changes to device registrations only
    left those entities stale until an unrelated node frame arrived.
    """
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    same_device: list[Any] = []
    other_device: list[Any] = []
    device_reg: list[Any] = []
    fanout.register_node(DEV, KEY, same_device.append)
    fanout.register_node("dev2", KEY, other_device.append)
    fanout.register_device(DEV, device_reg.append)

    dev_change = DeviceChange(DEV, "away", NodeState())
    await _run(engine, dev_change)

    assert same_device == [dev_change]
    assert device_reg == [dev_change]
    assert other_device == []

    # ...and a node change still reaches only that node's registration
    same_device.clear()
    device_reg.clear()
    await _run(engine, NodeChange(DEV, KEY, "status", NodeState()))
    assert len(same_device) == 1
    assert device_reg == []  # the device registration skips node changes


@pytest.mark.asyncio
async def test_fanout_unregister_stops_delivery() -> None:
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    hits: list[Any] = []
    unregister = fanout.register_node(DEV, KEY, hits.append)
    unregister()

    await _run(engine, NodeChange(DEV, KEY, "status", NodeState()))

    assert hits == []


@pytest.mark.asyncio
async def test_fanout_ignores_membership_changes() -> None:
    """Additions and removals are the watcher's, never entity state."""
    engine = SmartboxEngine()
    fanout = EngineChangeFanOut(session_for(engine))
    node_hits: list[Any] = []
    device_hits: list[Any] = []
    fanout.register_node(DEV, KEY, node_hits.append)
    fanout.register_device(DEV, device_hits.append)

    await _run(engine, NodeAdded(DEV, KEY))
    await _run(engine, NodeRemoved(DEV, KEY))
    await _run(engine, DeviceRemoved(DEV))

    assert node_hits == []
    assert device_hits == []


# --- entity base availability rendering (no hass fixture needed) ---


def _entity(engine: SmartboxEngine) -> SmartboxAdapterEntity:
    session = session_for(engine)
    runtime = SimpleNamespace(session=session, services=ServiceTargets())
    return SmartboxAdapterEntity(runtime, EngineChangeFanOut(session), DEV, KEY)


def _device_entity(engine: SmartboxEngine) -> SmartboxAdapterEntity:
    session = session_for(engine)
    runtime = SimpleNamespace(session=session, services=ServiceTargets())
    return SmartboxAdapterEntity(runtime, EngineChangeFanOut(session), DEV)


def test_device_level_entity_reads_no_node_state() -> None:
    """The base addresses a node only when it has a node key."""
    entity = _device_entity(SmartboxEngine())
    assert entity._node_state() is None
    assert entity._device_state() is None
    assert entity.available is False


async def test_entity_removal_without_registration_is_a_no_op() -> None:
    """Unloading an entity that never subscribed must not raise."""
    await _entity(SmartboxEngine()).async_will_remove_from_hass()


def test_display_entity_picture_option_sets_the_reseller_icon() -> None:
    entity = _entity(SmartboxEngine())
    entry = SimpleNamespace(options={CONF_DISPLAY_ENTITY_PICTURES: True})
    reseller = SimpleNamespace(web_url="https://portal.test/")

    entity._apply_display_entity_picture(entry, reseller)

    assert entity.entity_picture == "https://portal.test/img/favicon.ico"


def test_entity_availability_unknown_renders_unavailable() -> None:
    engine = SmartboxEngine()
    entity = _entity(engine)
    assert entity.available is False


async def test_entity_availability_follows_node_state() -> None:
    engine = SmartboxEngine()
    entity = _entity(engine)
    # Snapshot ingestion leaves the availability slot UNKNOWN (no status
    # in the node entry) -> the entity renders unavailable.
    await engine.handle_event(Snapshot(payload=_snapshot_with_node()))
    node = engine.node(DEV, KEY)
    assert node is not None  # guard: the fixture must create the node
    assert node.available is None  # unknown, not False: nobody said "lost"
    assert entity.available is False
    # A non-lost status frame marks the node available immediately
    # (public ingestion path - no store poke needed).
    await engine.handle_event(
        Update(dev_id=DEV, path="/htr/1/status", body={"mtemp": "190"}),
    )
    assert entity.available is True


def _snapshot_with_node() -> list[dict[str, Any]]:
    """Minimal all_data nesting holding just the DEV/KEY node.

    The node entry uses the WIRE key ``type``: the engine reads ``type``/``addr``,
    so a fixture with the wrong key creates no node and the availability
    assertions below cannot fail.
    """
    return [
        {
            "id": "h1",
            "devs": [
                {
                    "dev_id": DEV,
                    "devData": {
                        "nodes": [{"type": "htr", "addr": 1}],
                    },
                },
            ],
        },
    ]


async def test_fanout_close_is_idempotent_stops_delivery_and_tolerates_unregister() -> (
    None
):
    """Teardown unsubscribes, stops further delivery, and absorbs late unregisters."""
    engine = SmartboxEngine()
    session = session_for(engine)
    fanout = EngineChangeFanOut(session)
    hits: list[Any] = []
    unregister = fanout.register_node(DEV, KEY, hits.append)

    await fanout._on_change(CatalogChanged(CatalogDiff()))
    assert hits == []

    fanout.close()
    fanout.close()
    unregister()  # entity teardown after fanout.close()

    late = fanout.register_device(DEV, hits.append)
    late()
    await _run(engine, NodeChange(DEV, KEY, "status", NodeState()))
    await fanout._on_change(NodeChange(DEV, KEY, "status", NodeState()))
    assert hits == []
