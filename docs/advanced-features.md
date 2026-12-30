# Advanced Features

This is the developer and integration reference for the current pitblu-core
implementation. For installation and everyday operation, use
[Getting Started](getting-started.md) and the [User Guide](user-guide.md).

pitblu-core manages the thermometer and current readings. Applications own their
user accounts, cooking sessions, history, graphs, alarms and notifications. Keep
those features and their databases outside the gateway. Its SQLite database is
administrative storage, not a public integration interface.

## Choose an interface

| Interface | Use it for |
| --- | --- |
| REST | Discovery, registration, connection controls, current state and configuration. This is the only command interface. |
| SSE (Server-Sent Events) | Live events over an HTTP connection, with REST reconciliation after interruptions. |
| MQTT, optional | Publishing telemetry to a broker for other consumers. The gateway accepts no MQTT commands. |

A web application should keep the gateway token in its protected backend and
relay REST/SSE to its users. Keep tokens out of browser storage, JavaScript
bundles, URLs and logs. The gateway has no built-in HTTPS or MQTT-over-WebSocket
endpoint. A web application must provide its own user authentication,
authorisation and secure transport. See the [security policy](../SECURITY.md).

The package default is `127.0.0.1:8080`. Loopback means the machine making the
request. A backend on another machine needs an explicitly configured trusted
network connection and token authentication. Do not expose the gateway directly
to the internet.

## Local console transport

