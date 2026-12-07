"""Tests for the post-setup node membership watch."""

import asyncio
from dataclasses import replace
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
import pytest
from smartbox.protocol.errors import SmartboxError
from smartbox.session import (
    CatalogChanged,
    CatalogDiff,
    MembershipSnapshot,
    NodeEntry,
    discover_catalog,
)

from custom_components.smartbox import membership as membership_mod
from custom_components.smartbox.const import DOMAIN, SmartboxNodeType
from custom_components.smartbox.diagnostics import async_get_config_entry_diagnostics
from custom_components.smartbox.membership import _format_labels, node_added_issue_id
from tests.mocks import get_device_by_identifier
from tests.stack import deliver_snapshot, deliver_update, seed_stack


@pytest.fixture
def units():
    """Pin the mock world to Celsius: membership follows the API identity."""
    return "C"


def _snapshot_device_1_only() -> list[dict]:
    """Build a snapshot holding device_1's setup nodes only (no Desk Heater).

    Delivering it prunes device_2 (and its nodes) from the store, which is the
    box-removal evidence path.
    """
    payload = _snapshot_with_new_node()
    nodes = payload[0]["devs"][0]["devData"]["nodes"]
    payload[0]["devs"][0]["devData"]["nodes"] = [
        node for node in nodes if node["addr"] != 2
    ]
    return payload


def _live_membership(runtime) -> MembershipSnapshot:
    """Render the setup identity as a confirmed membership read."""
    raw: dict[str, list[dict]] = {}
    node_keys: dict[str, str] = {}
    node_devs: dict[str, str] = {}
    for node in runtime.identity.nodes:
        raw.setdefault(node.dev_id, []).append(
            {"type": node.node_type, "addr": str(node.addr), "name": node.entry.name}
        )
        node_keys[node.node_id] = f"{node.node_type}/{node.addr}"
        node_devs[node.node_id] = node.dev_id
    return MembershipSnapshot(
        dev_ids=frozenset(device.dev_id for device in runtime.identity.devices),
        node_ids=frozenset(node.node_id for node in runtime.identity.nodes),
        unconfirmed_dev_ids=frozenset(),
        raw_nodes={dev_id: tuple(entries) for dev_id, entries in raw.items()},
        node_keys=node_keys,
        node_devs=node_devs,
    )


def _without_node(membership: MembershipSnapshot, node_id: str) -> MembershipSnapshot:
    """Return the same read with one node gone (removal confirmed)."""
    return replace(membership, node_ids=membership.node_ids - {node_id})


def _without_dev(membership: MembershipSnapshot, dev_id: str) -> MembershipSnapshot:
    """Return the same read with one box and its nodes gone."""
    kept = {
        node_id for node_id, owner in membership.node_devs.items() if owner != dev_id
    }
    return replace(
        membership,
        dev_ids=membership.dev_ids - {dev_id},
        node_ids=frozenset(kept),
        unconfirmed_dev_ids=membership.unconfirmed_dev_ids - {dev_id},
        raw_nodes={
            key: value for key, value in membership.raw_nodes.items() if key != dev_id
        },
        node_keys={
            node_id: key
            for node_id, key in membership.node_keys.items()
            if node_id in kept
        },
        node_devs={
            node_id: owner
            for node_id, owner in membership.node_devs.items()
            if node_id in kept
        },
    )


NODES_WITHOUT_ACM = [{"type": "htr", "addr": 0}]
NODES_WITH_ACM = [{"type": "htr", "addr": 0}, {"type": "acm", "addr": 1}]


