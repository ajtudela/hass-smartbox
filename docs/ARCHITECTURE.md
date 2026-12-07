# Architecture

How the integration is put together, and why it is shaped this way. It is written for a reader who knows Home Assistant but not Smartbox, and for one who knows the vendor's cloud but not this codebase. Companion documents: [README.md](../README.md) for user-facing behavior, [CONTRIBUTING.md](../CONTRIBUTING.md) for the workflow and the wire-fact discipline, and [api-contract.md](api-contract.md) for the wire record itself.

## What it is

A Home Assistant custom integration (domain `smartbox`) for Smartbox electric heaters. It talks to the vendor's cloud directly: REST calls for reads and writes, plus one `ws_user` websocket per account for pushed updates. A "box" (the site gateway) carries several heater nodes; both become Home Assistant devices.

Since `3.1.0-rc.1` the wire and domain layers are the separate `smartbox` library (`smartbox.protocol` and `smartbox.core`); the current line adds the neutral controller facts as `smartbox.device` and the composition root as `smartbox.session` (see “Device semantics” below). `manifest.json` requires the published `smartbox` release, so Home Assistant installs it with the integration. The 3.0.0 release vendored the same layers; the split is the 3.1 line.

## The layers

The split keeps two kinds of churn apart: the vendor's cloud (endpoints, frame shapes, timing quirks) and Home Assistant (entity model, lifecycle, APIs). Wire knowledge lives in one package, Home Assistant knowledge lives in one package, and the state between them is plain Python, testable without either. The import directions are enforced by the library's layering test (an import scan over `smartbox.protocol`, `smartbox.core`, `smartbox.device` and `smartbox.session`), so the rule is checked, not aspirational.

The shape, in one picture (imports point downward; pushed frames and store changes travel upward):

```mermaid
flowchart TB
    subgraph HA["Home Assistant"]
        UI["Frontend · services · automations"]
        REGISTRY["Entity and device registry<br/>energy statistics"]
    end

    subgraph ADAPTER["HA adapter — custom_components/smartbox"]
        ENTRY["__init__.py<br/>entry lifecycle · runtime assembly"]
        PLATFORMS["climate · sensor · number · switch<br/>select · binary_sensor"]
        BASES["adapter.py<br/>entity bases · shared change fan-out"]
        SUPPORT["identity · mapping · config_flow<br/>history · diagnostics · system health"]
    end

    subgraph SESSIONP["smartbox.session — composition root (library)"]
        SESSION["catalog.py · session.py<br/>device catalog · discovery/live precedence · writes"]
    end

    subgraph CORE["smartbox.core — domain state (library)"]
        ENGINE["engine.py<br/>ingestion · write path · supervision"]
        STORE["state.py<br/>versioned copy-on-write store"]
        MERGING["merging.py<br/>pure value rules"]
        DEADLINES["deadlines.py<br/>write confirmation · lost windows"]
        FEED["feed.py<br/>close grace · outage episodes"]
    end

    subgraph PROTOCOL["smartbox.protocol — wire (library)"]
        CLIENT["client.py<br/>REST reads + named writes"]
        AUTH["auth.py · jwt.py<br/>token lifecycle"]
        WS["ws_user.py · transport.py<br/>push socket · backoff"]
        WIRE["values.py · writes.py · paths.py<br/>normalization · wire shapes"]
    end

    CLOUD[("Smartbox cloud<br/>REST API + ws_user socket")]

    UI --> PLATFORMS
    PLATFORMS -. entity state .-> UI
    PLATFORMS --> BASES
    ENTRY --> BASES
    BASES -->|"reads facts · calls session writes"| SESSION
    BASES -. store changes .-> PLATFORMS
    SUPPORT -. unique_id and statistics .-> REGISTRY
    ENTRY --> SESSION
    SUPPORT --> SESSION
    SESSION -->|"engine · catalog"| ENGINE
    SESSION -->|"discovery reads"| CLIENT

    ENGINE <--> STORE
    ENGINE --> MERGING
    ENGINE --> DEADLINES
    ENGINE --> FEED

    ENGINE -->|"REST polls + writes"| CLIENT
    CLIENT --> AUTH
    CLIENT --> WIRE
    WS -->|"snapshot · update · closed events"| ENGINE
    CLIENT <--> CLOUD
    WS <--> CLOUD
```