The optional HTTPS listener serves the browser on one explicitly selected
private IPv4 address and port (default 8443).  The installer creates one
local account and a self-signed certificate.  See [browser setup](getting-started.md#browser-setup)
for verification.  Only the sign-in page and its assets are public.
`POST /admin/login` exchanges the console credentials for a temporary
session key.  The browser sends it in a custom header and discards it on
reload.  `POST /admin/logout` revokes it.  The HTTPS listener refuses API
bearer credentials and exposes only the operations used by the console.

The console uses `GET /admin/state` for service, radio and device snapshots
and `GET /admin/settings` for running and saved intervals, listener details
and a best-effort check of IPv4 and IPv6 defaults in the Linux main routing
table. Policy rules may select another route for particular traffic. Equal
metrics or multipath routes can leave the interface ambiguous. pitblu-core uses
iproute2, optional iwgetid or iw and one ping per identified gateway on an active
link. A missing reply means unknown.
`PATCH /admin/settings` requires If-Match and accepts scan duration,
probe interval and battery interval. The authenticated HTTPS console also
accepts one confirmed Boolean switch at a time for MQTT, API access or
simulation. Environment settings cannot be edited here. The service applies
saved settings on restart. See the [controls](user-guide.md#advanced).

With API access off, the API listener stays bound and serves only `/health`.
Other requests, including readiness, generated documentation and event
subscriptions, receive HTTP 403. Local administration clients also lose API
access. The authenticated HTTPS console retains its restricted device and
configuration operations. MQTT is independent. Enabling API access again
retains the existing address, port, credentials and TOKEN or loopback-only
NONE policy. No switch changes that policy.

`POST /admin/control` is restricted to HTTPS sessions. Confirmation and the
current console password are required for a password change, API token
rotation, forced reconnect, Bluetooth power, service restart or host reboot.
Treat HTTP 202 as acceptance only. Never log request bodies or token responses.

The browser must use the exact numeric Host and port, same-origin Fetch
Metadata and the X-PitBlu-Console header.  Writes require an exact Origin.
The HTTPS listener accepts only private IPv4 peers.  Its stream test opens
and closes a subscription without retaining a live feed.  The local browser
on the API port is disabled while HTTPS is configured.  Applications should
continue to use the separate REST API and SSE listener.

## REST authentication and API discovery

`GET /health` is always unauthenticated and returns only `{"status":"ok"}`.
With `auth.mode=token`, `/ready`, every `/api/v1/*` route and the generated
documentation require `Authorization: Bearer <administrator-token>`.
The optional `X-PitBlu-Auth-Mode` response header on `/health` reports
`token` or `none`.  Older services without it require a token in the CLI.
Status and diagnostics report `authMode`.  In explicit `none` mode omit
Authorization for all local REST and SSE calls.  Token rotation returns 409.
Use a direct loopback client with Host `localhost`, `127.0.0.1` or `[::1]`
and optional port.  Non-local peers, other hosts and requests with Origin,
Referer or Sec-Fetch-Site receive 403 even if CORS is configured.
Use token mode for browser integrations and remote services.

There is one administrator credential. There are no user accounts, roles,
read-only API tokens or OAuth. The initial installation token is shown once;
there is no token-read endpoint. Only a salted hash of the token is stored.

Generated documentation is available from the running gateway:

- `/openapi.json`: OpenAPI schema, including request models.
- `/docs`: Swagger UI.
- `/redoc`: ReDoc.

In `none` mode the gateway deliberately blocks direct browser access to
Swagger UI and ReDoc.  Use `pitblu-core-config` or fetch `/openapi.json` with a direct local
command-line client.  The local schema has no bearer requirement and reports
409 for rotation.  In token mode the schema marks every operation except health
with the `AdministratorBearer` requirement.

These routes also need the bearer header in token mode. A trusted backend relay
must supply it for both the HTML and schema requests. Many response schemas are
generic dictionaries, so use the field descriptions in this guide as well.

The following is an illustrative HTTP request, with a placeholder credential:

```http
GET /api/v1/status HTTP/1.1
Host: 127.0.0.1:8080
Authorization: Bearer <administrator-token>
```

`POST /api/v1/auth/token/rotate`, with the current token and no body, returns
`{"token":"<replacement-token>"}` once. Save the replacement securely and update
authorised clients. The previous token becomes invalid immediately for new
requests. Do not automatically retry after an ambiguous network failure: rotation
may have succeeded and invalidated the old token. An open SSE connection is
authenticated only when opened; rotation does not close it. Close and reopen
streams when changing credentials.

## HTTP resources

Unless shown otherwise, successful reads and updates return HTTP 200. Send JSON
request bodies with `Content-Type: application/json`. Unknown request-model
fields are rejected. Path identifiers are opaque; encode them as path segments.

| Method and path | Request and result |
| --- | --- |
| `GET /health` | Process liveness: `{"status":"ok"}`. |
| `GET /ready` | `{"status":"ready"}`; 503 with `{"status":"not_ready"}` while enabled MQTT is not connected. |
| `GET /openapi.json` | Generated OpenAPI schema. |
| `GET /docs` | Swagger UI HTML. |
| `GET /redoc` | ReDoc HTML. |
| `GET /api/v1/status` | Version, session, UTC time, host, MQTT and device-runtime diagnostics. |
| `GET /api/v1/diagnostics` | Same result as status. |
| `GET /api/v1/bluetooth` | `available` (Boolean or null), `connected`, `source`. |
| `POST /api/v1/scans` | `{}` or `{"duration":5}`; 202 operation. Duration is greater than 0 and at most 60 seconds. Refused while connected. |
| `GET /api/v1/scans/{scanId}` | Scan operation plus a `devices` array of discovery results. |
| `GET /api/v1/devices` | Registered-device array. |
| `POST /api/v1/devices` | Registration body below; 201 device, or `{device,operation}` if `connect=true`. |
| `GET /api/v1/devices/{deviceId}` | One registered device, including heartbeat. |
| `PATCH /api/v1/devices/{deviceId}` | Optional `friendlyName`, `automaticReconnection`, `discoveryId`; returns device. |
| `DELETE /api/v1/devices/{deviceId}` | Confirms link release and unregisters; 204 with no body. A release failure returns 409 and preserves the registration. |
| `POST /api/v1/devices/{deviceId}/connect` | No body; 202 operation. |
| `POST /api/v1/devices/{deviceId}/disconnect` | No body; 202 operation. |
| `POST /api/v1/devices/{deviceId}/reconnect` | No body; 202 operation; bypasses recovery backoff. |
| `GET /api/v1/devices/{deviceId}/snapshot` | Atomic per-device view: `{device,probes,battery,sessionId}`. Heartbeat is inside `device`. |
| `GET /api/v1/devices/{deviceId}/probes` | Probe array; `[]` before the first snapshot. |
| `GET /api/v1/devices/{deviceId}/battery` | Battery object; JSON `null` before the first snapshot. |
| `GET /api/v1/operations` | Up to 100 recent persistent operations. |
| `GET /api/v1/operations/{operationId}` | Operation; 404 if absent or evicted. |
| `GET /api/v1/events` | Up to 100 in-memory canonical events, oldest first. |
| `GET /api/v1/events/operations` | Up to 100 persistent operation/configuration events, not temperature history. |
| `GET /api/v1/events/stream` | Live SSE stream. |
| `GET /api/v1/config` | Version, setting metadata and secret status; quoted numeric `ETag` header. |
| `GET /api/v1/config/schema` | Same descriptive body, not JSON Schema; no ETag header. |
| `POST /api/v1/config/validate` | `{"values":{...}}`; validates the combined configuration without saving; `{"valid":true}`. |
| `PATCH /api/v1/config` | `{"values":{...}}` plus `If-Match`; transactional save, updated body and ETag. |
| `PUT /api/v1/config/secrets/mqtt.password` | `{"value":"<broker-password>"}`; returns name, `configured:true`, `changedAt`. |
| `DELETE /api/v1/config/secrets/mqtt.password` | No body; returns name, `configured:false`, `changedAt:null`. |
| `POST /api/v1/auth/token/rotate` | No body; replacement token returned once. |

There are no pagination/filter parameters, operation-cancellation, history-query,
firmware-update or service-restart endpoints.

## Discover, register and control a thermometer

1. List registered devices first. Do not register every nearby device or infer
   identity from a displayed name.
2. Post `{}` to `/api/v1/scans`. Poll `/api/v1/scans/{operationId}` until the
   operation succeeds or fails. Bluetooth work is serialised, so elapsed time can
   exceed the requested scan duration. A connected thermometer must be deliberately
   disconnected before scanning.
3. Let the operator select a returned result. A result contains `discoveryId`,
   `name`, `model` and nullable `rssi` (signal strength). Discovery IDs remain valid
   for five minutes after the last sighting, subject to a 256-entry cache. Rescan
   if a selection has expired.
4. Register the selected opaque ID. Do not send a Bluetooth address:

```http
POST /api/v1/devices HTTP/1.1
Host: 127.0.0.1:8080
Authorization: Bearer <administrator-token>
Content-Type: application/json

{"discoveryId":"<ID returned by scan>","friendlyName":"Garden thermometer","connect":true,"automaticReconnection":true}
```

`discoveryId` is required and non-empty. `friendlyName` is nullable and at most
100 characters. `connect` defaults to false and `automaticReconnection` to true.
With `connect=true`, registration can succeed even if the separate connection
operation later fails. List devices before retrying an uncertain registration.

A device representation contains:

| Field | Meaning |
| --- | --- |
| `deviceId` | Stable public identifier, persisted across restarts; use this in URLs and your application database. |
| `name`, `friendlyName`, `model`, `createdAt` | Discovery name, optional label, model and UTC registration time. Names are untrusted display text; escape them. |
| `automaticReconnection` | Whether the service may automatically recover a desired connection. |
| `desiredState` | Operator intent: `connected` or `disconnected`. |
| `observedState` | Current workflow state, independent of intent and reading freshness. |
| `heartbeat` | Recent validated thermometer communication; see below. |

Observed states include `discovered`, `connecting`, `initialising`, `connected`,
`polling`, `degraded`, `backoff`, `disconnected` and `unsupported`. Clients must not
require every short-lived transition to appear.

The registry supports several devices but only one active Bluetooth adapter owner.
A connection attempt takes ownership before its first reading. Switching devices
requires confirmed release of the current owner. Scan, connect, read and disconnect
share an adapter lock. Background scans pause during connections and recovery.

An omitted `friendlyName` in PATCH preserves it; explicit null clears it. An empty
PATCH leaves the device unchanged. Changing `discoveryId` requires disconnection
and a valid discovery selection; make this an explicit hardware-identity action.
Disabling automatic reconnection cancels waiting retries. An attempt already
running may finish and an established connection remains. Re-enabling it resumes
eligible recovery. Startup recovery requires desired state `connected`,
automatic reconnection enabled and an identity for the running adapter.

Changing mode keeps registration IDs and desired states. REST still lists
inactive registrations as disconnected, with no current readings or heartbeat
source. They emit no live SSE or MQTT telemetry and cannot reserve the adapter.
A connection request or a cross-mode identity change returns HTTP 409. For
an older registration without an identity, scan and explicitly select a fresh
`discoveryId` with PATCH before connecting. Names never determine the source.

Explicit disconnect persists desired state `disconnected`, stops polling and
cancels recovery. If physical release fails, the operation fails, the still-connected
adapter is reported as degraded and ownership remains so release can be retried.
The disconnected heartbeat reflects operator intent; it does not prove release.
Deletion also requires release and leaves the registration intact on failure.

## Asynchronous operations and safe errors

Scan, connect, disconnect and reconnect return an operation such as:

```json
{
  "operationId": "<opaque operation ID>",
  "kind": "reconnect",
  "deviceId": "igrill-v202-example",
  "status": "queued",
  "createdAt": "2026-12-01T12:00:00+00:00",
  "updatedAt": "2026-12-01T12:00:00+00:00",
  "errorCode": null
}
```

HTTP 202 means accepted. Poll `/api/v1/operations/{operationId}` with a bounded
deadline and a modest interval, such as one second. Status progresses through
`queued`/`running` to `succeeded` or `failed`; scan has null `deviceId`. After a
terminal result, fetch the device snapshot. A successful connection operation
confirms the connection/initialisation path, not a fresh reading from every probe.
Inspect heartbeat and each probe separately. SSE operation events can prompt a
refresh but cannot replace it.

An identical pending connection action returns its existing operation; conflicting
pending actions return 409. Concurrent scans share a pending scan. Connect restores
sampling if the Bluetooth link remains but the poller has stopped. Repeated
connection/disconnection requests converge on the requested state, but may create
different operation IDs. There is no arbitrary idempotency-key contract.

Interrupted operations can fail with `interrupted`; ordinary operation failures
use `device_operation_failed`. Records are bounded to 100. Scan-operation metadata
may survive a restart while its in-memory discovery results do not. Do not invent
a detailed hardware cause from a general error code.

Handled errors use this envelope:

```json
{"error":{"code":"state_conflict","message":"...","correlationId":"..."}}
```

Optional `details` contain redacted validation fields (`type`, `location`,
`message`), never submitted values. Common statuses are 401
`authentication_required`, 404 `not_found`, 409 `state_conflict`, 422
`validation_error` and 500 `internal_error`. Resource limits can also return
408, 413 and 429. Framework routing, proxy and network errors need not have this
shape; handle non-JSON responses safely.

Use `X-Correlation-ID` for request tracing; it is not an operation ID. A supplied
ID must contain 1–64 letters, digits, dots, underscores or hyphens, otherwise it is
replaced. Do not log request bodies, bearer headers or secret response values.
Refresh state after an uncertain mutation rather than blindly repeating it.

## Health, communication and reading freshness

These are separate facts:

| Evidence | What it establishes |
| --- | --- |
| `/health` answers | The HTTP process is alive. |
| `/ready` returns 200 | Enabled MQTT is connected, or MQTT is disabled. It does not check the thermometer. |
| SSE activity or MQTT service availability | The transport/publisher can carry messages. |
| `available` from `/api/v1/bluetooth` | Physical adapter power, or true in simulation; null means unknown. |
| Device `observedState` | The Bluetooth connection/polling workflow state. |
| Thermometer `heartbeat` | A recognised thermometer exchange succeeded recently. |
| Per-probe `fresh`, `presence` and value | That particular probe has a usable current observation. |

Status/diagnostics return `status`, `version`, `time`, `sessionId`, `mqtt`,
`deviceRuntime` and `host`. Top-level status can be `ok` with no connected
thermometer. Disabled MQTT is `{"state":"disabled"}`. Otherwise MQTT reports
`state`, cumulative `failures`, nullable `errorCode` and nullable `retryIn` (the
scheduled delay, not a live countdown). States include `starting`, `connecting`,
`connected`, `backoff` and `stopped`.

`deviceRuntime` contains `stopping`, `connected`, `pollingTasks`, `recoveryTasks`,
`pendingOperations`, `errorCode`, `failureStage`, `failureType`, `failureDetail`,
`discoveryErrorCode`, `uptimeSeconds`, `recoveryAttempts`, `pollFailures` and
`connectionProgress`. Progress entries contain `operationId`, `deviceId`, `stage`
and `stageSeconds`; an empty array means no connection operation is active.
Failure details are restricted to safe first-party messages. Host fields
`bluetoothPowered` and `clockSynchronized` are true, false or null, from bounded
read-only checks cached for 15 seconds.

### Thermometer heartbeat

Heartbeat advances only for validated model-specific initialisation, decoded
probe reads (including a recognised unplugged response) or decoded battery reads.
A connection flag, timer, cached battery value, failed read or invalid temperature
does not advance it. Later failures in the same cycle do not change an earlier
successful exchange time.

The device's `heartbeat` object is shaped as follows:

```json
{
  "status": "healthy",
  "lastSuccessfulCommunicationAt": "2026-12-01T12:00:00+00:00",
  "fresh": true,
  "staleAfterSeconds": 15.0,
  "sequence": 27,
  "source": "physical",
  "sessionId": "<process session>"
}
```

| Status | Meaning |
| --- | --- |
| `unknown` | No successful communication in this process session. |
| `healthy` | Success within `polling.thermometer_heartbeat_stale_after`. |
| `stale` | Previous success has aged, or a disconnected device is awaiting new evidence. |
| `disconnected` | The operator requested desired state `disconnected`. |

The timestamp and REST `source` are null before the first success. Age is not
serialised; derive display age from the timestamp. Heartbeat is not persisted:
restart creates a new session and clears old evidence. Deletion clears evidence;
re-registration of the same public ID keeps sequence high-water marks within the
current session.

A battery reply may keep heartbeat healthy while probe sampling fails. With no
probes inserted, valid unplugged replies keep communication healthy. If all
recognised exchanges fail, heartbeat ages to stale while the independent recovery
state machine may move through degraded/backoff. Heartbeat itself never requests
a reconnect. Normally allow automatic recovery; an operator can deliberately use
the existing reconnect operation to bypass backoff.

### Probes and battery

Probe objects contain `probe` (1–4), `available`, legacy Boolean `present`,
`presence`, `fresh`, nullable `temperatureC`, `observedAt`, `sequence`, `source`
and nullable `errorCode`. To read the actual temperature and its physical/simulated
source, request the registered device's probes:

```http
GET /api/v1/devices/<deviceId>/probes HTTP/1.1
Host: 127.0.0.1:8080
Authorization: Bearer <administrator-token>
```

The response is an array. One fresh physical probe entry looks like:

```json
{"probe":1,"available":true,"present":true,"presence":"present","fresh":true,"temperatureC":21.0,"observedAt":"2026-12-01T12:00:00+00:00","sequence":9,"source":"physical","errorCode":null}
```

Display a number only when available, fresh, present and non-null. Zero is a
valid reading. A fresh unplugged socket can have `available:true`, `fresh:true`,
`present:false`, `presence:"absent"` and `temperatureC:null`. Use `presence`
(`present`, `absent`, `unknown`) to distinguish this from a failed or stale read.
The legacy `present` Boolean alone is insufficient. Device availability means
at least one usable probe response, which can be an unplugged response; it does
not guarantee a numeric temperature.

Each probe has its own read-completion timestamp and stale deadline. Stale values
retain observation metadata but return `fresh:false`, `available:false`,
`presence:"unknown"` and a null temperature. Stale probes report `errorCode:"stale"`;
out-of-range V202 temperatures report `temperature_out_of_range`, are unavailable
and produce no temperature events. The current decoder accepts 0–300°C plus the
recognised unplugged sentinel. Negative-temperature wire encoding is unverified
and is rejected. This is a decoder limit, not a claim about the thermometer's
physical measurement range. Allow unknown future error codes.

Battery objects contain `available`, `fresh`, nullable `percentage`, `observedAt`,
`sequence` and `source`. An empty probe array or null battery means no snapshot
yet.  Before the first successful V202 battery read, an unavailable battery
reports the attempt time in `observedAt`.  After that, `observedAt` records the last
successful battery read, even if the percentage stays the same on a new read.

A Bluetooth connection tells you the link is up.  A healthy heartbeat tells you
the thermometer replied recently.  Each probe has its own freshness deadline.
Probe replies can keep the heartbeat healthy while the battery reading expires.

The V202 checks the battery every 300 seconds by default.  It tries on the next
eligible probe cycle after `polling.battery_interval`, including after a failure.
Reconnecting prompts a new attempt.  After a failed or invalid battery read,
a disconnect or expiry, pitblu-core needs a new successful battery read.

The reading expires when its age reaches `polling.battery_interval` plus
`polling.probe_interval` plus nine times `bluetooth.read_timeout` (350 seconds by
default).  If the battery falls due just after the check, pitblu-core can still have
four probes to read.  It then waits one polling interval and reads the battery
and four probes before publishing the next snapshot.

A gap of `polling.stale_after` between snapshots also makes the battery unavailable.
When sampling resumes, pitblu-core can report a still valid cached reading as available
again.  This change in availability preserves `observedAt` and the original expiry
time.  Probe replies never extend the lifetime of a battery reading.

While the battery is unavailable, REST returns `fresh: false`, `available: false` and `percentage: null`.
SSE and MQTT report the same availability, percentage and observation time.
Label stored last-known values as historical and `source:"simulated"` as test data.

## Sessions, sequences and time

`sessionId` identifies one running process and is shared by REST snapshots, SSE
and MQTT. Restart changes it and resets live counters. Persisted operation/config
records can describe earlier sessions. Device IDs persist; session IDs do not.

UTC ISO 8601 timestamps report when an observation or transition occurred. Probe
times are individual read-completion times. Battery time is its own last read.
Heartbeat `observedAt` in an event describes a successful exchange or state
transition; `lastSuccessfulCommunicationAt` remains the exchange time.
Freshness deadlines use a monotonic clock (elapsed time unaffected by wall-clock
correction). Remote clients should also track receipt time and stream health;
UTC clock adjustments can move timestamps backwards.

There is no global sequence across devices, resources or transports:

- Device canonical events increase per `(deviceId, event type, probe)` stream
  within a session. Deletion/re-registration under the same ID preserves these
  high-water marks. SSE and MQTT copies describe the same underlying events.
- REST probe and battery sequences are acquisition/snapshot counters. They are
  not event-stream cursors and cannot be directly compared with availability or
  temperature event counters. REST heartbeat sequence belongs to its heartbeat
  stream.
- Operation events use sequence 1; follow `operationId` and refresh the operation.
  Configuration events use the configuration version.
- MQTT service availability deliberately reuses sequence 1 for online and 2 for
  offline. Apply these states in arrival order with receipt times, not by taking
  the largest sequence.

Use a single chosen ingest transport for stored history, or explicitly deduplicate
copies. The gateway does not backfill missed telemetry.

## SSE subscription and recovery

Open `GET /api/v1/events/stream`.  Include the bearer header in `token` mode.
Omit it in `none` mode.  The response uses
`text/event-stream` with buffering disabled and no-store caching. Native browser
`EventSource` cannot attach an arbitrary bearer header; use a protected backend
relay or fetch-based stream parser. Never put the token in a URL.

Read complete frames, including partial network chunks, named events, comments
and blank-line delimiters:

```text
id: <unique event ID>
event: probe.temperature
data: {"schemaVersion":1,"eventId":"<unique event ID>","sessionId":"<process session>","type":"probe.temperature","observedAt":"2026-12-01T12:00:00+00:00","sequence":9,"source":"physical","deviceId":"igrill-v202-example","probe":1,"data":{"temperatureC":21.0}}

```

Every canonical event contains `schemaVersion`, `eventId`, `sessionId`, `type`,
`observedAt`, `sequence`, `source`, `deviceId`, `probe` and `data`. Non-applicable
device/probe fields are null. Source is `physical` or `simulated`.

| Event type | Fields inside `data` |
| --- | --- |
| `service.availability` | `available`. |
| `device.availability` | `available`, optional `reason`. |
| `device.connection` | `state`. |
| `thermometer.heartbeat` | `status`, nullable `lastSuccessfulCommunicationAt`, `fresh`, `staleAfterSeconds`. |
| `device.battery` | `available`, nullable `percentage`, optional `reason`. |
| `probe.availability` | `available`, `present`, `presence`, optional `reason` or `errorCode`. |
| `probe.temperature` | `temperatureC`. |
| `operation.state` | `operationId`, `kind`, `status`, `errorCode`. |
| `configuration.changed` | `version`, changed `settings` names; no values or secrets. |

The stream sends new events only. There is no initial snapshot, durable cursor
or `Last-Event-ID` replay. `/api/v1/events` is a bounded in-memory view, not a
replay guarantee. An idle `: heartbeat` comment is sent at
`polling.availability_heartbeat`; it proves transport activity, not thermometer
communication or fresh readings. Secret writes and token rotation do not emit
configuration events.

Each subscriber queue holds at most 100 events. A slow subscriber receives this
transport-only frame and the stream closes:

```text
event: resync.required
data: {}

```

It has no canonical event ID. Reconnect with capped backoff and fetch REST state.
On initial connection or reconnection, subscribe before fetching snapshots and
buffer incoming events during the fetch. A conservative client can treat events
as invalidation hints and refetch the affected atomic device snapshot; refetch
again if relevant events arrived during the fetch. This avoids comparing unrelated
REST and event counters. Clients maintaining their own event reducer must preserve
per-stream ordering, reconcile on ambiguity and periodically refresh REST. A new
session invalidates previous live counters and evidence. Mark feed interruptions
visibly; do not present cached readings as continuously live.

Excess simultaneous streams return 429 (default limit eight). Normal shutdown
closes streams without guaranteeing a final offline event. Close an existing
stream when rotating credentials, then reconnect with the new token.

## MQTT setup and subscriber contract

MQTT is disabled by default and is optional. Use `pitblu-core-config mqtt` for
guided local setup. Configure the broker host, port, TLS, username and base topic,
then supply the password through its hidden input or the write-only secret API.
Do not put credentials in YAML, command arguments or source control. Other
consumers should have separate broker identities restricted to the topics they
need. MQTT authentication is separate from the REST administrator token.

TLS uses the system trust store. There is no client-certificate or custom-CA API;
enabling TLS does not change the port automatically. The default is local
`127.0.0.1:1883` with TLS disabled. Save configuration, restart at a suitable
maintenance time and check MQTT diagnostics and actual broker receipt. Configuration
validation checks values, not broker connectivity or delivery.

Let `B` be `mqtt.base_topic` with leading/trailing slashes removed (default
`pitblu`). Use separate base topics for separate gateways. All publications are
JSON at QoS 1 (delivery may be duplicated). Probe numbers are one-based.

| Topic | Retained | Payload-specific fields |
| --- | --- | --- |
| `B/v1/service/availability` | Yes, Last Will | `available`. |
| `B/v1/devices/{deviceId}/availability` | Yes | `available`, optional `reason`. |
| `B/v1/devices/{deviceId}/connection` | Yes | `state`. |
| `B/v1/devices/{deviceId}/heartbeat` | Yes | `status`, nullable `lastSuccessfulCommunicationAt`, `fresh`, `staleAfterSeconds`. |
| `B/v1/devices/{deviceId}/battery` | Yes | `available`, nullable `percentage`, optional `reason`. |
| `B/v1/devices/{deviceId}/probes/{probe}/availability` | Yes | `available`, `present`, `presence`, optional `reason` or `errorCode`. |
| `B/v1/devices/{deviceId}/probes/{probe}/temperature` | No | `temperatureC`. |

Every payload contains `schemaVersion:1`, `observedAt`, `sequence`, `source` and
`sessionId`; device/probe identifiers are included where applicable. Unlike SSE,
MQTT flattens type-specific fields into the top level and omits `eventId`, `type`
and `data`. Operation/configuration events are not published. For example:

```json
{"schemaVersion":1,"observedAt":"2026-12-01T12:00:00+00:00","sequence":9,"source":"physical","sessionId":"<process session>","deviceId":"igrill-v202-example","probe":1,"temperatureC":21.0}
```

Subscribe at QoS 1. `B/v1/devices/+/probes/+/temperature` selects temperatures;
`B/v1/#` selects the whole telemetry tree. Deduplicate device telemetry by gateway,
session, full topic and sequence. Apply the separate service-arrival rule above.

The publisher sets a retained unavailable Last Will before connecting, then
publishes retained online state. A Last Will is the broker's message after an
unexpected publisher loss. Its `observedAt` is prepared before connection, not
when failure occurs; use your own receipt time. Graceful shutdown attempts to flush
offline device state and publish service unavailability. Network failure may
prevent final delivery.

Retained messages are broker-cached state, not proof of freshness. Require current
service availability to be online, check session IDs, and evaluate communication
and reading evidence separately. On process startup, registered devices publish
new-session heartbeat state without old communication evidence. Heartbeat events
occur for new successes and unknown/stale/disconnected transitions, never from
the MQTT service-heartbeat timer.

On broker connection, or after queue overflow, the publisher reconciles its latest
retained device availability, connection, heartbeat, battery and probe availability.
Overflow discards the lagged batch, including transient temperatures; reconciliation
can continue over the same broker connection. Temperature messages are not retained.
Use REST for initial readings, then wait for new temperatures. Clear a displayed
current value when availability becomes false.

Publisher failures use retry base delays of 2, 4, 8, 15, 30 and 60 seconds with
20 per cent jitter. Backoff resets after a stable connection, not every attempt.
An idle publisher checks broker connectivity through its availability heartbeat;
loss may be detected only on the next publish. `/ready` returns 503 while enabled
MQTT is not connected. Diagnose the broker separately from Bluetooth.

The process retains a deleted device's final offline state for reconciliation.
Broker-retained topics can outlive registrations, restarts or base-topic changes.
REST is authoritative for which devices are registered; broker cleanup is an
operator task. Neither retained state nor QoS provides a durable temperature history.

## Advanced configuration

For routine changes, use `pitblu-core-config`. Configuration precedence, lowest
to highest, is package defaults, optional startup YAML, `PITBLU_` environment
values, then transactional persisted overrides. Use `__` between environment
path components; for example `PITBLU_BLUETOOTH__SCAN_DURATION=7`. YAML/environment
values use safe YAML parsing. Unknown settings or invalid combinations stop loading.

`PITBLU_CONFIG_FILE` must name an existing startup YAML file.
`PITBLU_DATABASE_PATH` selects the administrative database (development default:
`pitblu-core.sqlite3` in the working directory).  `PITBLU_MANAGED=true` identifies the native service.
Every startup in token mode requires a valid credential record.  Only YAML
can select `none`.  The environment may force `token`.  Legacy saved token
settings are ignored and other saved modes stop startup.
These deployment controls are excluded from ordinary setting parsing. Native
installation sets the protected [managed paths](user-guide.md#managed-files).

### Settings reference

Timing values below are seconds; `>0–N` means strictly greater than zero and at
most N. Integer ranges include both endpoints.

| Setting | Package default | Constraint and purpose |
| --- | --- | --- |
| `server.bind` | `127.0.0.1` | `127.0.0.1`, `::1` or `0.0.0.0`; non-loopback requires token mode.  |
| `server.api_enabled` | true | Consumer REST and SSE switch. Change in the HTTPS console. Restart required. |
| `server.port` | 8080 | Integer 1–65535. |
| `server.cors_origins` | `[]` | Explicit browser-origin array; empty disables CORS. |
| `auth.mode` | `token` | `token` or local-only `none`.  Read-only via REST.  |
| `security.auth_requests_per_minute` | 300 | Integer 10–3600; process-wide authentication admission. |
| `security.mutations_per_minute` | 30 | Integer 1–300; process-wide mutation admission. |
| `security.maximum_body_bytes` | 16384 | Integer 8192–65536; mutation request-body limit. |
| `security.maximum_sse_clients` | 8 | Integer 1–32; simultaneous stream limit. |
| `bluetooth.scan_duration` | 5 | >0–60; scan duration. |
| `bluetooth.missing_scan_interval` | 15 | >0–3600; discovery supervisor interval while missing. |
| `bluetooth.connected_scan_interval` | 60 | >0–3600; supervisor sleep while connected; scans are suppressed. |
| `bluetooth.connect_timeout` | 20 | >0–120; connection deadline. |
| `bluetooth.initialise_timeout` | 15 | >0–120; individual model-initialisation exchange deadline. |
| `bluetooth.read_timeout` | 5 | >0–60; individual read deadline. |
| `polling.probe_interval` | 5 | >0–300; work duration can lengthen the actual cadence. |
| `polling.battery_interval` | 300 | >0–3600; battery acquisition at the next eligible probe cycle. |
| `polling.stale_after` | 15 | >0–3600; probe/snapshot freshness threshold. |
| `polling.thermometer_heartbeat_stale_after` | 15 | >0–3600; validated communication freshness threshold. |
| `polling.degraded_after_failures` | 3 | Integer 1–100; failed cycles before degraded state. |
| `polling.forced_reconnect_after` | 30 | >0–3600; recovery threshold without usable probe observations. |
| `polling.availability_heartbeat` | 60 | >0–3600; idle SSE comments and MQTT service-heartbeat interval. |
| `polling.stable_backoff_reset` | 60 | >0–3600; stable duration before resetting backoff. |
| `mqtt.enabled` | false | Enable optional publisher. |
| `mqtt.host` | `127.0.0.1` | Non-empty, at most 253 characters. |
| `mqtt.port` | 1883 | Integer 1–65535; select the TLS port explicitly. |
| `mqtt.tls` | false | System-trust TLS. |
| `mqtt.username` | null | Nullable string, at most 128 characters. |
| `mqtt.base_topic` | `pitblu` | 1–128 characters; no `+`, `#` or NUL. |
| `mqtt.qos` | 1 | Fixed at 1. |
| `simulation.enabled` | false | Use simulator instead of physical hardware. |
| `simulation.probe_count` | 4 | Integer 1–4. |

The config response contains `version`, `settings` (a dotted-name map) and
`secrets`. Each setting describes `value`, `source`, `type`, `description`,
`default`, `minimum`, `maximum`, `allowed`, `editable`, `sensitive` and
`restartRequired`. Sources are `default`, `yaml`, `environment` and
`persisted_override`. Metadata uses Python type names, not JSON Schema:
nullable `mqtt.username` has default type `NoneType`. A timing minimum of 0 is
exclusive. Validate through the API rather than metadata alone.

### Validate and save changes

Read `/api/v1/config` and retain its quoted numeric ETag. Submit dotted setting
names in `values`; validation considers the full combined configuration:

```http
POST /api/v1/config/validate HTTP/1.1
Host: 127.0.0.1:8080
Authorization: Bearer <administrator-token>
Content-Type: application/json

{"values":{"polling.probe_interval":5}}
```

Then PATCH with the actual ETag returned by GET (here, `"3"` is illustrative):

```http
PATCH /api/v1/config HTTP/1.1
Host: 127.0.0.1:8080
Authorization: Bearer <administrator-token>
Content-Type: application/json
If-Match: "3"

{"values":{"polling.probe_interval":5}}
```

The candidate is validated before overrides are replaced in one SQLite transaction.
Missing, invalid or stale `If-Match` returns 409 without saving. Refetch and
reconcile conflicts; validation does not reserve a version. Model-coerced inputs
are returned/stored in canonical types, such as `"false"` becoming Boolean false.
There is no API to remove an override and reveal a lower layer: writing the
default still creates an override. Null is not a general reset instruction.

All settings currently require restart. Saving changes updates the configuration
API immediately, while running workers, listener and authentication retain their
startup settings. Present changes as saved and pending restart. There is no
active-versus-pending diff or restart API. Coordinate maintenance with an operator;
bind, port or authentication changes can affect access.

Validation and PATCH reject `auth.mode` with 422, preserving the ETag and
overrides.  Use [local administration](user-guide.md#administrator-access)
to change mode or recover a credential.  Startup never generates a token.

`mqtt.password` is the only supported secret name. PUT accepts a non-empty string
of at most 4096 characters. Secret status exposes only configured state and change
time; the value is write-only but stored in the protected database. Treat backups
as sensitive. Secret writes do not use `If-Match`, increment the configuration
version or emit a configuration event. Password changes/deletion require a restart
for the running publisher. A configured response proves storage, not broker login.
Never submit a displayed password mask as a new secret. Token rotation is separate
and takes effect immediately for new requests.

### CORS and request limits

CORS (browser cross-origin access) is disabled by default. Configured origins allow
GET/POST/PATCH/PUT/DELETE and the `Authorization`, `Content-Type`, `If-Match` and
`X-Correlation-ID` request headers. `ETag`, `X-Correlation-ID` and `Retry-After`
response headers are exposed. CORS supplies neither user authentication nor
encrypted transport; a protected backend relay remains the recommended boundary.

Rate limits use process-wide token buckets with burst capacity `min(rate,10)`;
they reset on process restart. Excess requests return 429 `rate_limited` with
`Retry-After` seconds. Extra SSE clients also return 429. Token verification is
limited to two concurrent jobs. Mutation bodies, including chunked requests,
have the configured size bound: overflow returns 413 `request_too_large` and
body reception over five seconds returns 408 `request_timeout`. Responses disable
caching and set `X-Content-Type-Options: nosniff`. Retry only safe operations and
honour the indicated delay.

## Integration boundaries

On a fresh installation, `pitblu-core-install install --simulate` sets
`simulation.enabled` to true in the protected YAML. The flag applies only
to installation and its matching preflight (`check --simulate`). The check
alone saves nothing. The usual configuration precedence and authentication
rules still apply. Upgrades preserve the configuration.
Guided upgrades use the managed startup settings, including environment
and saved overrides. Only an effective simulator configuration skips the
controller check. Physical mode requires a powered controller.

The physical adapter supports Weber® iGrill V202 and up to four probe channels.
Do not assume another iGrill model is compatible. Simulation is selectable but
its internal pattern/fault controls are test interfaces, not REST endpoints.
Keep simulated data distinct from real hardware. The gateway has no durable
temperature history, reliable replay, alarm delivery or safety-certified cooking
alarm. An application must record gaps and provide its own storage and safeguards.

API and simulator tests establish software behaviour; they do not establish
physical Bluetooth or broker acceptance on a particular installation. Check the
actual device and intended MQTT consumer during planned commissioning. For
adapter implementation and repository checks, see [Development](development.md).