async def _setup_and_seed(hass, mock_smartbox, config_entry):
    """Set up the entry and deliver the mock world as the websocket snapshot."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime, _fake = await seed_stack(hass, mock_smartbox)
    return runtime


def _snapshot_with_new_node() -> list[dict]:
    """Build a device_1 snapshot carrying its known nodes plus one new htr."""
    return [
        {
            "id": "home_1",
            "devs": [
                {
                    "dev_id": "device_1",
                    "devData": {
                        "connected": True,
                        "away_status": {"away": False},
                        "nodes": [
                            {
                                "type": "htr",
                                "addr": 0,
                                "status": {"stemp": "20.0", "units": "C"},
                                "setup": {"priority": "low"},
                                "version": {"pid": "081c", "hw_version": "2.3"},
                            },
                            {
                                "type": "acm",
                                "addr": 1,
                                "status": {"stemp": "20.0", "units": "C"},
                                "setup": {"priority": "low"},
                                "version": {"pid": "081c", "hw_version": "2.3"},
                            },
                            {
                                "type": "htr",
                                "addr": 2,
                                "name": "Desk Heater",
                                "status": {"stemp": "19.0", "units": "C"},
                                "setup": {"priority": "low"},
                                "version": {"pid": "081c", "hw_version": "2.3"},
                            },
                        ],
                    },
                }
            ],
        }
    ]


async def test_new_snapshot_node_materializes_without_a_reload(
    hass, mock_smartbox, config_entry
):
    """A snapshot node with live slots is created from the merged catalog.

    The catalog keeps the node the live store holds even when a REST refresh
    lags, so the entity surface materializes without a reload hint.
    """
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await deliver_snapshot(config_entry.runtime_data, _snapshot_with_new_node())
    await hass.async_block_till_done()

    issue_id = (DOMAIN, node_added_issue_id(config_entry))
    assert issue_id not in ir.async_get(hass).issues
    assert hass.states.get("climate.desk_heater") is not None

    result = await async_get_config_entry_diagnostics(hass, config_entry)
    membership = result["runtime"]["membership"]
    assert membership == {
        "new_nodes": [],
        "repair_issue_raised": False,
        "pending_removals": [],
    }

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_id not in ir.async_get(hass).issues

    result = await async_get_config_entry_diagnostics(hass, config_entry)
    assert result["runtime"]["membership"] == {
        "new_nodes": [],
        "repair_issue_raised": False,
        "pending_removals": [],
    }


async def test_new_node_is_materialized_without_reload(
    hass, mock_smartbox, config_entry
):
    """A node present in REST discovery is added in place, with no repair issue."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_9",
            "fw_version": "fw_version_1_9",
            "serial_id": "serial_id_1_9",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )

    await deliver_snapshot(runtime, _snapshot_with_new_node())
    await hass.async_block_till_done()

    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues
    assert hass.states.get("climate.desk_heater") is not None
    assert hass.states.get("sensor.desk_heater_power") is not None
    assert any(
        entity.entity_id == "climate.desk_heater" for entity in runtime.services.climate
    )
    assert runtime.history.pending("device_1_2")
    assert any(
        entity.entity_id == "sensor.desk_heater_schedule"
        for entity in runtime.services.schedule
    )
    assert runtime.membership.facts == {
        "new_nodes": [],
        "repair_issue_raised": False,
        "pending_removals": [],
    }

    # A repeated snapshot must not build the same node twice.
    await deliver_snapshot(runtime, _snapshot_with_new_node())
    await hass.async_block_till_done()
    climate_entities = [
        entity
        for entity in runtime.services.climate
        if entity.entity_id == "climate.desk_heater"
    ]
    assert len(climate_entities) == 1