### `smartbox.protocol` — everything that knows the wire

The only layer that touches the network:

- `auth.py`, `jwt.py` — the token lifecycle: one grant per password, refresh rotation, serialized token calls. The integration persists the granted bundle in `.storage` and restores it at setup; the library's `on_grant` seam rewrites it after every grant.
- `client.py` — the REST client: reads, plus the named write operations from `writes.py`, addressed via `paths.py`.
- `transport.py`, `ws_user.py` — the transport seam and the `ws_user` socket: a fresh token per connect, escalating backoff, a connect watchdog, bounded teardown.
- `values.py` — wire normalization: units, quantization, the schedule shape; one owner per rule.
- `reseller.py`, `retry.py`, `timing.py`, `errors.py`, `events.py` — the brand table, the backoff helper, the timing seam every wait and clock read goes through, the error hierarchy, and the typed events the transport emits.

Wire rules are recorded with provenance in `docs/api-contract.md`. Code comments cite the record instead of restating a rule as folklore, and new findings are verified with `tools/live_probe.py` before they are believed.

### `smartbox.core` — the domain, without Home Assistant

The state of the home, independent of the HA entity model:

- `state.py` — the versioned, copy-on-write store: the single source of truth.
- `merging.py` — the pure value/extraction rules the merges apply.
- `engine.py` — ingestion (with exact-equality dedup), the write path (optimistic merge, per-node serialization, per-slot confirmation), and supervision.
- `deadlines.py` — write-confirmation and lost-window bookkeeping, served by one timer.
- `feed.py` — the feed monitor: close grace and outage episodes.

It imports the protocol for event types, errors, value comparison and the timing seam — nothing else from the integration — and never imports Home Assistant.

### `smartbox.session` — the composition root

`SmartboxSession` owns the lifecycle and the discovery/live precedence:

- `catalog.py` — the neutral `DeviceCatalog`: boxes and nodes with their discovery names, PIDs, setup and status snapshots. It owns topology and discovery facts, and `catalog.facts(dev_id, node_key, state)` is the single projection that layers live slots over that snapshot.
- `discovery.py` — the REST discovery reads (`discover_catalog`, `discover_membership`). No Home Assistant types.
- `session.py` — composes the catalog with the engine, owns the client and transport, exposes live-precedence `facts` (discovery-only consumers use `catalog.facts`), the named `session.writes` facade, `refresh_catalog`, `read_membership`, `connect`/`resume`, one subscription stream carrying engine changes and catalog diffs, and `close`.

Consumers import `smartbox.session`; the engine, client and transport stay implementation details. The catalog is the only discovery/topology owner; the engine is the only live-slot owner. The per-slot precedence lives on `NodeFacts.with_state`, and both `DeviceCatalog.facts` and the adapter's runtime facts call it, so the merge rule has one implementation.

### the HA adapter — the only layer that imports Home Assistant

`custom_components/smartbox/*.py`: runtime assembly and the entry lifecycle (`__init__.py`), the shared entity bases and accessors over session state (`adapter.py`), the six entity platforms, the domain services (`services.py`), setup, reauth and reconfigure (`config_flow.py`), unit adaptation for the entities, the energy statistics import on first setup (`history.py`), diagnostics and system health.

It renders store state into entities and translates entity and service actions into session operations. It holds no wire knowledge of its own: the session performs discovery, the entity views read the catalog, and every write goes through `session.writes`.

Component-level setup (`async_setup`) also serves the optional bundled programme card: it registers `frontend/` as a static path and loads `smartbox-program-card.js` as an extra frontend module when the asset is present. The card reads the schedule sensor's attributes and calls `smartbox.set_schedule`; that entity/service contract is its only coupling to the Python side.

