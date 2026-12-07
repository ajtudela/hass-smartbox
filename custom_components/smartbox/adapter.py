"""HA adapter: entity base, change fan-out + typed state accessors.

Entities read the session's live state rather than holding state: state is
fetched per-change from the session, updates arrive through ONE shared session
subscription (the fan-out below), and wire-shaped values are decoded with the
:mod:`smartbox.protocol.values` primitives.

The session returns an unsubscribe callable, so ``EngineChangeFanOut`` holds
ONE subscription for the runtime's lifetime, routes changes to per-entity sync
callbacks, and releases the subscription at teardown. Entities register on
``async_added_to_hass`` and unregister on ``async_will_remove_from_hass``; the
runtime builder creates the fan-out once per entry (``SmartboxRuntime.fanout``).

Callbacks are sync and run inline on the event loop (the engine awaits its
handlers inside ``_notify``), so a callback calls ``async_write_ha_state()``
directly.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Mapping
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from smartbox.core import (
    Change,
    DeviceRemoved,
    FeedChange,
    NodeAdded,
    NodeChange,
    NodeRemoved,
    NodeState,
    node_key,
)
from smartbox.device import BoostOptions, controller_for, product_code
from smartbox.device.profile import ControllerProfile, resolve_profile
from smartbox.device.view import NodeView
from smartbox.protocol.client import NodeRef
from smartbox.protocol.errors import SmartboxError
from smartbox.session import CatalogChanged

from .const import CONF_DISPLAY_ENTITY_PICTURES, DOMAIN
from .devices import node_link
from .exceptions import user_error
from .product import product_label

if TYPE_CHECKING:
    from smartbox.core.state import DeviceState
    from smartbox.device import NodeFacts
    from smartbox.protocol.reseller import SmartboxReseller
    from smartbox.session import SmartboxSession

    from . import SmartboxConfigEntry, SmartboxRuntime
    from .identity import SmartboxDeviceInfo, SmartboxNodeInfo

__all__ = [
    "EngineChangeFanOut",
    "SmartboxAdapterEntity",
    "SmartboxBoxAdapterEntity",
    "SmartboxNodeAdapterEntity",
]


ChangeCallback = Callable[[Change], None]
Unregister = Callable[[], None]

_LOGGER = logging.getLogger(__name__)


class EngineChangeFanOut:
    """ONE engine subscriber; routes changes to filtered entity callbacks.

    Registered per entity as ``(dev_id, node_key, callback)``: a ``None``
    node_key matches device-level changes, a node_key matches that node's
    ``NodeChange``s. A node registration ALSO receives its device's changes,
    because device slots are rendered inside node entities (climate's
    ``PRESET_AWAY`` comes from the device away flag). Callbacks are sync and
    receive the raw ``Change``.

    With zero registrations the fan-out is a no-op. ``close`` releases the
    session subscription.
    """

    def __init__(self, session: SmartboxSession) -> None:
        """Subscribe to the session's change stream."""
        self._regs: list[tuple[str, str | None, ChangeCallback]] = []
        self._closed = False
        self._unsubscribe = session.subscribe(self._on_change)

    def close(self) -> None:
        """Release the session subscription; idempotent."""
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        self._regs.clear()

    def register_node(
        self, dev_id: str, node_key: str, callback: ChangeCallback
    ) -> Unregister:
        """Register a node-level callback; return its unregister callable."""
        return self._register(dev_id, node_key, callback)

    def register_device(self, dev_id: str, callback: ChangeCallback) -> Unregister:
        """Register a device-level callback; return its unregister callable."""
        return self._register(dev_id, None, callback)

    def _register(
        self, dev_id: str, node_key: str | None, callback: ChangeCallback
    ) -> Unregister:
        if self._closed:
            return lambda: None
        reg = (dev_id, node_key, callback)
        self._regs.append(reg)

        def _unregister() -> None:
            with contextlib.suppress(ValueError):
                self._regs.remove(reg)

        return _unregister

    async def _on_change(self, change: Change | CatalogChanged) -> None:  # noqa: C901
        if self._closed:
            return
        if isinstance(change, CatalogChanged):
            # Catalog membership drives the membership watcher; entities keep
            # rendering live state from their registered callbacks.
            return
        if isinstance(change, (NodeAdded, NodeRemoved, DeviceRemoved)):
            # Membership changes are not entity state: the membership watcher
            # owns additions and removals, and a removed node's slot changes
            # never arrive. The node's own availability change is separate.
            return
        if isinstance(change, FeedChange):
            # Feed state is global: every entity re-renders, because every
            # value in the store is stale while the feed is down. Every
            # branch iterates a COPY: a callback may register or unregister
            # (an entity added or removed from a state-changed listener), and
            # a live list would silently skip registrations.
            for _reg_dev, _reg_key, callback in list(self._regs):
                self._call(callback, change)
            return
        if isinstance(change, NodeChange):
            for reg_dev, reg_key, callback in list(self._regs):
                if reg_dev == change.dev_id and reg_key == change.node_key:
                    self._call(callback, change)
            return
        # DeviceChange: the device's own entities AND every node entity of
        # that device (device slots render inside node entities too).
        for reg_dev, _reg_key, callback in list(self._regs):
            if reg_dev == change.dev_id:
                self._call(callback, change)

    @staticmethod
    def _call(callback: ChangeCallback, change: Change) -> None:
        """Invoke one entity callback, isolating its failures."""
        try:
            callback(change)
        except Exception:  # one bad entity must not starve the rest
            # Per-registration isolation mirrors the engine's per-subscriber
            # isolation: a failing entity callback must not keep the other
            # entities of the change from rendering.
            _LOGGER.exception("Entity change callback raised; continuing")


