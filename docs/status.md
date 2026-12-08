# Project status

> **Role.** The short, curated record of what is in flight: current work, post-release watch, and the open items that wait on hardware or on a decision. Long-lived facts live in the code and the other `docs/` files; completed work lives in git. Release history and CI status live in `CHANGELOG.md`, tags/releases and GitHub Actions; they do not belong here.

*Updated 2026-12-07. Keep this a 90-second read and prune entries as they close.*

## Device-semantics migration (landed on branch)

- Preservation branches: `preserve/pre-migration-2026-11-23` in both repos
  (commit `e3b927d` integration, `cfc6491` library). The migration branch is
  `migration/device-semantics`.
- The extraction is committed there: `smartbox.device` owns the reviewed
  product-code table, profiles, control modes, lock/boost policy, storage
  intents and setting gates; the adapter consumes it. `docs/vendor-deviations.md`
  lists the behaviour the extraction must keep.
- Validation baseline: reviewed product-code fixture (51 codes), per-unit
  entity-registry/diagnostics goldens, service snapshot, activation
  request-shape matrix, and per-surface attribute/state snapshots.
  Integration suite: 1728 passed, 6 skipped; library: 1536 passed. The
  published `3.3.0rc4` library keeps the reviewed matrices; the
  pre-migration differential oracle is retired.
- Library RC `3.3.0rc4` is published on PyPI and as the `v3.3.0rc4` GitHub
  pre-release, with the session/device composition API, the Elnur E2
  (20/25) health gates and the Helki fw-1.7 lock payload. The integration
  pins `smartbox==3.3.0rc4`, its `uv.lock` resolves that release, and the
  branch is the `3.3.0-rc.4` RC; the integration tag and HACS
  pre-release are the remaining step.
- Session/catalog ownership model: the library `smartbox.session` now owns
  discovery, the catalog, the client/transport lifecycle and the write facade.
  The integration and app read the catalog projections and write through
  `session.writes`; import guards pin the boundary, and replay layers its
  recorded `NodeState` over the catalog. The design/implementation trackers
  have been retired now that the work lives in the tree.

## Release state