Entity creation uses the catalog's discovery projection: `identity.py` is a view over `DeviceCatalog` entries, and the platform builders decide which entities exist from that snapshot. Each view holds its `DeviceEntry`/`NodeEntry` directly, so setup, status and version have no second copy. Discovery facts and gates resolve through `SmartboxNodeInfo.facts_for`/`settings_for`/`storage_for`; runtime properties use `session.facts`, which layers the live version and setup slots over the catalog, so a late version frame updates bounds, storage modes and the schedule catalogue. A PID first seen in such a frame schedules one automatic entry reload so the entity surface can materialize; catalog diffs from `NodeAdded`/`NodeRemoved`/`DeviceRemoved` drive membership reconciliation. The gate helpers require that view; `facts_for` remains the setup-only factory.

## Repository map

```
custom_components/smartbox/   the integration
# smartbox.protocol/core/device/session live in the separate smartbox library.
├── __init__.py               entry lifecycle, runtime assembly
├── adapter.py                entity bases and accessors over session state
├── devices.py                box device registry entries and node links
├── services.py               domain service registration, schemas and handlers
├── entity_builder.py         per-platform builders for new membership
├── membership.py             catalog-diff membership reconcile and late-PID reload watcher
├── exceptions.py             translated user-facing error constructors
├── compat.py                 probatio/voluptuous selection for the HA range
├── identity.py               catalog view; capability gates
├── product.py                product labels from the version PID (table in the library)
├── mapping.py                HA wrappers over smartbox.device setpoint/schedule planners
├── storage.py                storage intent → HVACMode mapping
├── boost_activation.py       HA preferences → library plan, then the named write
├── boost_prefs.py            per-node boost/runback preferences
├── config_flow.py            setup, reauth and reconfigure
├── climate.py, sensor.py, number.py, switch.py,
│   select.py, binary_sensor.py   the six entity platforms
├── frontend/                 the bundled programme card (no build step)
├── history.py                the energy statistics import
├── diagnostics.py, system_health.py
├── const.py                  domain constants, node types, defaults
├── reseller.py               entry data → reseller identity
├── token_store.py            per-entry token bundle in .storage
├── manifest.json, icons.json, brand/, services.yaml,
│   strings.json, translations/

tests/                        the flat suite; its scaffolding lives beside it
├── conftest.py               fixtures: the mock world via the client seams,
│                             C/F runs where the node scale matters
├── const.py, mocks.py        the mock world's data; entity-id formulas
├── test_utils.py             expected-value helpers (rounding, conversion)
├── stack.py                  seed_stack plus frame/push/confirm helpers
├── fakes.py, fake_api.py, fake_transport.py
│                             the fake server and transport
├── fixtures/live/            captures from the real cloud
└── test_*.py                 the tiers tabled below

tools/live_probe.py           CLI for probing the real cloud
docs/                         the wire records (see "Keeping the record honest");
                              status.md is the curated live state
.github/workflows/            CI: tests, lint, type checks, HACS, hassfest
pyproject.toml, uv.lock       metadata and the locked development environment
hacs.json, codecov.yml        packaging and coverage configuration
```

## How it works

### The read path

1. Entry setup hands the config entry to `SmartboxSession.connect`: the session resumes or grants authentication, reads device and node identity over REST into the catalog, and composes the engine and transport. `connect` returns an unsupervised session; setup calls `session.resume()` to start the socket. It opens no separate websocket probe; the supervised transport's first handshake is the capability check, so the backend sees the vendor app's single connection. The adapter maps protocol errors to HA setup outcomes.
2. The socket delivers an initial snapshot and, after that, update frames; REST reads serve what the snapshot does not carry, and three timers poll what the wire never pushes: total consumption, PMO power and the RTC clock drift.
3. Every frame is merged into the store by the pure merge rules. A frame for a device or node the snapshot does not hold is dropped: nothing about the account is invented from a frame.
4. A snapshot or `/mgr/nodes` update that adds a node updates the catalog and emits a catalog diff. The membership watcher calls `session.refresh_catalog()` and the platform builders add the new device and node entities in place. If the refresh still fails after a short retry window, one repair issue per entry names the pending nodes and asks for a reload. A node that disappears leaves its entities in place and unavailable, so a backend glitch cannot remove history or unique ids.
5. A fully parsed list that no longer holds a node removes it from the catalog; a box missing from a non-empty snapshot removes its device and nodes. The membership watcher records a candidate, waits out a grace window, and re-reads the full account membership. Only a second confirmed absence removes the device through the device registry; a failed or malformed read keeps the candidate, and the member reappearing cancels it. When REST contradicts the shrink, the node list is replayed into the engine so the node's shell and frames recover. The device registry keeps deleted entries, so a re-paired heater restores the same device and entity ids, area and history. A device the integration cannot confirm stays user-removable through `async_remove_config_entry_device`.
6. Store changes fan out to the entities, which render straight from the store. The three REST-polled sensors (PMO power, total consumption and the box RTC drift) keep their last read locally because the wire never pushes those values; every pushed value renders from the store.