async def test_new_device_is_materialized_without_reload(
    hass, mock_smartbox, config_entry
):
    """A newly paired box gets its box and node entities in place."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_smartbox.add_device(
        {
            "dev_id": "device_3",
            "name": "Device 3",
            "product_id": "product_id_3",
            "fw_version": "fw_version_3",
            "serial_id": "serial_id_3",
        },
        {
            "addr": 0,
            "name": "Device 3 0",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_3_0",
            "fw_version": "fw_version_3_0",
            "serial_id": "serial_id_3_0",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )

    await deliver_snapshot(
        config_entry.runtime_data,
        [
            {
                "id": "home_1",
                "devs": [
                    {
                        "dev_id": "device_3",
                        "devData": {
                            "connected": True,
                            "away_status": {"away": False},
                            "nodes": [
                                {
                                    "type": "htr",
                                    "addr": 0,
                                    "status": {"stemp": "20.0", "units": "C"},
                                    "setup": {"priority": "low"},
                                    "version": {"pid": "081c", "hw_version": "2.3"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    )
    await hass.async_block_till_done()

    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues
    assert hass.states.get("binary_sensor.device_3_connectivity") is not None
    assert hass.states.get("climate.device_3_0") is not None
    assert hass.states.get("number.device_3_power_limit") is not None
    # The box entry was registered before the node entity, so the node is
    # linked as a connected device of the new box.
    registry = dr.async_get(hass)
    box_device = get_device_by_identifier(registry, (DOMAIN, "device_3"))
    node_device = get_device_by_identifier(registry, (DOMAIN, "device_3_0"))
    assert box_device is not None
    assert node_device is not None
    assert node_device.via_device_id == box_device.id


async def test_a_known_node_does_not_raise(hass, mock_smartbox, config_entry):
    """The first snapshot reports the setup-time nodes; none is 'new'."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await deliver_snapshot(
        config_entry.runtime_data,
        [
            {
                "id": "home_1",
                "devs": [
                    {
                        "dev_id": "device_1",
                        "devData": {
                            "connected": True,
                            "away_status": {"away": False},
                            "nodes": [
                                {
                                    "type": "htr",
                                    "addr": 0,
                                    "status": {"stemp": "20.0", "units": "C"},
                                    "setup": {"priority": "low"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    )
    await hass.async_block_till_done()

    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues


async def test_refresh_retries_until_rest_lists_the_node(
    hass, mock_smartbox, config_entry
):
    """A REST response from before the pairing is retried, not surfaced."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )
    refreshed = await discover_catalog(
        runtime.session._client, runtime.identity.devices[0].reseller
    )

    with patch.object(
        runtime.session,
        "refresh_catalog",
        new=AsyncMock(
            side_effect=[
                runtime.session.catalog,
                refreshed,
            ]
        ),
    ):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await hass.async_block_till_done()

    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues
    assert hass.states.get("climate.desk_heater") is not None


async def test_pause_defers_and_resume_materializes(hass, mock_smartbox, config_entry):
    """A paused watcher queues membership without touching the platforms."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )

    await runtime.membership.async_pause()
    await deliver_snapshot(runtime, _snapshot_with_new_node())
    await hass.async_block_till_done()
    assert hass.states.get("climate.desk_heater") is None
    assert runtime.membership.new_nodes

    runtime.membership.resume()
    await hass.async_block_till_done()
    assert hass.states.get("climate.desk_heater") is not None


async def test_close_prevents_new_refresh_tasks(hass, mock_smartbox, config_entry):
    """A closed watcher ignores late membership frames."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )
    runtime.membership.close()

    await deliver_snapshot(runtime, _snapshot_with_new_node())
    await hass.async_block_till_done()
    assert hass.states.get("climate.desk_heater") is None
    assert runtime.membership.facts["new_nodes"] == []


def test_labels_are_bounded():
    """A server-controlled node name cannot make the issue payload unbounded."""
    rendered = _format_labels(["x" * 500])
    assert "…" in rendered
    assert len(rendered) <= membership_mod._MAX_LABEL_LENGTH


async def test_refresh_failure_falls_back_to_the_reload_issue(
    hass, mock_smartbox, config_entry
):
    """A failing REST refresh surfaces the pending node instead of dying."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )

    with patch.object(
        runtime.session,
        "refresh_catalog",
        new=AsyncMock(side_effect=RuntimeError("backend down")),
    ):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await hass.async_block_till_done()

    issue = ir.async_get(hass).issues[(DOMAIN, node_added_issue_id(config_entry))]
    assert issue.translation_placeholders == {"nodes": "Desk Heater"}
    assert hass.states.get("climate.desk_heater") is None


async def test_pause_cancels_an_in_flight_refresh(hass, mock_smartbox, config_entry):
    """Pause waits for the in-flight refresh before the platforms unload."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )
    started = asyncio.Event()

    async def slow_discover():
        started.set()
        await asyncio.sleep(60)
        msg = "cancelled refresh should not return"
        raise AssertionError(msg)

    with patch.object(runtime.session, "refresh_catalog", new=slow_discover):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await started.wait()
        await runtime.membership.async_pause()
        assert hass.states.get("climate.desk_heater") is None

    runtime.membership.resume()
    await hass.async_block_till_done()
    assert hass.states.get("climate.desk_heater") is not None


async def test_a_transient_refresh_failure_is_retried_with_the_backoff(
    hass, mock_smartbox, config_entry, monkeypatch
):
    """One REST hiccup is retried; the issue waits for the last attempt."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    mock_smartbox.add_node(
        "device_1",
        {
            "addr": 2,
            "name": "Desk Heater",
            "type": SmartboxNodeType.HTR,
            "product_id": "product_id_1_2",
            "fw_version": "fw_version_1_2",
            "serial_id": "serial_id_1_2",
        },
        setup=mock_smartbox._node_setup["device_1"][0],
        status=mock_smartbox._node_status["device_1"][0],
        prog=mock_smartbox._node_prog["device_1"][0],
    )
    refreshed = await discover_catalog(
        runtime.session._client, runtime.identity.devices[0].reseller
    )
    delays: list[float] = []

    async def instant_sleep(delay=0):
        delays.append(delay)

    # Rebind only the watcher's reference: the engine's supervision keeps the
    # real seam (an instant global sleep would spin it).
    monkeypatch.setattr(membership_mod, "timing", SimpleNamespace(sleep=instant_sleep))
    monkeypatch.setattr(membership_mod, "_REFRESH_BACKOFF_SECONDS", (5.0, 15.0, 45.0))

    with patch.object(
        runtime.session,
        "refresh_catalog",
        new=AsyncMock(
            side_effect=[
                RuntimeError("transient"),
                refreshed,
            ]
        ),
    ):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await hass.async_block_till_done()

    assert delays == [0.0, 5.0]
    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues
    assert hass.states.get("climate.desk_heater") is not None


async def test_a_reconcile_failure_raises_the_reload_issue(
    hass, mock_smartbox, config_entry
):
    """An identity that cannot be reconciled surfaces the pending node."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    with patch.object(
        runtime.membership, "_reconcile", side_effect=RuntimeError("bad identity")
    ):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await hass.async_block_till_done()

    issue = ir.async_get(hass).issues[(DOMAIN, node_added_issue_id(config_entry))]
    assert issue.translation_placeholders == {"nodes": "Desk Heater"}
    # The entity was built from the merged catalog before reconciliation
    # failed; the issue keeps the node visible for the next reload attempt.
    assert hass.states.get("climate.desk_heater") is not None


async def test_a_pending_node_that_vanished_clears_without_an_issue(
    hass, mock_smartbox, config_entry
):
    """A phantom addition the store no longer holds cannot pin the issue."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    runtime.membership._pending["device_1_9"] = membership_mod._PendingNode(
        label="Ghost Heater", dev_id="device_1", node_key="htr/9"
    )

    runtime.membership._raise_issue()

    assert (DOMAIN, node_added_issue_id(config_entry)) not in ir.async_get(hass).issues
    assert runtime.membership.new_nodes == ()


async def test_resume_without_pending_keeps_the_watcher_idle(
    hass, mock_smartbox, config_entry
):
    """A refused unload that resumes with nothing queued starts no refresh."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    runtime.membership.resume()

    assert runtime.membership._refresh_task is None


async def test_a_removal_during_refresh_is_swept_after_refresh(
    hass, mock_smartbox, config_entry
):
    """A node omitted by the refreshed catalog is queued even with no diff."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    membership = runtime.membership
    removed = next(
        node
        for node in runtime.identity.nodes
        if node.node_type == SmartboxNodeType.HTR
    )
    refreshed = runtime.session.catalog.without_node(removed.dev_id, removed.node_key)
    assert removed.node_id in membership._known_nodes

    with patch.object(
        runtime.session,
        "refresh_catalog",
        new=AsyncMock(return_value=refreshed),
    ):
        await membership._async_refresh()

    assert removed.node_id in membership._removals
    membership.close()
    await hass.async_block_till_done()


async def test_a_closed_watcher_stops_before_the_first_attempt(
    hass, mock_smartbox, config_entry
):
    """A close that lands before the loop starts refreshes nothing."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    runtime.membership.close()

    with patch.object(
        runtime.session,
        "refresh_catalog",
        new=AsyncMock(side_effect=AssertionError("must not refresh")),
    ):
        await runtime.membership._async_refresh()

    assert runtime.membership._refresh_task is None


async def test_close_cancels_an_in_flight_refresh(hass, mock_smartbox, config_entry):
    """Unloading the entry stops a refresh that is still reading REST."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    started = asyncio.Event()

    async def slow_discover():
        started.set()
        await asyncio.sleep(60)
        msg = "cancelled refresh should not return"
        raise AssertionError(msg)

    with patch.object(runtime.session, "refresh_catalog", new=slow_discover):
        await deliver_snapshot(runtime, _snapshot_with_new_node())
        await started.wait()
        runtime.membership.close()
        await hass.async_block_till_done()

    assert hass.states.get("climate.desk_heater") is None
    assert runtime.membership._refresh_task is None


async def test_a_new_node_on_an_unknown_device_labels_the_device(
    hass, mock_smartbox, config_entry
):
    """A device the setup never saw is named in the pending label."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    await runtime.membership._on_change(
        CatalogChanged(
            CatalogDiff(nodes_added=(NodeEntry("device_9", "htr", 0, "Attic"),))
        )
    )
    await runtime.membership.async_pause()

    assert runtime.membership.new_nodes == ("Attic (device_9)",)


def test_more_than_ten_labels_are_summarized():
    """The issue payload bounds how many node names it lists."""
    rendered = _format_labels([f"node {index}" for index in range(12)])
    assert "node 9" in rendered
    assert "node 10" not in rendered
    assert rendered.endswith("…")


def test_non_printable_label_characters_are_dropped():
    assert _format_labels(["Attic\nHeater\x00"]) == "AtticHeater"


# --- confirmed removal (stale-devices) ---


async def test_a_removed_node_is_removed_after_confirmation(
    hass, mock_smartbox, config_entry
):
    """A node absent from the push and the REST list is removed with entities."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    device = get_device_by_identifier(registry, (DOMAIN, "device_1_1"))
    assert device is not None
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_device(entity_registry, device.id)
    ]
    assert entity_ids
    membership = _without_node(_live_membership(runtime), "device_1_1")

    with patch.object(
        runtime.session,
        "read_membership",
        new=AsyncMock(return_value=membership),
    ):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is None
    assert all(hass.states.get(entity_id) is None for entity_id in entity_ids)
    assert runtime.membership.facts["pending_removals"] == []
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_0")) is not None


async def test_a_contradicted_removal_cancels_and_heals_the_store(
    hass, mock_smartbox, config_entry
):
    """REST listing the node again cancels removal and restores its shell."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    membership = _live_membership(runtime)

    with patch.object(
        runtime.session,
        "read_membership",
        new=AsyncMock(return_value=membership),
    ):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None
    assert runtime.session.node("device_1", "acm/1") is not None
    assert runtime.membership.facts["pending_removals"] == []


async def test_a_returning_node_cancels_the_pending_removal(
    hass, mock_smartbox, config_entry, monkeypatch
):
    """A node back in the next list is never removed, even mid-grace."""
    monkeypatch.setattr(membership_mod, "_REMOVAL_GRACE_SECONDS", 3600.0)
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)

    await deliver_update(
        runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
    )
    assert runtime.membership.facts["pending_removals"]

    await deliver_update(runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITH_ACM})
    await hass.async_block_till_done()

    assert runtime.membership.facts["pending_removals"] == []
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None


async def test_a_failed_confirmation_never_removes_and_is_retried(
    hass, mock_smartbox, config_entry, caplog
):
    """A failed membership read is retried; removal waits for a clean read."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    membership = _without_node(_live_membership(runtime), "device_1_1")

    with (
        patch.object(
            runtime.session,
            "read_membership",
            new=AsyncMock(side_effect=[SmartboxError("down"), membership]),
        ),
        caplog.at_level(logging.WARNING, logger=membership_mod.__name__),
    ):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is None
    assert any("Could not confirm" in record.message for record in caplog.records)


async def test_an_unconfirmed_node_list_keeps_the_device(
    hass, mock_smartbox, config_entry, monkeypatch
):
    """A box whose node list was not fully parsed never proves a node gone."""
    monkeypatch.setattr(membership_mod, "_REMOVAL_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(membership_mod, "_REMOVAL_RETRY_SECONDS", (3600.0,))
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    membership = replace(
        _without_node(_live_membership(runtime), "device_1_1"),
        unconfirmed_dev_ids=frozenset({"device_1"}),
    )
    read = AsyncMock(return_value=membership)

    with patch.object(runtime.session, "read_membership", new=read):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        for _ in range(5):
            await asyncio.sleep(0)

    assert read.await_count >= 1
    # Stop the waiting confirmation task so the test does not hang on it.
    await runtime.membership.async_pause()
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None
    assert runtime.membership.facts["pending_removals"]


async def test_a_missing_box_is_removed_with_its_node_devices(
    hass, mock_smartbox, config_entry
):
    """A box absent from a non-empty snapshot removes the box and its nodes."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    assert get_device_by_identifier(registry, (DOMAIN, "device_2")) is not None
    node_ids = sorted(
        identifier
        for identifier in runtime.membership.live_identifiers
        if identifier.startswith("device_2_")
    )
    assert node_ids
    membership = _without_dev(_live_membership(runtime), "device_2")

    with patch.object(
        runtime.session,
        "read_membership",
        new=AsyncMock(return_value=membership),
    ):
        await deliver_snapshot(runtime, _snapshot_device_1_only())
        await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_2")) is None
    for node_id in node_ids:
        assert get_device_by_identifier(registry, (DOMAIN, node_id)) is None
    assert get_device_by_identifier(registry, (DOMAIN, "device_1")) is not None


async def test_incomplete_discovery_defers_setup_reconciliation(
    hass, mock_smartbox, config_entry
):
    """A partial setup discovery never makes a live device look stale."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "device_1_98")},
        name="Old Heater",
    )
    membership = runtime.membership
    membership._removals.clear()
    membership._identity = replace(
        runtime.identity, catalog=replace(runtime.identity.catalog, complete=False)
    )

    membership.async_start()
    await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_98")) is not None
    assert membership.facts["pending_removals"] == []


async def test_close_stops_a_pending_removal(
    hass, mock_smartbox, config_entry, monkeypatch
):
    """Closing the watcher cancels the confirmation without a registry write."""
    monkeypatch.setattr(membership_mod, "_REMOVAL_GRACE_SECONDS", 3600.0)
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)

    await deliver_update(
        runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
    )
    assert runtime.membership.facts["pending_removals"]

    runtime.membership.close()
    await asyncio.sleep(0)

    assert runtime.membership._removal_task is None
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None


async def test_a_lost_node_is_not_a_membership_removal(
    hass, mock_smartbox, config_entry
):
    """Power loss (``sync_status: lost``) is availability, not membership."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)

    await deliver_update(runtime, "device_1", "/htr/0/status", {"sync_status": "lost"})
    await hass.async_block_till_done()

    assert runtime.membership.facts["pending_removals"] == []
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_0")) is not None


async def test_setup_removes_devices_missing_from_discovery(
    hass, mock_smartbox, config_entry
):
    """A device removed while Home Assistant was off is reconciled at setup."""
    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "device_1_99")},
        name="Old Heater",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_99")) is None


async def test_a_returning_node_restores_its_device_and_entity_ids(
    hass, mock_smartbox, config_entry
):
    """Removal keeps the deleted entries, so a re-pair restores the old ids."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    device = get_device_by_identifier(registry, (DOMAIN, "device_1_1"))
    assert device is not None
    original_device_id = device.id
    entity_ids = [
        entry.entity_id
        for entry in er.async_entries_for_device(entity_registry, device.id)
    ]
    membership = _without_node(_live_membership(runtime), "device_1_1")

    with patch.object(
        runtime.session,
        "read_membership",
        new=AsyncMock(return_value=membership),
    ):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        await hass.async_block_till_done()
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is None

    # The account lists it again: the node-list frame re-adds the shell and
    # the builder reconstructs the entities from the REST identity.
    await deliver_update(runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITH_ACM})
    await hass.async_block_till_done()

    restored = get_device_by_identifier(registry, (DOMAIN, "device_1_1"))
    assert restored is not None
    assert restored.id == original_device_id
    for entity_id in entity_ids:
        assert entity_registry.async_get(entity_id) is not None
        assert hass.states.get(entity_id) is not None


async def test_confirmation_gives_up_after_bounded_failed_reads(
    hass, mock_smartbox, config_entry
):
    """A permanently broken account read ends the task, keeping the device."""
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)
    read = AsyncMock(side_effect=SmartboxError("down"))

    with patch.object(runtime.session, "read_membership", new=read):
        await deliver_update(
            runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
        )
        await hass.async_block_till_done()

    assert read.await_count == membership_mod._REMOVAL_MAX_FAILURES
    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None
    assert runtime.membership.facts["pending_removals"]
    assert runtime.membership._removal_task is None


async def test_unload_cancels_a_pending_removal(
    hass, mock_smartbox, config_entry, monkeypatch
):
    """No registry write happens after the entry starts unloading."""
    monkeypatch.setattr(membership_mod, "_REMOVAL_GRACE_SECONDS", 3600.0)
    runtime = await _setup_and_seed(hass, mock_smartbox, config_entry)
    registry = dr.async_get(hass)

    await deliver_update(
        runtime, "device_1", "/mgr/nodes", {"nodes": NODES_WITHOUT_ACM}
    )
    assert runtime.membership.facts["pending_removals"]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert get_device_by_identifier(registry, (DOMAIN, "device_1_1")) is not None


async def test_refresh_diff_queues_live_removals(hass, mock_smartbox, config_entry):
    """A removal seen during a refresh is queued, not left to the stale sweep."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    watcher = config_entry.runtime_data.membership
    watcher._queue_node_removal = MagicMock()
    watcher._queue_box_removal = MagicMock()
    diff = CatalogDiff(
        nodes_removed=(("device_1", "htr/2"),),
        devices_removed=("device_2",),
    )
    watcher._handle_refresh_diff(diff)
    watcher._queue_node_removal.assert_called_once_with("device_1", "htr/2")
    watcher._queue_box_removal.assert_called_once_with("device_2")
