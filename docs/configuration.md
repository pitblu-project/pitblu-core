# Configuration

Use `pitblu-core-config` for supported local terminal configuration and
`pitblu-core-config check` for diagnostics. The [guided terminal guide](terminal-tools.md) explains
the safe workflow. The [frontend integration guide](frontend-integration.md) lists every setting and
explains configuration-editor workflows and saved-versus-running behaviour.

The REST API exposes typed application settings. Precedence is:

1. package default;
2. optional YAML startup file;
3. `PITBLU_` environment values using `__` between path components;
4. transactional persisted override.

For example, `PITBLU_BLUETOOTH__SCAN_DURATION=7` sets `bluetooth.scan_duration`. YAML and
environment input use safe YAML scalar parsing. Unknown settings and invalid combinations stop
configuration loading.

For native deployment, `PITBLU_CONFIG_FILE` selects the YAML file and must name an existing file.
`PITBLU_DATABASE_PATH` and `PITBLU_MANAGED` are also deployment controls, excluded from normal
setting parsing. Managed mode requires token authentication and a previously bootstrapped hash;
it never generates an initial token in service logs. See [installation](installation.md).

## Setting families

- `server`: bind address, port and explicit CORS origins;
- `auth`: disabled or bearer-token mode;
- `security`: authentication/mutation admission, body size and simultaneous SSE limits;
- `bluetooth`: scan, connection, initialisation and read timings;
- `polling`: probe, battery, probe-stale, thermometer-heartbeat-stale, degraded,
  reconnect, transport heartbeat and stable timings;
- `mqtt`: enabled state, broker host and port, TLS, username, base topic and fixed QoS 1;
- `simulation`: disabled-by-default mode and one to four probes.

`polling.thermometer_heartbeat_stale_after` defaults to 15 seconds and controls only
thermometer communication ageing. `polling.availability_heartbeat` controls idle SSE comments
and MQTT service availability; it does not prove thermometer communication. Both are positive
seconds with a maximum of 3600.

Each setting response contains its effective value, source, type, description, default, minimum,
maximum, allowed values, editability, sensitivity and restart requirement. Secret values are never
part of this mapping.

The current implementation applies persisted changes on the next process start, so every setting
is reported with `restartRequired: true`.

`PATCH /api/v1/config` requires the current quoted ETag in `If-Match`. The full candidate is
validated before persisted overrides are replaced in one SQLite transaction. A stale version
returns HTTP 409 and changes nothing. `POST /api/v1/config/validate` performs the same whole-model
validation without persisting.

Values accepted through model coercion are exposed and stored using the setting's canonical type.
For example, `"false"` for `mqtt.enabled` becomes Boolean `false`, and `"1884"` for `mqtt.port`
becomes integer `1884`. The REST view and terminal defaults use those same types on reload.
Normalisation preserves layer precedence and source metadata. The API persists override keys only.
Older stored values use canonical types on read and are rewritten on the next successful
configuration update.

`mqtt.password` is currently the only allowed secret name. Its responses contain only name,
configured state and change time. The value is write-only. Administrator tokens are separate:
only a salted scrypt hash is stored, and rotation returns a replacement plaintext token once.

Unmanaged installations may disable authentication only when bound to loopback. Rotate an
administrator token over loopback before changing an unmanaged installation to token mode.
Managed startup and both REST validation paths require `auth.mode=token`. Managed metadata
reports `editable: false` and `allowed: ["token"]` for this setting. Validation and PATCH return
HTTP 422 for an attempt to disable it and preserve the current ETag and persisted overrides.

`PITBLU_DATABASE_PATH` is a deployment-level startup override rather than an application setting.
The development default is `pitblu-core.sqlite3` in the working directory. The native
installer sets the production path under `/var/lib/pitblu-core/` with restricted permissions.

Physical battery acquisition follows its interval after both success and failure. Cached readings
keep their original observation timestamps, and reconnecting triggers an immediate new attempt.
Saved settings can differ from workers' startup values until restart. See the
frontend guide for metadata limitations and saved-versus-running behaviour.