Catalog diffs describe membership only: a rename, model or firmware change seen by a later discovery waits for the next config-entry reload before it updates the device registry. `runtime.identity` is the setup-time view used by entity creation, diagnostics and the prune passes; `MembershipWatcher` and the session catalog are the live membership authority after a refresh. A removal that lands during an in-flight refresh is caught by the post-refresh stale-identifier sweep.

Availability moves on evidence: a lost marker opens an unavailable window, an ok frame clears it, and a socket close opens a grace window that a fresh frame clears silently — only an expiring one becomes a reported outage.

### The write path

1. Entities and services call named operations on `session.writes`; these are the only write entry points.
2. An operation posts over REST. The engine merges the posted body over the store optimistically and serializes writes per node, because a setup or programme POST carries the whole object and two in flight would overwrite each other's keys.
3. Confirmation is armed just before the POST so a frame already in flight is caught; the 6 s countdown starts when the POST returns (a token refresh or slow request cannot expire it mid-flight). The confirming frame retires the window. A window that expires runs one GET of the written slot after a short settle: lost-marked data flips the node unavailable, data reconciles the store, and an API failure is no evidence. A write that changes nothing arms nothing, because the wire pushes no frame for a value-equal write.

## Invariants worth knowing before touching anything

- The wire record is `docs/api-contract.md`. New wire facts are probed, recorded, and only then encoded; comments cite the section. "It works" is not the acceptance bar — the record is.
- The store is the single source of truth for pushed state; entities hold no cache of it. The three REST-polled sensors hold only their own last read.
- Frames never create state, and an empty body is not evidence: a slot frame for an unknown device or node is dropped. Membership is the exception: the node list (`/mgr/nodes` and the snapshot) is authoritative for installed nodes; an entry with `installed: false` is an empty slot and adds no node shell. The adapter materializes an addition through a REST refresh and the platform builders, and confirms a removal against a fresh full account read before it cleans the device registry; a failed read removes nothing. A failed refresh falls back to a repair issue.
- Availability only moves on evidence — lost markers, ok frames, the close grace — so a stale value cannot keep rendering as available.
- Writes are serialized per node, applied optimistically, and confirmed per slot; each confirmation is generation-owned, so overlapping writes do not disarm each other.
- Time is a seam: every sleep and monotonic clock read goes through `smartbox.protocol.timing`, which is how tests exercise timeout logic without waiting. `asyncio` deadlines stay on `loop.time()` (asyncio compares against its own clock), and wall-clock reads that must match the wire (JWT `exp`, sample epochs) use `time.time()` deliberately.
- Teardown is total: unloading an entry clears its deadlines, timers and listeners; only the per-entry token record in `.storage` deliberately survives a reload (it is removed on entry removal or a credential change).
- Layers import downward only — adapter → session → device/core → protocol — and the protocol layer stays free of Home Assistant and of the other layers.
- Module docstrings are the contract for their module — the engine's ordering rules, the named writes' wire rules, the feed's liveness rules; read them before changing behaviour there.
- Entity identities are stable: `translation_key` mirrors the per-entity key and `unique_id` is `<node_id>_<key>` (or `<dev_id>_<key>` for box entities); changing a formula costs users their history.
- Device hierarchy mirrors the account: every node device carries the registry link to its box (`devices.node_link`, using `via_device_id` on HA 2026.8+ and the identifier-based `via_device` on the 2026.5 floor), so the box page lists its heaters under "Connected devices" and each heater page shows "Connected via". Setup registers the box entry before the platforms, and the membership refresh does the same for a box discovered later, so the link resolves when the node entity is added.
- Numbers carry the device's own C/F scale bounds (`_DeviceScaleBounds`); the away offset is a delta and deliberately has no temperature device class (HA would convert a classed number as an absolute temperature).
- Shipped text may reference the repo's own history (versions, earlier commits) where that helps the reader; it cites the durable docs and never points at agent instructions or files that do not ship in the repo.
- User-facing strings are ICU messages in the Home Assistant frontend: braces are placeholders there, so a stray brace renders as a translation error. A gate keeps the translation files and `services.yaml` free of stray braces.