- Library `3.2.1` and integration `3.2.1` remain the current stable releases; `3.3.0rc4` (library) and `3.3.0-rc.4` (integration) are the in-flight release candidates.
- On the 3.3.0-rc.4 branch:
  - Per-controller setpoint and programme ranges from the decoded 2.54.2 table (`smartbox.device.profile`), applied to climate, programme numbers, max-limit and boost numbers, and the programme sanitizer. The Tevolve WiFi/towel-rail rows, Ferroli 4D, factory-default 0D/18/24/43 and the unknown-acm HelkiStorage fallback now match the factory.
  - Controller-specific schedule catalogues: base three-profile, Helki/Haverland four-profile with OFF, and htr_mod off-first. The schedule sensor and program card accept a 24- or 48-slot day and render/edit the OFF slot; 48-slot storage is live-confirmed. THM code 28 gets the heater catalogue and surface; 04/09/0F keep the thermostat `{m,t}` shape.
  - Integer child-lock families expose an Off / Local lock / Remote lock select; boolean families keep the switch. Helki/Lhz heater nodes take the integer select from fw 1.7 (the app's quick-lock `setLock`) or with `factory_options.super_lock_available` (the settings keyboard row); Haverland 1D joins at fw 1.7, 47 stays integer, and 43/0D/18 stay boolean.
  - Boost availability follows each controller's app mode list; activation is family-aware (storage `/boost`, triac legacy setup+status even at FULL, other full-boost controllers `/boost_mode`); the full-boost presets and temperature editor follow the same endpoint decision; EASY and RUNBACK are separate gates; boost end time uses home-local `boost_end_min` and ignores `boost_end_day` (the end weekday; the vendor apps ignore it too); duration is capped per controller (1440 base, 120 ATC, 300 Climastar); legacy boost temperatures are written back as Celsius for `extra_options.version >= 2` and formatted to one decimal.
  - Lhz duty presets `0/80/90` plus 70/Baby Care/LST on the LhzHeater chain; Helki duty and max-limit gates follow the app. Storage 2A filters AUTO/MANUAL through `extra_nrg_conf`, withholds the generic schedule/programme numbers, away/window/true-radiant settings and the charging-schedule service target, and keeps only the read-only target-charge sensor.
  - Tevolve EASY/RUNBACK switches (blind implementation from the decoded app; live hardware still needed). RUNBACK is withheld on full-boost WiFi/ATC until its `/boost_mode` parameters are modelled; SETBACK remains open.
  - Lost-at-discovery nodes keep their programme-temperature numbers; the gate uses the controller catalogue instead of transient status keys. Schedule options and runtime storage/boost/lock/limit decisions use a late version PID. Entity creation still uses discovery; a PID first seen later schedules one automatic entry reload to add/remove entities.
  - Water storage in the combined extra-energy modes resolves ON to AUTO (AUTO/OFF); EXTRA_ENERGY_USAGE keeps HEAT/OFF. ATC 4C/4D use the WiFi integer lock. THM 28 with NO_PROBES hides temperature control, profile numbers, boost/EASY/RUNBACK, away/control-mode/window/true-radiant settings and the generic heater schedule, and rejects direct temperature writes. Fixed-time boost has no parameter numbers on Haverland 17/1D/47; config-less storage/LhzRelay/Tevolve triac keep them.
  - The integration targets library `3.3.0rc4` (`uv.lock` resolves the
    published wheel), which adds the capability aggregate, `NodeView`, boost
    planning, the schedule/setpoint rules, domain `SessionWrites`, the Helki
    fw-1.7 lock payload, and checks carried inside `Capabilities`. The pin is
    `3.3.0-rc.4` / `smartbox==3.3.0rc4`; the tag and HACS pre-release follow.
    The adapter's translation layer is in place.
  - Wire facts now come from `smartbox.device`: `NodeView` for the state
    accessors, the HA-facing `mapping.py` wrappers over the library rules (target temperature, htr_mod
    setpoint limits/grid/eco split, programme/RTC/boost-end) and
    `plan_boost`/`plan_runback` for activation, with refusals mapped to the
    existing `boost_*`/`runback_*` translation keys. The adapter keeps the HA
    enums and the write-intent composition; the pin moves after the library
    release.
  - htr_mod AUTO follows the device: the climate target and the schedule-sensor state report `selected_temp` when the status carries it, and fall back to the programme slot at the local time otherwise (the vendor app inherits the programme lookup). An AUTO OFF slot reports `OFF` as the action with the mode still `AUTO`. The #66 reporter confirmed the 3.3.0-rc1 setpoints; the rc.2 ask is to confirm the AUTO target and schedule state track the heater's phase.
  - Elnur storage UI-mode choices follow the product (`14`: classic combined/accumulator; `20/25`: Ecombi/classic combined; water `2A`: no setting), and the setting is hidden while the unit is in ECOMBI. Haverland WiFi `1D/47` BOOST is present whenever `boost_config` is not the fixed-time value 1, and at config 3 its activation uses `/boost_mode` with the fixed-time mode.
  - Live Elnur confirmation (2026-12-07, Vasily/elnur_gabarron): `api-elnur` login and `ws_user` connect; two `0b20` storage nodes; state, charge and setpoints match the app; a comfort setpoint reached the heater in ~1 s and both integrations coexisted. His REST status/setup carries `pcb_temp`, `error_code`, `heating`, `offset` and `power_level_limit` 3/1; rc3 exposes the E2 (20/25) diagnostics as disabled-by-default entities. His screenshots confirm the entry layout: one 5-entity box plus two 17-entity `0b20` storage nodes (fw 1.4), with charge/target/schedule/climate state matching the app. The rc2 `DeviceInfo.update()` warning is fixed by the rc3 dataclass path.
  - Schedule writes reject profile indexes outside the controller catalogue; malformed temperature/duty/power/charge values read as unknown; legacy PIDs omit `extra_options` from setup POSTs; invited accounts work in the CLI.
  - Coverage: `test_product_code_parity.py` pins all 51 decoded product codes and their family/bounds (climate, programme, max-limit, boost)/profiles/boost-mode policy/duty presets/EASY/RUNBACK/lock/firmware gates; `test_entity_surface_matrix.py` pins the domains and unique keys per representative family and variant (capability flags, boost config 0, NO_PROBES, fw-1.6 lock, PIR, FULL temp/fixed/empty mode lists), snapshots options, bounds and current states for 15 representative families, and covers the box-level entities. `test_services_snapshot.py` now also checks every `services.yaml` field and selector against the registered `vol` schema.
- Live-confirmed in this cycle: HJM `0132` schedule OFF index and 48-slot day, 0402/HJM controller ranges, child-lock `1`/`2`/`0` and the ignored boolean, setpoint while OFF, boost config 2 app path, the lost-at-discovery/reload symptom on `Spálňa`, the inferred `window_open` cold-night retry (flag flipped true, heating paused, recovered on close), and the RTC month indexing on 2026-11-24 (`n=10` rendered November). The corrected fw-1.7 Helki lock rule was re-checked on 2026-12-08 through the CLI: `--locked 1` echoed `1` and `--locked 0` cleared it on the HJM `0132` fw 1.8 guest unit, whose `status.locked` is integer `0`.

## Post-release watch

- Watch issue reports from fork users and the upstream thread.
- After 3.3.0-rc.4: confirm the integer-lock select replaces the old switch without an orphan, the programme-temperature numbers survive a lost-at-discovery reload, and the new controller ranges match the app on one unit per family. Confirm the new storage status indicators/activity on one Elnur unit per family; the controller facts now live in `smartbox.device`.
- Storage indicators are app-decoded: `using_extra_nrg` (Extra Energy Active on `20`/`25`/`2A`), `venting` (raw Fan flag on Elnur `25`), `ventilation` (Ventilation on Helki `1C`/`2E` with the capability), `heating` (Heating resistor on Helki `1C`/`2E` with `resistor_available`), `setup.power_level_limit` (Power Level Limit on `20`/`25`) and `true_radiant_active` where the capability is advertised. All are diagnostic and disabled by default. Confirm the values on one unit per family, including the Helki resistor flag. The Elnur `20` live report supplied the `pcb_temp`/`error_code`/`offset` evidence the decoded apps do not carry; codes `14`/`2A` still need a sample. Check whether a unit reports `true_radiant_active` without `factory_options.true_radiant_available` (the app gates on the field, the integration uses the capability as a static proxy).
- After 3.2.1: the boxless reporter to confirm the power-limit entities and priority select stay gone, and watch reports on the Power Limit Factor select. A stored value outside its presets reads as unknown in HA; the app's heater card shows `"<value> %"`, while its settings select is blank.
- After 3.2.0: htr_mod reporters (#66) and the accumulator reporter (#54) to confirm what the maintainer's units cannot; acm users to confirm the integer `locked` surface. The Elnur idle screenshot shows `Power: 0 W` with `Charging: Not charging` (expected); #54 still needs a charging-state capture or a `node-power --probe` read on `acm`.
- After 3.2.0: confirm HA restarts stop adding `/client/sessions` rows (same `sid` across a restart), and that reauth, reconfigure and entry removal clear the stored token bundle.
- After the next release: a Ducasa/Ducaheat user to confirm the provider row completes setup (static-bundle evidence only today; the portal decode is in `docs/api-contract.md` §1.1).
- Stale-device cleanup (unchanged since 3.1.0-rc.3): the unpair, power-cut and re-pair checks are the only release-adjacent live checks not recorded here. Record the results when they are exercised.
- Token reconnect: the rc series showed the expected quiet cut every 4 hours. Revisit only if a cut lasts far longer than ~4 s or happens more often than every 4 h.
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

- Device-semantics extraction: the design is in `docs/ARCHITECTURE.md` and the
  change recipe is in `CONTRIBUTING.md`; the branch is ready except for the
  3.3.0 delivery method and the integration pin.

- Minimum Home Assistant: 2026.5.0 is the supported floor; `tox -e min` (CI job `minimum-home-assistant`) pins the harness that exercises it.
- Marketplace/HACS metadata: the 2026.11 release replaces HACS with Marketplace. The repository metadata and HACS Action are unchanged at the 2026.5 baseline; revisit when 2026.11 becomes the minimum.
- Discoverability: the integration title stays "Smartbox", so Home Assistant's add-integration search does not match brand names. Ducasa/Ducaheat/Tevolve/Haverland discovery relies on the README and the GitHub description/topics; revisit if Marketplace search indexes more.
