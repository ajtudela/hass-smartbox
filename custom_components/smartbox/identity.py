"""Identity views over the session catalog.

The neutral catalog owns discovery/topology: device names/model/fw/serial,
home ids, node names, PIDs, hw versions and the SETUP objects the
entity-creation gates check. This module maps those entries to the
Home-Assistant-facing records the platforms consume and keeps the integration's
gate vocabulary.

Two owners of one wire slot, by rule: the gates below (``*_available``) read
the catalog's discovery snapshot, because the store is still empty when
platforms create entities; entity properties read the LIVE store
(``NodeState.setup``), which frames keep fresh, and layer it over the catalog
through ``session.facts``/``DeviceCatalog.facts(state=...)``. A predicate both
sides need takes the data as an argument (see :func:`boost_available`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from smartbox.device import (
    BoostOptions,
    Capabilities,
    SettingsShape,
    SetupView,
    StorageShape,
    controller_for,
    facts_for,
)
from smartbox.device.capabilities import (
    NodeFacts,
    check_boost_mode,
    check_charging_schedule,
    check_control_mode,
    check_easy,
    check_max_stemp_limit,
    check_node_power_limit,
    check_prog_temps,
    check_runback,
    check_storage_lock,
)
from smartbox.device.profile import (
    is_heater_surface,
    is_htr_mod_node as is_htr_mod_code,
    is_thermostat_surface,
)
from smartbox.device.settings import (
    duty_limit_options as _duty_limit_options,
    duty_limit_value as _duty_limit_value,
    heating_indicator_available as _heating_indicator_available,
    temperature_offset_available as _temperature_offset_available,
)
from smartbox.protocol.reseller import SmartboxReseller

from .const import HEATER_NODE_TYPES, WIRE_NODE_TYPES
from .product import product_code

if TYPE_CHECKING:
    from collections.abc import Mapping

    from smartbox.session import DeviceCatalog, DeviceEntry, NodeEntry

__all__ = [
    "SmartboxDeviceInfo",
    "SmartboxIdentity",
    "SmartboxNodeInfo",
    "away_offset_available",
    "boost_available",
    "boost_mode_available",
    "charging_schedule_available",
    "control_mode_available",
    "duty_limit_available",
    "duty_limit_options",
    "duty_limit_value",
    "easy_available",
    "extra_energy_indicator_available",
    "heating_indicator_available",
    "max_temp_limit_available",
    "node_power_limit_available",
    "power_level_limit_available",
    "priority_available",
    "prog_temps_available",
    "resistor_indicator_available",
    "runback_available",
    "storage_lock_available",
    "temperature_offset_available",
    "true_radiant_available",
    "true_radiant_indicator_available",
    "ventilation_indicator_available",
    "venting_indicator_available",
    "window_mode_available",
]


def boost_available(
    setup: Mapping[str, Any],
    *,
    node_type: str | None = None,
    pid: str | None = None,
    fw_version: str | None = None,
    brand_name: str | None = None,
) -> bool:
    """Report whether this controller advertises a usable boost mode."""
    facts = facts_for(
        node_type or "htr",
        pid,
        fw_version=fw_version,
        setup=setup,
        brand_name=brand_name,
    )
    return controller_for(facts).capabilities(facts).settings.boost


def boost_params_available(node: SmartboxNodeInfo) -> bool:
    """Whether HA should expose boost temperature/duration controls.

    Legacy controllers keep the values on the device. FULL WiFi/ATC expose
    them only when the status endpoint advertises ``temp_and_time``. This one
    gate intentionally reads the discovery status: it decides whether a
    parameter exists for a mode, not whether the node itself exists.
    """
    return node.boost_options.params


def runback_params_available(node: SmartboxNodeInfo) -> bool:
    """Whether HA should expose runback temperature/duration controls.

    Only the FULL endpoint carries runback parameters; legacy runback is the
    status flag and its device-side defaults are not part of the activation.
    """
    return node.boost_options.runback_params


@dataclass(frozen=True)
class SmartboxDeviceInfo:
    """Registry view over one catalog device entry."""

    entry: DeviceEntry

    @classmethod
    def from_entry(cls, entry: DeviceEntry) -> SmartboxDeviceInfo:
        """Build the view over one catalog device entry."""
        return cls(entry)

    @property
    def dev_id(self) -> str:
        """Return the box id."""
        return self.entry.dev_id

    @property
    def name(self) -> str:
        """Return the box name."""
        return self.entry.name

    @property
    def model_id(self) -> str | None:
        """Return the box model id."""
        return self.entry.model_id

    @property
    def sw_version(self) -> str | None:
        """Return the box firmware version."""
        return self.entry.sw_version

    @property
    def serial_number(self) -> str | None:
        """Return the box serial number."""
        return self.entry.serial_number

    @property
    def home_id(self) -> str | None:
        """Return the box's home id."""
        return self.entry.home_id

    @property
    def reseller(self) -> SmartboxReseller:
        """Return the box's reseller, or the vendor defaults."""
        return self.entry.reseller or SmartboxReseller()

    @property
    def box_power_limit_available(self) -> bool:
        """Whether the box exposes a power-limit setting."""
        return self.entry.box_power_limit_available

    @property
    def configuration_url(self) -> str | None:
        """The reseller web URL deep link to this device's home.

        ``None`` when the catalog entry has no reseller row (a placeholder
        created before discovery), so HA does not render a relative link.
        """
        reseller = self.entry.reseller
        if reseller is None or not reseller.web_url:
            return None
        return f"{reseller.web_url}#{self.home_id}"


