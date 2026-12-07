"""Stack-seeding and hand-built-world helpers shared by the test suites.

``seed_stack`` drives the full ws-snapshot harness: it delivers the mock world
to the engine through the runtime's FakeTransport and lets tests push the
confirming frames a live device sends after accepted writes (``confirm_write``
/ ``confirm_setup_write`` / the setup delta ``push_setup_update`` / raw
``push_status``). ``engine_with_node`` and ``NoopFanout`` serve the
property-level tests that need one node in a world without the HA harness; the
single private ``_world`` poke lives in that helper.

The FakeSmartbox models the SERVER side only: the fixture routes the client's
POSTs to it (see ``build_fake_world`` and conftest), so writes mutate its state
and are asserted through ``fake.requests`` - the fake pushes no frames itself,
so tests deliver the confirming ones explicitly.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from smartbox.core.engine import SmartboxEngine
from smartbox.core.state import DeviceState, NodeState, WorldState, node_key
from smartbox.protocol import Snapshot, Update
from smartbox.protocol.client import NodeRef
from smartbox.protocol.values import is_lost
from smartbox.session import DeviceCatalog, DeviceEntry, NodeEntry, SmartboxSession

from custom_components.smartbox.const import DOMAIN, SmartboxNodeType
from custom_components.smartbox.identity import SmartboxDeviceInfo, SmartboxNodeInfo
from tests.fake_api import FakeSmartbox

if TYPE_CHECKING:
    from collections.abc import Mapping

_UNSET = object()


def make_device(
    *,
    dev_id: str = "dev",
    name: str = "Box",
    home_id: str | None = "home",
    reseller: object | None = None,
    box_power_limit_available: bool = True,
) -> SmartboxDeviceInfo:
    """Build a real device view over one catalog entry."""
    return SmartboxDeviceInfo(
        DeviceEntry(
            dev_id=dev_id,
            home_id=home_id,
            name=name,
            model_id=None,
            sw_version=None,
            serial_number=None,
            reseller=reseller,  # type: ignore[arg-type]
            box_power_limit_available=box_power_limit_available,
        )
    )


def make_node(
    device: SmartboxDeviceInfo,
    *,
    node_type: str,
    addr: int = 0,
    name: str | None = "Node",
    pid: str | None = None,
    fw_version: str | None = None,
    setup: Mapping[str, object] | None = None,
    status: Mapping[str, object] | None = None,
) -> SmartboxNodeInfo:
    """Build a real node view over one catalog entry."""
    version: dict[str, str] = {}
    if pid is not None:
        version["pid"] = pid
    if fw_version is not None:
        version["fw_version"] = fw_version
    return SmartboxNodeInfo(
        entry=NodeEntry(
            dev_id=device.dev_id,
            node_type=node_type,
            addr=addr,
            name=name,
            version=version,
            setup=dict(setup or {}),
            status=dict(status or {}),
        ),
        device=device,
    )


def node_with(
    node: SmartboxNodeInfo,
    *,
    node_type: object = _UNSET,
    name: object = _UNSET,
    pid: object = _UNSET,
    fw_version: object = _UNSET,
    setup: object = _UNSET,
    status: object = _UNSET,
) -> SmartboxNodeInfo:
    """Return a node view with selected discovery fields replaced."""
    version = dict(node.entry.version)
    if pid is not _UNSET:
        if pid is None:
            version.pop("pid", None)
        else:
            version["pid"] = str(pid)
    if fw_version is not _UNSET:
        if fw_version is None:
            version.pop("fw_version", None)
        else:
            version["fw_version"] = str(fw_version)
    entry = replace(
        node.entry,
        node_type=node.node_type if node_type is _UNSET else str(node_type),
        name=node.entry.name if name is _UNSET else name,  # type: ignore[arg-type]
        version=version,
        setup=node.entry.setup if setup is _UNSET else dict(setup),  # type: ignore[arg-type]
        status=node.entry.status if status is _UNSET else dict(status),  # type: ignore[arg-type]
    )
    return SmartboxNodeInfo(entry=entry, device=node.device)


class NoopFanout:
    """Fan-out double for property tests (no engine subscription)."""

    def register_node(self, *_args):
        return lambda: None


def session_for(
    engine: SmartboxEngine,
    node: SmartboxNodeInfo | None = None,
    *,
    transport: object | None = None,
) -> SmartboxSession:
    """Wrap a hand-built test engine in the session facade."""
    catalog = DeviceCatalog()
    if node is not None:
        catalog = DeviceCatalog(
            devices=(node.device.entry,),
            nodes=(node.entry,),
        )
    return SmartboxSession(catalog=catalog, engine=engine, transport=transport)


def engine_with_node(
    *,
    dev_id: str,
    node_type: str,
    addr: int = 0,
    status: Mapping[str, object] | None = None,
    setup: Mapping[str, object] | None = None,
    version: Mapping[str, object] | None = None,
    away: Mapping[str, object] | None = None,
    host: object | None = None,
) -> SmartboxEngine:
    """Install one hand-built node in a fresh engine world.

    The single private ``_world`` poke keeps property tests out of the HA
    harness; every other step uses the engine's public API.
    """
    engine = SmartboxEngine(host)
    node = NodeState(
        status=dict(status or {}),
        setup=dict(setup or {}),
        version=dict(version) if version else None,
    )
    device = DeviceState(
        dev_id=dev_id,
        away=dict(away or {}),
        node_states={node_key(node_type, addr): node},
    )
    object.__setattr__(engine, "_world", WorldState(devices={dev_id: device}))
    return engine


def ref(node_info) -> NodeRef:
    """NodeRef for a mock node-info dict."""
    return NodeRef(node_info["type"], str(node_info["addr"]))


def status_path(node_info) -> str:
    return f"/{node_info['type']}/{node_info['addr']}/status"


async def build_fake_world(mock_smartbox):
    """Build the FakeSmartbox server state from the mock world.

    The fixture owns this so the client's POST routing exists before any
    test writes; ``seed_stack`` then delivers the fake's snapshot to the
    runtime the fixture's seams built.
    """
    fake = FakeSmartbox()
    for device in await mock_smartbox.session.get_devices():
        dev_id = device["dev_id"]
        fake.add_device(
            dev_id,
            away=await mock_smartbox.session.get_device_away_status(dev_id),
            power_limit=await mock_smartbox.session.get_device_power_limit(dev_id),
        )
        for node_info in await mock_smartbox.session.get_nodes(dev_id):
            fake.add_node(
                dev_id,
                ref(node_info),
                status=await mock_smartbox.session.get_status(dev_id, node_info),
                setup=await mock_smartbox.session.get_node_setup(dev_id, node_info),
                prog=(await mock_smartbox.session.get_node_prog(dev_id, node_info))[
                    "prog"
                ]
                if node_info["type"] != SmartboxNodeType.PMO
                else None,
                version=await mock_smartbox.session.get_node_version(dev_id, node_info),
            )
    return fake


async def deliver_snapshot(runtime, payload) -> None:
    """Feed one snapshot through the session (the live transport's shape)."""
    await runtime.session.ingest_event(Snapshot(payload))


async def deliver_update(runtime, dev_id, path, body) -> None:
    """Feed one pushed frame through the session."""
    await runtime.session.ingest_event(Update(dev_id=dev_id, path=path, body=body))


async def seed_stack(hass, mock_smartbox):
    """Deliver the mock world to the engine as the ws snapshot.

    Returns the runtime and the fixture's FakeSmartbox, which the client's
    POSTs are routed to.
    """
    runtime = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    fake = await build_fake_world(mock_smartbox)
    mock_smartbox.write_router.host = fake
    await deliver_snapshot(runtime, fake.snapshot_payload())
    # Snapshots leave the availability slot unknown by design; a live
    # device's first ok push marks it available, so deliver that push.
    for device in await mock_smartbox.session.get_devices():
        dev_id = device["dev_id"]
        for node_info in await mock_smartbox.session.get_nodes(dev_id):
            body = await fake.get_node_status(dev_id, ref(node_info))
            if not is_lost(body):
                await deliver_update(runtime, dev_id, status_path(node_info), body)
    await hass.async_block_till_done()
    return runtime, fake


async def push_status(hass, runtime, dev_id, node_info, body) -> None:
    await deliver_update(runtime, dev_id, status_path(node_info), body)
    await hass.async_block_till_done()


async def confirm_write(hass, runtime, fake, dev_id, node_info) -> None:
    """Deliver the ok status frame that confirms a write (live behavior).

    The core arms a pending-write confirmation per write; without the
    confirming frame the window expires into Unavailable - exactly what
    a live unreachable node does. A live reachable device pushes this
    frame; the fake (state-only) does not, so the tests deliver it.
    """
    node_ref = ref(node_info)
    body = await fake.get_node_status(dev_id, node_ref)
    await push_status(hass, runtime, dev_id, node_info, body)


async def push_setup_update(hass, runtime, fake, dev_id, node_info, changes):
    """Deliver a setup delta frame (the wire pushes the FULL setup body)."""
    node_ref = ref(node_info)
    body = await fake.get_node_setup(dev_id, node_ref)
    body.update(changes)
    await deliver_update(
        runtime, dev_id, f"/{node_info['type']}/{node_info['addr']}/setup", body
    )
    await hass.async_block_till_done()


async def confirm_setup_write(hass, runtime, fake, dev_id, node_info):
    """Deliver the full-setup body frame that confirms a setup write."""
    node_ref = ref(node_info)
    body = await fake.get_node_setup(dev_id, node_ref)
    await deliver_update(
        runtime, dev_id, f"/{node_info['type']}/{node_info['addr']}/setup", body
    )
    await hass.async_block_till_done()
