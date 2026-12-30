# Development

This guide is for contributors maintaining the gateway and its device adapters.
For the public network contract, read [Advanced Features](advanced-features.md).
Follow the [contributor and documentation policy](../CONTRIBUTING.md).

## Set up and check a change

Use Git and Python 3.11, 3.12 or 3.13. From the repository root on Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m mypy src tests
.venv/bin/python -m pytest
bash -n deploy/manage.sh
```

On Windows, create the environment with `python -m venv .venv` and use
`.venv\Scripts\python.exe` for the Python commands. Shell syntax checking requires
Bash. These checks do not need a thermometer or a running service. CI runs the
same software checks on Linux with all three supported Python versions, builds
and installs a standalone wheel, and produces dependency inventories and audits.
See the [workflow](../.github/workflows/ci.yml) for its exact commands.

The documentation tests check local files and heading anchors, plus route,
setting, event and MQTT heartbeat coverage in Advanced Features. Review the
meaning of examples too: an inventory check cannot prove that instructions work.

## Try a client without Bluetooth hardware

After installing the development environment above, run this from the checkout
in a Linux terminal. It selects simulated readings, a separate development
database and loopback port 8090:

```bash
.venv/bin/pitblu-state bootstrap .venv/simulator.sqlite3
PITBLU_SIMULATION__ENABLED=true \
PITBLU_AUTH__MODE=token \
PITBLU_SERVER__PORT=8090 \
PITBLU_DATABASE_PATH=.venv/simulator.sqlite3 \
.venv/bin/pitblu-api
```

Save the initial administrator token shown by bootstrap.  Keep the terminal
private and do not redirect its output. The token remains valid for this database
until rotated. In another interactive terminal, run:

```bash
.venv/bin/pitblu-core-config --port 8090 igrill
```

Enter that token, scan and select **Simulated iGrill V202**, then register and
connect it. The REST probe responses and SSE/MQTT telemetry identify their source
as `simulated`. MQTT stays disabled unless configured. Use the
[integration reference](advanced-features.md) to exercise your client, and stop
the development process with Ctrl+C when finished. The simulator does not
establish physical compatibility or reliability.

## Keep the gateway boundary clear

pitblu-core owns discovery, connection and current thermometer readings. It has
a local administration console but no cooking workflow, alerts or temperature-history database.
Those application concerns belong in the separate
[pitblu-app repository](https://github.com/pitblu-project/pitblu-app).
Clients use REST to read current state and SSE to follow changes.
MQTT is an optional telemetry output.

| Component | Responsibility |
| --- | --- |
| `api.py` | FastAPI transport and generated OpenAPI; delegates device work to the administration service. |
| `service.py` | Serialises adapter access, tracks administrative operations and desired connections, schedules polling and recovery. |
| `adapters/base.py` | Shared asynchronous `DeviceAdapter` boundary for physical and simulated devices. |
| `connection.py` | Explicit desired and observed connection states, legal transitions and retry backoff. |
| `telemetry.py` | Current in-memory readings, independent freshness deadlines, communication heartbeat and canonical events. |
| `events.py` | Bounded recent-event history and subscriber queues; a slow client must not block sampling. |
| `mqtt.py` | Maps canonical events to the independent MQTT `v1` contract and reconciles retained state after overflow. |
| `storage.py`, `configuration.py`, `auth.py` | SQLite administrative state, validated configuration and token hashes. |

SQLite stores registrations, private device identities, desired state,
configuration overrides, integration secrets and bounded operation/event metadata.
Live readings and thermometer heartbeat state are held in memory and start again
after a process restart. They are not a durable telemetry log.

Keep configuration precedence as defaults, YAML, environment, then persisted
overrides.  Only local YAML may opt into token-free access.  Validate the complete candidate model before saving one transaction.
ETags prevent silent concurrent overwrites. Keep bearer authentication mandatory
outside loopback. Administrator tokens are stored as salted scrypt hashes;
integration secrets use separate write-only resources. See the
[security policy](../SECURITY.md) before changing these boundaries.

## Maintain a device adapter

`DeviceAdapter` exposes `source`, `is_connected`, discovery, registered-device
recovery, connection, disconnection and snapshot reads. Use the shared models in
`models.py`; keep native Bleak objects and Bluetooth addresses private. Public
discovery identifiers are opaque and short-lived.

The administration service owns automatic recovery and serialises device work.
Preserve adapter ownership through connection, initialisation and confirmed
physical release. A failed release must retain enough state for a safe retry.
Do not start reconnect loops from telemetry or heartbeat code. Background scans
must yield to live polling, recovery and administrative operations.

The retry policy uses 2, 4, 8, 15, 30 and 60 seconds, with up to 20 per cent
jitter. A stable connection resets it. Keep desired state separate from observed
state so a restart can resume eligible registrations without reporting an
unconfirmed connection as healthy.

For each `DeviceSnapshot`, timestamp individual probe reads when they finish and
the assembled snapshot when its cycle finishes.  For a cached battery reading,
reuse both `battery_observed_at` (UTC) and `battery_observed_monotonic` (seconds).
Update both on each successful read, even if the percentage stays the same.
On failure set `battery_available` to false and `battery_percent` to None.
Telemetry keeps the last successful measurement until the device is removed
or the service stops.  Only use the cycle time for a battery measured on every
cycle.  Sequence numbers and source
markers must retain the meanings in [Advanced Features](advanced-features.md).

Adapters must supply explicit evidence of successful thermometer communication.
For the V202, completed model-specific authentication, decoded probe reads
(including the absent-probe sentinel) and decoded battery reads count. Connection
flags, timers, cached readings and exceptions do not. Return initialisation
evidence from `connect`; populate `successful_communication_at` and its monotonic
counterpart with the newest successful exchange in a read cycle. `TelemetryState`
owns the separate heartbeat deadline and public mappings.

Use the deterministic simulator for hardware-independent device tests. It uses
the production models and supports one to four probes, presence, temperature
patterns, battery state, stale snapshots and connection failures without waiting
in real time. Inject the backoff random source to test retry boundaries. A new
adapter needs success, failure, no-probe, stale-data and simulation tests, plus a
description of which validated exchanges count as communication.

## V202 protocol and compatibility

The current physical adapter supports `igrill-v202`. Discovery matches the
`iGrill_V202-` name prefix or the temperature service UUID. The production
implementation and constants are in
[`igrill_v202.py`](../src/pitblu_core/adapters/igrill_v202.py) and
[`protocol.py`](../src/pitblu_core/protocol.py).

| Item | Implemented interpretation |
| --- | --- |
| Temperature service | `ada7590f-2e6d-469e-8f7b-1822b386a5e9` |
| Initialisation | Write sixteen zero bytes to `64ac0002-4a4b-4b58-9f37-94d3c52ffdf7`; read the 16-byte challenge at `64ac0003-4a4b-4b58-9f37-94d3c52ffdf7`; write that value unchanged to `64ac0004-4a4b-4b58-9f37-94d3c52ffdf7`. |
| Probe characteristics | `06ef0002`, `06ef0004`, `06ef0006`, `06ef0008`, each with suffix `-2e06-4b79-9e33-fce2c42805ec`; read in logical channel order 1–4. |
| Temperature | First two bytes as unsigned little-endian Celsius, accepted from 0°C to 300°C. The meaning of the observed third byte `80` is unverified. |
| Absent probe | Integer 63536 (`30f8` little-endian) means absent, with no temperature. |
| Unsupported value | Other values above 300, including `ffff80` and `2d0180`, produce an unavailable reading with `temperature_out_of_range`. Below-zero decoding remains unverified. |
| Battery | Standard characteristic `00002a19-0000-1000-8000-00805f9b34fb`; exactly one byte, from 0 to 100. |
| Unit metadata | The observed `000a000002` payload at `06ef0001-2e06-4b79-9e33-fce2c42805ec` is undetermined and does not transform the raw temperature. |

The adapter reads all four channels. A malformed or failed channel does not
discard other valid readings. Battery availability is independent. Reconnection
clears cached battery state and makes the next read due immediately.

Connection and service resolution have an explicit 20-second production deadline.
Each of the three initialisation exchanges has a 15-second deadline; each GATT
read has a 5-second deadline. These are adapter defaults, not an overall
15-second authentication deadline. The adapter requests pairing. The manual
`pitblu-v202-check` command has a separate 10-second default connection timeout;
use `--connect-timeout 20` when matching production behaviour.

The sanitised [protocol fixture](../tests/fixtures/v202/physical-proof.json)
contains direct probe payloads `140080` matching a 20°C display, `30f880` for
absent probes, `3c` for 60 per cent battery and the unit metadata above. It
validates only those observed protocol facts. Keep new protocol evidence in
similarly sanitised fixtures, with a clear distinction between physical captures
and synthetic boundary cases. Preserve research attribution in the
[third-party notices](../THIRD_PARTY_NOTICES.md).

## Keep terminal tools outside the service

`pitblu-core-install` is unprivileged orchestration over `deploy/manage.sh`.
The checkout launcher supplies the trusted source root before installation;
installed launchers follow the managed `current` release. Keep privileged
commands as fixed argument arrays and require specific confirmation. Invoke
deployment in the foreground without capturing its output so the one-time token
stays on the operator's terminal.

`pitblu-core-config` uses the loopback HTTP API, not database or configuration-file
writes.  Its transport connects directly to `127.0.0.1` or `::1`, disables environment
proxies and rejects redirects. Read the ETag before configuration mutations;
use whole-model validation and the write-only endpoint for secrets. Only a
confirmed service restart crosses the privilege boundary. Never add a token or
password command-line argument for convenience.

Keep presentation and sanitisation in `terminal.py`, host/package checks in
`system_checks.py`, HTTP transport in `api_client.py`, and workflows in the CLI
modules. Add diagnostics as `CheckResult` values. Extend the service schema before
adding a configuration prompt. Tests inject terminal input, command runners and
API clients. Preserve hidden secret input, control-character stripping and the
words PASS, WARN and FAIL even when colour is unavailable or `NO_COLOR` is set.

## Physical validation still required

Software tests and the protocol fixture do not establish complete Pi acceptance.
The following checks still lack recorded completion for the current package:

- Clean installation and rollback of the v1.3.0 package.
- A continuous 24-hour run with four physical probes.
- A live MQTT broker outage and recovery with v1.3.0.
- Heartbeat ageing while Bluetooth remains connected but the thermometer stops
  responding.
- A complete physical result for fresh registration, invalid-value handling and
  token rotation on the final package.

Run disruptive checks only in an agreed maintenance window, with no active cook.
Use one gateway and close competing thermometer apps. Do not run
`pitblu-v202-check` or `pitblu-ble-proof` alongside the installed service on the
same thermometer. They open their own Bluetooth connection. Compare physical
display values with probe presence, freshness and communication state; process
health alone is insufficient. Record the exact revision/package, OS, Python,
actions and observed results. Keep credentials, addresses and raw state out of
shared results. A failed, waived or unrun check remains unverified.

## Dependency and distribution checks

Direct runtime, development and build requirements are declared in
[`pyproject.toml`](../pyproject.toml). CI runs
[`dependency_inventory.py`](../scripts/dependency_inventory.py) and `pip-audit`,
then uploads per-Python inventory/audit artefacts. Inventories describe the
resolved environment; they are not a cross-platform lock file or a signed SBOM.
Keep generated inventories out of source control. Review installed licence and
notice files when redistributing a wheel environment or image, including system
packages such as BlueZ and systemd. A clean advisory scan does not establish that
the software is free of vulnerabilities.