class SmartboxAdapterEntity(Entity):
    """Base for entities backed by the core engine.

    Node-level entities take ``(runtime, fanout, dev_id, node_key)``;
    device-level ("box") entities take ``(runtime, fanout, dev_id)``. Both read
    state on demand from the engine's copy-on-write store.

    Availability is the feed's liveness first: a down feed makes every stored
    value stale, so nothing renders available while it lasts. Then it is the
    node's own ``available`` slot for node entities - the ``None`` "unknown"
    value renders UNAVAILABLE, so an entity never guesses availability before
    the wire confirms it - or the device's presence in the store for box
    entities. The box connectivity sensor overrides this and reports
    ``DeviceState.connected`` as its STATE.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        runtime: SmartboxRuntime,
        fanout: EngineChangeFanOut,
        dev_id: str,
        node_key: str | None = None,
    ) -> None:
        """Store the runtime and entity addressing.

        Subclasses own registry identity; this base only addresses the store.
        """
        self._runtime = runtime
        self._fanout = fanout
        self._dev_id = dev_id
        self._node_key = node_key
        self._unregister: Unregister | None = None

    def _apply_display_entity_picture(
        self, entry: SmartboxConfigEntry, reseller: SmartboxReseller
    ) -> None:
        """Honor the reseller-entity-picture option (shared by both bases)."""
        if entry.options.get(CONF_DISPLAY_ENTITY_PICTURES, False) is True:
            self._attr_entity_picture = f"{reseller.web_url}img/favicon.ico"

    def _node_state(self) -> NodeState | None:
        """Return the current node state, or None while it is unknown."""
        if self._node_key is None:
            return None
        return self._runtime.session.node(self._dev_id, self._node_key)

    def _device_state(self) -> DeviceState | None:
        """Return the current device state, or None while it is unknown."""
        return self._runtime.session.device(self._dev_id)

    @property
    def available(self) -> bool:
        """None (unknown) renders unavailable; see class docstring.

        A down feed short-circuits to unavailable whatever the store holds -
        every slot in it is stale while the wire is silent. The engine's grace
        window keeps the vendor's scheduled token-expiry reconnect out of this
        signal.

        A box entity's availability is the FEED's alone: ``connected: false``
        is the backend's liveness session for the box, not a statement that its
        data is stale (the box keeps reporting through that window:
        docs/api-contract.md §6.4), so gating on it locked the box controls for
        as long as the session stayed down. The connectivity sensor reports the
        flag as its STATE and overrides this.
        """
        if not self._runtime.session.feed.available:
            return False
        if self._node_key is None:
            return self._device_state() is not None
        node = self._node_state()
        return node is not None and node.available is True

    async def async_request_call[T](self, coro: Coroutine[Any, Any, T]) -> T:
        """Run one Home Assistant action, translating API failures.

        Home Assistant shows the message of a ``HomeAssistantError`` to the
        user; a protocol error would surface as an unexpected exception with a
        traceback. The custom domain services call entity methods directly and
        keep their own, more specific translations.
        """
        try:
            return await super().async_request_call(coro)
        except SmartboxError as ex:
            msg = "action_failed"
            raise user_error(
                msg,
                entity_id=self.entity_id or "",
                error=str(ex),
            ) from ex

    async def async_added_to_hass(self) -> None:
        """Subscribe to the shared fan-out with this entity's filter."""
        await super().async_added_to_hass()
        if self._node_key is None:
            self._unregister = self._fanout.register_device(
                self._dev_id, self._async_change
            )
        else:
            self._unregister = self._fanout.register_node(
                self._dev_id, self._node_key, self._async_change
            )

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from the fan-out and drop the service target."""
        self._runtime.services.discard(self)
        if self._unregister is not None:
            self._unregister()
            self._unregister = None

    def _async_change(self, _change: Change) -> None:
        """Fan-out callback (sync, on the loop): refresh from the store."""
        # Capability attributes (number min/max/step, climate min/max) are a
        # cached_property in HA and depend on live store state: the node's
        # unit and max_stemp_limit arrive after the entity is added, so the
        # first cache would freeze the Celsius defaults forever.
        self.__dict__.pop("capability_attributes", None)
        self.async_write_ha_state()


class SmartboxNodeAdapterEntity(SmartboxAdapterEntity):
    """Node-level adapter entity: shared identity + device info + status.

    Owns what every node platform would otherwise repeat: registry identity
    (``unique_id`` = ``{node.node_id}_{attr_key}``, translation_key =
    ``attr_key``), the reseller display fields, the deep link, the
    entity-picture option, the node device_info and the ``_status`` view of the
    engine store. ``attr_key`` is the per-entity identity fragment
    (``"thermostat"``, ``"power"``, ``"lock"``, ...).
    """

    _node: SmartboxNodeInfo
    _ref: NodeRef

    def __init__(
        self,
        node: SmartboxNodeInfo,
        entry: SmartboxConfigEntry,
        runtime: SmartboxRuntime,
        fanout: EngineChangeFanOut,
        attr_key: str,
    ) -> None:
        """Store the node identity; address the engine store."""
        super().__init__(
            runtime=runtime,
            fanout=fanout,
            dev_id=node.dev_id,
            node_key=node_key(node.node_type, node.addr),
        )
        self._node = node
        self._ref = NodeRef(node.node_type, str(node.addr))
        self._entry_id = entry.entry_id
        self._attr_unique_id = f"{node.node_id}_{attr_key}"
        self._attr_translation_key = attr_key
        self._reseller = node.reseller
        web_url = node.reseller.web_url
        self._configuration_url = (
            f"{web_url}#/{node.home_id}"
            f"/dev/{node.node_id}/{node.node_type}/{node.addr}/setup"
            if web_url
            else None
        )
        self._apply_display_entity_picture(entry, node.reseller)
        _LOGGER.debug("Created node unique_id=%r", self.unique_id)

    def _runtime_facts(self) -> NodeFacts:
        """Return the session's live-precedence facts for this node.

        The session owns the projection. A hand-built test entity may not be
        attached to a session, so the fallback applies the same per-slot rule
        through ``NodeFacts.with_state`` instead of rebuilding a second
        precedence.
        """
        node = self._node
        runtime: SmartboxRuntime | None = getattr(self, "_runtime", None)
        if runtime is not None:
            dev_id = self._dev_id
            key = getattr(self, "_node_key", None) or node_key(
                node.node_type, node.addr
            )
            try:
                return runtime.session.facts(dev_id, key)
            except KeyError:
                _LOGGER.debug(
                    "Session catalog has no facts for %s/%s; using the node view",
                    dev_id,
                    key,
                )
        facts: NodeFacts = node.facts
        return facts.with_state(self._node_state())

    @property
    def _facts(self) -> NodeFacts:
        """The merged discovery/live facts for this node."""
        return self._runtime_facts()

    @property
    def _setup(self) -> Mapping[str, Any]:
        """The merged setup body (discovery fallback included)."""
        return self._facts.setup

    @property
    def _status(self) -> dict[str, Any]:
        """The merged status body (discovery fallback included)."""
        return dict(self._facts.status)

    @property
    def _node_view(self) -> NodeView:
        """A typed view over the merged discovery/live facts."""
        return NodeView.from_facts(self._facts)

    def _boost_options(self, facts: NodeFacts | None = None) -> BoostOptions:
        """Resolve the status-dependent boost surface for this entity."""
        resolved = self._runtime_facts() if facts is None else facts
        return controller_for(resolved).boost_options(resolved)

    @property
    def _live_pid(self) -> str | None:
        """The PID from the live version slot, falling back to discovery."""
        return self._facts.pid

    @property
    def _live_fw_version(self) -> str | None:
        """The firmware version from the live version slot, else discovery."""
        return self._facts.fw_version

    @property
    def _model_code(self) -> str | None:
        """The decoded product code from the merged version slot."""
        pid = self._facts.pid
        return product_code(pid) if pid is not None else None

    def _controller_profile(
        self, max_limit_c: float | None = None
    ) -> ControllerProfile:
        """Resolve the neutral controller profile from live identity facts.

        ``max_limit_c`` overrides the programme ceiling; the default keeps the
        controller catalogue. Callers that want the stored setup limit pass
        ``self._node_view.max_stemp_limit_c()``.
        """
        return resolve_profile(
            self._node.node_type,
            self._live_pid,
            self._live_fw_version,
            self._setup,
            max_limit_c=max_limit_c,
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return the node device info, linked to its box device."""
        pid = self._node.pid
        hw_version = self._node.hw_version
        fw_version = self._node.version.get("fw_version")
        info = DeviceInfo(
            identifiers={(DOMAIN, self._node.node_id)},
            name=self._node.name,
            manufacturer=self._reseller.name,
            # The vendor's EProductCodeValue enum gives the control category
            # from pid[2:4] (triac/relay heater, heater module, storage heater,
            # water storage heater, thermostat, valve, WiFi heater, power
            # monitor). The wire address stays in the model text for
            # diagnostics. A towel rail is an add-device/UI category, not a
            # PID code, so it shows its control category rather than being
            # guessed.
            model=(
                f"{product_label(self._node.node_type, pid)} "
                f"({self._node.node_type}, addr {self._node.addr})"
            ),
            model_id=str(pid) if pid else None,
            hw_version=str(hw_version) if hw_version else None,
            sw_version=str(fw_version) if fw_version else None,
            configuration_url=self._configuration_url,
        )
        link = node_link(self.hass, self._entry_id, self._node.dev_id)
        if isinstance(link, Mapping):
            # HA 2026.5-2026.7: DeviceInfo is the identifier-based TypedDict.
            info.update(link)
        else:
            # HA 2026.8+: DeviceInfo is a dataclass; set the field directly
            # instead of calling the deprecated DeviceInfo.update().
            for name in ("via_device", "via_device_id"):
                value = getattr(link, name, None)
                if value is not None:
                    setattr(info, name, value)
        return info