## Tests, and what each tier is for

| Tier | Files | What it holds |
| --- | --- | --- |
| Wire units | `test_client`, `test_auth`, `test_writes`, `test_values`, `test_mapping`, `test_ws_user_transport` | The wire rules: request shapes, body forms, normalization, the token lifecycle. Expected values trace to the contract record. |
| Domain units | `test_core_engine`, `test_core_availability`, `test_core_writes`, `test_core_state` | Store merging and engine behavior, exercised with no Home Assistant involved. |
| Platform behavior | `test_climate`, `test_sensor`, `test_number`, `test_switch`, `test_select`, `test_binary_sensor`, `test_init`, `test_availability`, `test_config_flow`, `test_diagnostics`, `test_system_health`, `test_identity`, `test_adapter`, `test_ws_user_wiring` | Real service calls and entity states. Only the wire endpoints are fakes; the engine, store and adapter under them are the real code. |
| Device matrix | `test_product_code_parity`, `test_entity_surface_matrix`, `test_device_profile_parity`, `test_storage`, `test_boost_activation_matrix`, `test_entity_registry_snapshot`, `test_diagnostics_snapshot`, `test_diagnostics_profile`, `test_services_snapshot` | Every decoded product code's facts, the exact entity domains/keys/options/bounds/states for every surface case, the box-level entities, activation request shapes, and the registry/diagnostics/service goldens. |
| Wire reality | `test_loopback` | The real client against a real local aiohttp server: pins what the transport fakes assume about handshakes, closes and timeout shapes. |
| Chaos | `test_soak` | The whole stack against a hostile local server — kills, stalls, 5xx, lost frames — asserting structural invariants: no stuck deadline, no leaked timer, silent teardown. |
| Gates and tooling | `test_architecture_guards`, `test_docs_references`, `test_translations`, `test_version`, `test_utils`, `test_lib_contract`, `test_payload_bounding`, `test_live_probe`, `test_fake_api`, `test_fake_transport` | Architecture, documentation and tooling rules, and the fakes' own behavior. |

One caveat matters more than the rest: the mock world is a regression baseline, not a wire oracle. It encodes the account as the contract records it, and it cannot tell us that the record is wrong. When behavior and the record disagree, the record wins until a probe says otherwise — that is what `tools/live_probe.py` and the captures under `tests/fixtures/live/` are for.

## Working in the repo

Setup and the three gates — [CONTRIBUTING.md](../CONTRIBUTING.md) has the rest:

```
uv sync --all-extras --dev
.venv/bin/python -m pytest -q      # all cores; -n0 for a single test
.venv/bin/ruff check custom_components tests tools
.venv/bin/mypy custom_components tools
```

**Probing the real cloud.** `tools/live_probe.py` drives the real hosts for wire investigation (`auth`, `probe`, `reads`, `ws`, `write`, `all`). It reads the user's own gitignored `.env` at the repo root — nothing here prints or commits that file — and the write commands refuse to run without an explicit acknowledgement flag, because they move real heaters.

**Where a change goes.**

- New entity or attribute: put the state in the core (merge rules), expose it through an adapter accessor, render it in the platform entity, and test it in the matching tier.
- New write: a named operation in `smartbox.protocol.writes`, its slot and path in the engine, the entity or service surface, and a test pinning the POST body.
- New wire field: probe it, record it in `docs/api-contract.md`, normalize it in `values.py` or `merging.py`, then surface it upward.

The lower half of the stack never needs Home Assistant to be testable.

## Keeping the record honest