@dataclass(frozen=True)
class SmartboxNodeInfo:
    """Registry view over one catalog node entry."""

    entry: NodeEntry
    device: SmartboxDeviceInfo

    @property
    def dev_id(self) -> str:
        """Return the parent device id."""
        return self.entry.dev_id

    @property
    def reseller(self) -> SmartboxReseller:
        """Return the parent device's reseller (manufacturer/web URL)."""
        return self.device.reseller

    @property
    def home_id(self) -> str | None:
        """Return the parent device's home id."""
        return self.device.home_id

    @property
    def node_id(self) -> str:
        """Return the registry node id (``{dev_id}_{addr}``)."""
        return self.entry.node_id

    @property
    def node_key(self) -> str:
        """Return the ``type/addr`` wire key."""
        return self.entry.node_key

    @property
    def name(self) -> str:
        """Return the node name, or the device name when unset.

        The wire normally carries ``name`` but the device name is a safe
        fallback: a bare entry must not raise during platform setup, where
        the entity's device_info needs a display name.
        """
        return self.entry.name or self.device.name

    @property
    def node_type(self) -> str:
        """Return node type, e.g. 'htr' for heaters."""
        return self.entry.node_type

    @property
    def addr(self) -> int:
        """Return the canonical node address."""
        return self.entry.addr

    @property
    def setup(self) -> Mapping[str, Any]:
        """Return the discovery setup snapshot."""
        return self.entry.setup

    @property
    def status(self) -> Mapping[str, Any]:
        """Return the discovery status snapshot."""
        return self.entry.status

    @property
    def version(self) -> Mapping[str, str]:
        """Return the discovery version snapshot."""
        return self.entry.version

    @property
    def pid(self) -> str | None:
        """Product ID of the node."""
        return self.entry.pid

    @property
    def hw_version(self) -> str | None:
        """Hardware version of the node (from the node version payload)."""
        return self.entry.hw_version

    @property
    def heater_node(self) -> bool:
        """Is this node a heater."""
        return self.node_type in HEATER_NODE_TYPES

    @property
    def heater_surface(self) -> bool:
        """Does this node get the heater entity surface.

        A THM product that the factory dispatches to an htr-family controller
        (code 28) uses the heater programme and boost/EASY settings.
        """
        return is_heater_surface(self.node_type, self.pid)

    @property
    def thermostat_surface(self) -> bool:
        """Does this node get the thermostat climate and schedule surface."""
        return is_thermostat_surface(self.node_type, self.pid)

    @property
    def supported_wire_type(self) -> bool:
        """Is this node one of the API's wire node types.

        Product/UI categories from ``capabilities.json`` are not wire types;
        an unknown wire type is skipped by the platforms with one warning at
        discovery instead of creating meaningless power/energy entities.
        """
        return self.node_type in WIRE_NODE_TYPES

    @property
    def boost_available(self) -> bool:
        """Is boost available (see :func:`boost_available`)."""
        return self.settings.boost

    def facts_for(
        self,
        *,
        pid: str | None = None,
        setup: Mapping[str, Any] | None = None,
        fw_version: str | None = None,
        status: Mapping[str, Any] | None = None,
    ) -> NodeFacts:
        """Project this entry, with optional live identity overrides."""
        entry = self.entry
        return facts_for(
            entry.node_type,
            pid or entry.pid,
            fw_version=fw_version or entry.fw_version,
            setup=setup if setup is not None else entry.setup,
            status=entry.status if status is None else status,
            brand_name=self.reseller.name,
            box_power_limit_available=self.device.box_power_limit_available,
        )

    def capabilities_for(
        self,
        *,
        pid: str | None = None,
        setup: Mapping[str, Any] | None = None,
        fw_version: str | None = None,
    ) -> Capabilities:
        """Resolve the controller's capability surface for this entry."""
        facts = self.facts_for(pid=pid, setup=setup, fw_version=fw_version)
        return controller_for(facts).capabilities(facts)

    def settings_for(
        self,
        *,
        pid: str | None = None,
        setup: Mapping[str, Any] | None = None,
        fw_version: str | None = None,
    ) -> SettingsShape:
        """Resolve the entity-setting gates for this entry."""
        return self.capabilities_for(
            pid=pid, setup=setup, fw_version=fw_version
        ).settings

    def storage_for(
        self,
        *,
        pid: str | None = None,
        setup: Mapping[str, Any] | None = None,
        fw_version: str | None = None,
    ) -> StorageShape:
        """Resolve the storage identity/setup facts for this entry."""
        return self.capabilities_for(
            pid=pid, setup=setup, fw_version=fw_version
        ).storage

    @property
    def facts(self) -> NodeFacts:
        """The neutral capability input for this discovery record."""
        return self.facts_for()

    @property
    def capabilities(self) -> Capabilities:
        """The controller's identity/setup capability surface."""
        return self.capabilities_for()

    @property
    def boost_options(self) -> BoostOptions:
        """The controller's status-dependent boost surface."""
        facts = self.facts
        return controller_for(facts).boost_options(facts, self.status)

    @property
    def settings(self) -> SettingsShape:
        """The entity-setting gates for this discovery record."""
        return self.settings_for()

    @property
    def storage(self) -> StorageShape:
        """The storage identity/setup facts for this discovery record."""
        return self.storage_for()

    @property
    def pir_enabled(self) -> bool:
        """Whether the PIR presence controller is enabled in setup."""
        return SetupView(self.setup).pir_enabled

    def get_model_code(self, version: Mapping[str, Any] | None = None) -> str | None:
        """Get the model code from a node version payload.

        Characters 3-4, uppercased, matching the official app
        (``pid.toUpperCase().slice(2, 4)``; docs/api-ws-user.md §2.5):
        PID '081c' gives '1C'. ``version`` defaults to the discovery copy;
        entity properties pass the live engine slot when they have it.
        """
        payload = version or self.version
        return product_code(payload.get("pid"))


