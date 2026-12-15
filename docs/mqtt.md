# MQTT

See the [frontend integration guide](frontend-integration.md) for every payload type,
SSE differences and subscriber reconciliation rules. In particular, service
availability reuses sequence values and must not use device-telemetry deduplication.

For normal terminal setup, run `pitblu-core-config mqtt`; it validates the same settings described
below and keeps the password on a hidden, write-only path.

The service publishes telemetry to MQTT when `mqtt.enabled` is true. MQTT is a read-only data
plane: the service does not subscribe to or accept administrative commands. The default broker is
local, but host, port, TLS, username and base topic are configurable. The password is managed only
through the write-only secret API.

## Topic contract

With the default `pitblu` base topic:

| Topic | Retained |
| --- | --- |
| `pitblu/v1/service/availability` | Yes, with Last Will |
| `pitblu/v1/devices/{deviceId}/availability` | Yes |
| `pitblu/v1/devices/{deviceId}/connection` | Yes |
| `pitblu/v1/devices/{deviceId}/heartbeat` | Yes |
| `pitblu/v1/devices/{deviceId}/battery` | Yes |
| `pitblu/v1/devices/{deviceId}/probes/{probe}/availability` | Yes |
| `pitblu/v1/devices/{deviceId}/probes/{probe}/temperature` | No |

Every publication uses QoS 1 and JSON. Consumers must tolerate duplicate delivery and can
deduplicate device telemetry by session, topic and sequence. Service availability reuses
sequence values; use the integration guide's arrival-order rules instead. Device topics contain a stable
public identifier, never a Bluetooth address. Probe numbers are one-based.

A temperature payload is shaped as follows:

```json
{
  "schemaVersion": 1,
  "deviceId": "igrill-v202-example",
  "probe": 1,
  "temperatureC": 20.5,
  "observedAt": "2026-09-05T12:00:00+00:00",
  "sequence": 42,
  "sessionId": "<process session>",
  "source": "physical"
}
```

Availability, connection and battery payloads use the same envelope and add their state fields.
The service publishes retained online state after connecting to the broker and configures a
retained unavailable Last Will before connecting. A normal publisher stop also publishes the
unavailable state.

The Last Will payload is prepared before connecting. Its `observedAt` is therefore the preparation
time, not the eventual disconnect time. Consumers should record their own receipt time for failure
detection. Device sequence counters span the lifetime of a topic in the running process,
including deletion and re-registration with the same public device ID. Restart creates a new
session and resets the counters.

Publisher failures enter retry backoff using base delays of 2, 4, 8, 15, 30 and 60 seconds with
20 per cent jitter. Backoff resets after a stable connection, not after every connection attempt.
`GET /api/v1/status` and `/api/v1/diagnostics` expose MQTT state, failure count and a safe error code.
`/ready` returns 503 while enabled MQTT is not connected; `/health` remains process liveness only.
An idle connection is checked by the configured availability heartbeat; loss can be detected on
the next publish, including that heartbeat. Broker delivery remains part of manual acceptance.

On connection or after its bounded queue overflows, the publisher reconciles the latest retained
device availability, connection, heartbeat, battery and probe availability. Overflow drops the
lagged batch, including transient temperatures, and reconciliation can complete over the same
broker connection. The service caches one event per retained stream, including a deleted
device's final offline state for the current process session. REST remains the authority for
which device IDs are registered. Normal shutdown flushes current offline state and publishes
service unavailability. Every process has a `sessionId` shared by SSE and MQTT telemetry.
Combine it with topic and sequence when identifying samples across process restarts.

Temperature messages are transient. Their `observedAt` is the completion time of the individual
probe read. Each probe's retained availability becomes false when its own measurement ages past
`polling.stale_after`, and REST suppresses the old value. Invalid measurements report unavailable
with `errorCode: "temperature_out_of_range"` for values outside the supported decoder range.
Battery messages keep the battery read timestamp. The cached value stays available while
snapshots continue and becomes unavailable after a failed read or a snapshot gap. Explicit
disconnect invalidates current readings.

## Thermometer heartbeat topic

`{baseTopic}/v1/devices/{deviceId}/heartbeat` is retained at QoS 1. It carries the standard
schema version, observation time, sequence, source, session and device fields plus `status`,
nullable `lastSuccessfulCommunicationAt`, `fresh` and `staleAfterSeconds`. Publications occur
for real communication success and unknown/stale/disconnected transitions, not from the MQTT
service heartbeat timer.

On service startup an unknown heartbeat in the new session replaces old retained device state.
Subscribers must nevertheless require retained service availability to be online, reject a
heartbeat from another session, and check its timestamp. Last Will/service availability proves
the publisher process; thermometer heartbeat proves the registered thermometer answered. See
[the complete heartbeat contract](thermometer-heartbeat.md).

Do not put credentials in YAML, shell history or source control. Configure `mqtt.password` through
the authenticated write-only secret endpoint. Additional consumers should use separate
least-privilege broker identities.

Probe availability payloads additionally include `presence`: `present`, `absent` or
`unknown`. Use unknown for invalid or stale observations. The Boolean `present` is
retained for compatibility. Device connection state comes from the administration
service, not the telemetry recorder.