Three documents, three roles: `docs/api-endpoints.md` indexes every endpoint with its consumer, status and last-confirmed builds; `docs/api-contract.md` settles wire acceptance with probed facts, provenance tags, open questions and recorded divergences; `docs/api-ws-user.md` holds the current vendor apps' behavior, statics and parity checklist to re-run per vendor app release. Where an app-derived document and a live observation disagree, the live observation wins, and the disagreement is recorded rather than silently resolved. [CONTRIBUTING.md](../CONTRIBUTING.md) describes the discipline in full; the gates here keep it enforced — every doc-section citation resolves against the in-repo copy, every library-symbol citation against the installed package, and shipped text stays free of process narrative.

## The `smartbox` library

`smartbox.protocol`, `smartbox.core`, `smartbox.device` and `smartbox.session` are the extracted library, pinned by `manifest.json` to a published `smartbox` release. The integration owns only the HA adapter, the entity model and the platform wiring. The reseller table and node-type values come from the library; `tests/test_lib_contract.py` keeps the integration side in step with it. The library is versioned independently and is also usable without Home Assistant.

### Device semantics

The neutral device facts live in `smartbox.device` (`codes`, `capabilities`,
`setup`, `profile`, `control_modes`, `modes`, `storage`, `settings`, `view`,
`controller`, `boost`, `schedule`, `setpoint`): the reviewed product-code table,
operation-eligibility checks, setpoint/programme ranges, control-mode
catalogues, lock/boost policy, storage intents, status indicators, setting
gates, the typed state view and the shared boost/schedule planners. `storage_activity()`/`StorageActivity` owns the
controller-specific active indicator; `settings.true_radiant_indicator_available()`
owns the base heater status field; the E2 extra-energy, Elnur fan-venting,
Helki ventilation and power-level-limit gates live in `settings`. The adapter
maps those neutral values to Home Assistant states and decides which entity
classes to create. `controller_health_fields()` covers controller-health
fields only. Entity code imports
those modules directly; the compatibility re-export modules are gone. Entity
construction, the translation of service errors, the user's boost preferences
and the platform wiring stay in the adapter; the activation planning itself is
in `smartbox.device.boost`.

`resolve_profile(node_type, pid, fw_version, setup, max_limit_c=None)` is the
single resolution entry point. `pid` is the live or discovery
`version.pid[2:4].upper()`; `fw_version` gates the Helki storage and lock
profiles; `setup` supplies the factory and operational modes, boost config,
storage bounds, `max_stemp_limit` and `extra_options`. `max_limit_c` previews
a proposed ceiling; `resolve_stored_profile` applies the setup's stored limit
(`<= 0` disabled). Live `status` is not an input for entity presence: a node
lost at discovery must resolve the same profile. The one exception is the
boost/runback attribute visibility, which reads `status.boost_modes_available`
to decide whether a parameter slider exists.

Fallbacks: an unlisted htr/htr_mod PID uses ElectricHeater; an unlisted acm PID
uses HelkiStorage; an unlisted thm PID uses the thermostat 7–35 surface with
the control-mode select withheld; a missing PID uses the node-type default.
Auth or version failures leave the profile absent until a PID is seen.

The profile formulas and per-family table are in [profile-audit.md](profile-audit.md);
the change recipe for a controller fact is in
[CONTRIBUTING.md](../CONTRIBUTING.md#changing-a-controller-fact). The 3.3.0
library release and the integration pin update are pending; see
[status.md](status.md).

## Where to go deeper

| Question | Document |
| --- | --- |
| What does the vendor cloud do, per endpoint and frame? | `docs/api-contract.md` |
| What do the current vendor apps do? | `docs/api-ws-user.md` |
| Which endpoints exist, and are they current? | `docs/api-endpoints.md` |
| What statics does the vendor web app expose? | `docs/api-ws-user.md` §2.5–§2.8 |
| How do I set up and contribute? | `CONTRIBUTING.md` |
| How is the integration used? | `README.md` |
| What is in flight right now? | `docs/status.md` |
| How does the adapter consume the device model? | [Device semantics](#device-semantics) above; change recipe in [CONTRIBUTING.md](../CONTRIBUTING.md#changing-a-controller-fact) |
| How do I verify a claim against the real cloud? | `tools/live_probe.py` |
| What changed in each release? | `CHANGELOG.md` |