class SmartboxBoxAdapterEntity(SmartboxAdapterEntity):
    """Device-level ("box") adapter entity.

    The box (the gateway the nodes talk through) is its own HA device, and
    device-level data (connectivity, away status, power limit) belongs there.
    The ``SmartboxDeviceInfo`` identity from REST discovery is kept only for
    registry identity and device info; state reads go through the engine's
    device store.
    """

    _device: SmartboxDeviceInfo

    def __init__(
        self,
        device: SmartboxDeviceInfo,
        entry: SmartboxConfigEntry,
        runtime: SmartboxRuntime,
        fanout: EngineChangeFanOut,
        attr_key: str,
    ) -> None:
        """Store the device identity; address the engine store."""
        super().__init__(runtime=runtime, fanout=fanout, dev_id=device.dev_id)
        self._device = device
        self._attr_unique_id = f"{device.dev_id}_{attr_key}"
        self._attr_translation_key = attr_key
        self._reseller = device.reseller
        self._configuration_url = device.configuration_url
        self._apply_display_entity_picture(entry, device.reseller)

    @property
    def device_info(self) -> DeviceInfo:
        """Return the box device info (this base's formula)."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._dev_id)},
            name=self._device.name,
            manufacturer=self._reseller.name,
            model_id=str(self._device.model_id),
            sw_version=str(self._device.sw_version),
            serial_number=str(self._device.serial_number),
            configuration_url=self._configuration_url,
        )