@dataclass(frozen=True)
class SmartboxIdentity:
    """One catalog snapshot as the HA-facing device/node views."""

    catalog: DeviceCatalog

    @property
    def complete(self) -> bool:
        """Whether discovery read every account entry."""
        return self.catalog.complete

    @property
    def devices(self) -> tuple[SmartboxDeviceInfo, ...]:
        """The box views for this catalog."""
        return tuple(
            SmartboxDeviceInfo.from_entry(entry) for entry in self.catalog.devices
        )

    @property
    def nodes(self) -> tuple[SmartboxNodeInfo, ...]:
        """The node views for this catalog."""
        devices = {device.dev_id: device for device in self.devices}
        return tuple(
            SmartboxNodeInfo(entry=entry, device=devices[entry.dev_id])
            for entry in self.catalog.nodes
            if entry.dev_id in devices
        )

    @classmethod
    def from_catalog(cls, catalog: DeviceCatalog) -> SmartboxIdentity:
        """Build the view over one catalog snapshot."""
        return cls(catalog)


# --- entity creation gates (setup-driven, evaluated at platform setup) ---
# They read the catalog's discovery snapshot, because the engine store may
# still be empty at platform setup.


def window_mode_available(node: SmartboxNodeInfo) -> bool:
    """Is window mode available."""
    return node.settings.window_mode


def true_radiant_available(node: SmartboxNodeInfo) -> bool:
    """Is true radiant available."""
    return node.settings.true_radiant


def away_offset_available(node: SmartboxNodeInfo) -> bool:
    """Is the away offset configurable on this node."""
    return node.settings.away_offset


def true_radiant_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the base heater ``true_radiant_active`` indicator exposed."""
    return node.settings.true_radiant_indicator


def extra_energy_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the E2 ``using_extra_nrg`` status indicator exposed."""
    return node.settings.extra_energy_indicator


