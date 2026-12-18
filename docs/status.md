# Project status

> **Role.** The short, curated record of what is in flight: current work, post-release watch, and the open items that wait on hardware or on a decision. Long-lived facts live in the code and the other `docs/` files; completed work lives in git. Release history and CI status live in `CHANGELOG.md`, tags/releases and GitHub Actions; they do not belong here.

*Updated 2026-12-18. Keep this a 90-second read and prune entries as they close.*

## Post-release watch

- Watch issue reports from fork users and the upstream thread.
- Confirm the integer-lock select replaces the old switch without an orphan, the programme-temperature numbers survive a lost-at-discovery reload, the controller ranges match the app on one unit per family, and the storage status indicators/activity match on one Elnur unit per family; the controller facts live in `smartbox.device`.
- Storage indicators are app-decoded: `using_extra_nrg` (Extra Energy Active on `20`/`25`/`2A`), `venting` (raw Fan flag on Elnur `25`), `ventilation` (Ventilation on Helki `1C`/`2E` with the capability), `heating` (Heating resistor on Helki `1C`/`2E` with `resistor_available`), `setup.power_level_limit` (Power Level Limit on `20`/`25`) and `true_radiant_active` where the capability is advertised. All are diagnostic and disabled by default. Confirm the values on one unit per family, including the Helki resistor flag. Codes `14`/`2A` still need a live sample. Check whether a unit reports `true_radiant_active` without `factory_options.true_radiant_available` (the app gates on the field, the integration uses the capability as a static proxy).
- htr_mod reporters (#66) and the accumulator reporter (#54) to confirm what the maintainer's units cannot, including whether the htr_mod AUTO target and schedule state track the heater's phase; acm users to confirm the integer `locked` surface. The Elnur idle screenshot shows `Power: 0 W` with `Charging: Not charging` (expected); #54 still needs a charging-state capture or a `node-power --probe` read on `acm`.
- Boxless reporter to confirm the power-limit entities and priority select stay gone, and watch reports on the Power Limit Factor select. A stored value outside its presets reads as unknown in HA; the app's heater card shows `"<value> %"`, while its settings select is blank.
- Confirm HA restarts stop adding `/client/sessions` rows (same `sid` across a restart), and that reauth, reconfigure and entry removal clear the stored token bundle.
- A Ducasa/Ducaheat user to confirm the provider row completes setup (static-bundle evidence only today; the portal decode is in `docs/api-contract.md` §1.1).
- Stale-device cleanup: the unpair, power-cut and re-pair checks are the only release-adjacent live checks not recorded here. Record the results when they are exercised.
- Token reconnect: expect a quiet cut every 4 hours. Revisit only if a cut lasts far longer than ~4 s or happens more often than every 4 h.
- Write confirmation: a timed-out write now ends in one verification GET after the 6 s window plus a 1 s settle; a frame that overtakes the read wins. Revisit if ignored writes appear as `accepted but not applied` without a corresponding device change.
- Public forum announcement remains on hold.

## Open items (hardware-gated)

`docs/api-contract.md` §7 is canonical for the wire questions and their statuses. The items that need matching hardware:

- Storage: E2/extra-energy and water-storage settings; live confirmation of the classic-accumulator/boost/charging paths on real storage hardware. The app's MANUAL setpoint and mode writes use `/mode`, while the integration keeps `/status`; compare both on one unit before changing the path.
- Full-boost WiFi/ATC: BOOST availability at config 3 depends on the live `status.boost_modes_available` list in the app, while the integration's setup gate still shows BOOST whenever config is not unsupported. The parameter surfaces now follow the advertised modes (temp-and-time only), and runback carries its own temperature/duration; confirm the list's stability and the `/boost_mode` acceptance on a full-boost unit before deciding whether BOOST presence should follow it too.
- Tevolve thermostat 28 NO_PROBES: the app's ON/OFF timer programme is withheld from HA because the heater profile catalogue cannot represent it. Model it only if a user needs the timer from HA.
- Haverland WiFi `1D/47`: the corrected BOOST gate (absent only at config 1) and the `/boost_mode` fixed-time activation at config 3 are static-decoded; confirm on one unit.
- PMO: `pmo_system` configuration, plus a live reversed or generation meter to confirm the raw-counter behaviour (the app's `circuit_type`/`reverse` semantics are decoded in `docs/api-contract.md` §5.8 and deliberately not applied).
- SETBACK activation path; EASY/RUNBACK live confirmation on a Tevolve unit.
- Full-boost live acceptance of `/boost_mode` (2.54.2 decode and config-2 live path are recorded).
- Quality-scale brands submission (logo assets and the `home-assistant/brands` entry) is postponed; the manifest keeps `"quality_scale": "custom"` until it lands.

Record results in `docs/api-contract.md` §7 as they are worked.

## Pending decisions

- Minimum Home Assistant: 2026.5.0 is the supported floor; `tox -e min` (CI job `minimum-home-assistant`) pins the harness that exercises it.
- Marketplace/HACS metadata: the 2026.11 release replaces HACS with Marketplace. The repository metadata and HACS Action are unchanged at the 2026.5 baseline; revisit when 2026.11 becomes the minimum.
- Discoverability: the integration title stays "Smartbox", so Home Assistant's add-integration search does not match brand names. Ducasa/Ducaheat/Tevolve/Haverland discovery relies on the README and the GitHub description/topics; revisit if Marketplace search indexes more.