def venting_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the Elnur E2 fan's ``venting`` status indicator exposed."""
    return node.settings.venting_indicator


def ventilation_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the Helki storage ``ventilation`` status indicator exposed."""
    return node.settings.ventilation_indicator


def power_level_limit_available(node: SmartboxNodeInfo) -> bool:
    """Is the E2 read-only ``setup.power_level_limit`` setting exposed."""
    return node.settings.power_level_limit


def resistor_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the Helki storage ``heating`` resistor status indicator exposed."""
    return node.settings.resistor_indicator


def heating_indicator_available(node: SmartboxNodeInfo) -> bool:
    """Is the Elnur E2 ``status.heating`` diagnostic binary exposed."""
    return _heating_indicator_available(node.node_type, node.pid)


def temperature_offset_available(node: SmartboxNodeInfo) -> bool:
    """Is the Elnur E2 ``setup.offset`` diagnostic sensor exposed."""
    return _temperature_offset_available(node.node_type, node.pid)


def is_htr_mod_node(node: SmartboxNodeInfo, model_code: str | None = None) -> bool:
    """Whether this node uses the htr_mod control surface.

    The vendor predicate keys on the product code (``0A`` on any wire, ``FF``
    only on the htr_mod wire). Before a version/PID exists, fall back to the
    wire type so the entity keeps its discovery-time surface.
    """
    code = model_code if model_code is not None else node.get_model_code()
    return is_htr_mod_code(code.upper() if code else None, node.node_type)


def easy_available(
    node: SmartboxNodeInfo,
    *,
    pid: str | None = None,
    setup: Mapping[str, Any] | None = None,
) -> bool:
    """Is the EASY flag exposed on this heater."""
    return check_easy(node.facts_for(pid=pid, setup=setup)).ok


def runback_available(
    node: SmartboxNodeInfo,
    *,
    pid: str | None = None,
    setup: Mapping[str, Any] | None = None,
) -> bool:
    """Is the RUNBACK flag exposed on this heater."""
    return check_runback(node.facts_for(pid=pid, setup=setup)).ok


def boost_mode_available(
    node: SmartboxNodeInfo,
    *,
    pid: str | None = None,
    setup: Mapping[str, Any] | None = None,
) -> bool:
    """Is the FULL /boost_mode path exposed on this heater."""
    return check_boost_mode(node.facts_for(pid=pid, setup=setup)).ok


def control_mode_available(
    node: SmartboxNodeInfo,
    *,
    pid: str | None = None,
    setup: Mapping[str, Any] | None = None,
) -> bool:
    """Is the control-mode setting exposed on this node."""
    return check_control_mode(node.facts_for(pid=pid, setup=setup)).ok


def storage_lock_available(node: SmartboxNodeInfo) -> bool:
    """Is the integer /lock endpoint exposed on this storage node."""
    return check_storage_lock(node.facts).ok


def charging_schedule_available(node: SmartboxNodeInfo) -> bool:
    """Is the charging schedule writable on this storage node."""
    return check_charging_schedule(node.facts).ok


def max_temp_limit_available(node: SmartboxNodeInfo) -> bool:
    """Is the maximum target temperature limit configurable on this node."""
    return check_max_stemp_limit(node.facts).ok


def node_power_limit_available(node: SmartboxNodeInfo) -> bool:
    """Is the node's OWN power limit configurable on this node."""
    return check_node_power_limit(node.facts).ok


def duty_limit_value(setup: Mapping[str, Any]) -> int | None:
    """Return the stored power-limit factor, or None when unreadable."""
    return _duty_limit_value(setup)


def duty_limit_options(
    setup: Mapping[str, Any], pid: str | None = None
) -> tuple[tuple[str, int], ...]:
    """Return the (label, value) power-limit-factor choices."""
    return _duty_limit_options(setup, pid)


def duty_limit_available(node: SmartboxNodeInfo) -> bool:
    """Is the power-limit factor select worth exposing on this node."""
    return node.settings.duty_limit


def priority_available(node: SmartboxNodeInfo) -> bool:
    """Is the radiator priority configurable on this node."""
    return node.settings.priority


def prog_temps_available(node: SmartboxNodeInfo) -> bool:
    """Are the programme profile temps (Frost/Eco/Comfort) settable."""
    return check_prog_temps(node.facts).ok
