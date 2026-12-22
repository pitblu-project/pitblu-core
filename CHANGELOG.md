# Changelog

Git tags and GitHub releases identify the published versions. This file
summarises changes that matter to users.

## [1.3.0] - 2026-12-22 (pre-release)

- Wait briefly for BlueZ to confirm release of the registered thermometer after disconnect.
- Give each thermometer connection attempt an overall deadline and bound waits during shutdown.
- Record the active recovery stage, stage duration, and retry delay in diagnostics or logs.
- Add regressions for delayed BlueZ release, stalled connection attempts, and delayed cancellation.

See [release notes](docs/v1.3.0-release-notes.md) and [release status](docs/release-status.md).

## [1.2.0] - 2026-12-15 (pre-release; hardware acceptance pending)

- Resume automatic recovery when re-enabled; make connection events authoritative.
- Protect live polling from discovery, and keep bounded, expiring opaque selections.
- Measure probe, battery and heartbeat freshness with monotonic acquisition deadlines.
- Allow rediscovery after an explicitly missing BlueZ record without assuming release.
- Signal slow SSE consumer overflow and close the stream for REST resynchronisation.
- Distinguish unknown probe presence from a confirmed unplugged probe.
- Validate the full systemd startup environment and use the effective API port in setup.
- Add an atomic device snapshot endpoint, diagnostic counters and `doctor` CLI alias.
- Remove an adapter/BlueZ import cycle.

See [release notes](docs/v1.2.0-release-notes.md) and [review resolution](docs/reviews/1.2.0-review-resolution.md).

## [1.1.0] - 2026-12-06

- Preserve thermometer identity during recovery and release, report failed
  disconnects, restore polling on Connect and honour changes to auto-reconnect.
- Reject out-of-range probe values, age each probe from its acquisition time
  and honour the battery read interval after failures.
- Keep the administration CLI on its configured loopback endpoint by ignoring
  proxy settings and rejecting redirects.
- Reconcile retained MQTT state after subscriber overflow and keep stream
  sequences increasing across re-registration within a session.
- Preserve token authentication in managed deployments and report and save
  configuration using canonical types.

See the [release notes](docs/v1.1.0-release-notes.md) and the
[review resolution](docs/reviews/1.1.0-review-resolution.md).

## [1.0.0] - 2026-09-25

- Added guided `pitblu-core-install` and `pitblu-core-config` commands for
  installation, setup and support checks.
- Added a thermometer communication heartbeat to REST, SSE and MQTT, plus an
  operator-requested force reconnect.
- Improved reconnection by refreshing device discovery, releasing leftover
  BlueZ connections and allowing more time for BLE connection and GATT
  service resolution. Diagnostics report safe failure details without
  exposing device identity or credentials.
- Physical testing showed four probes matching the iGrill display, successful
  targeted recovery and a twelve-hour monitored run without recorded errors.

The owner published v1.0.0 with some physical checks waived, not passed. The
published package had not itself been smoke-tested on the Pi at publication.
See [release status](docs/release-status.md) and the
[Pi test record](docs/physical-evidence.md).

## [0.9.0] - 2026-09-10

- Added the native Raspberry Pi gateway with REST administration, SSE events
  and optional MQTT telemetry for Weber iGrill V202 thermometers.
- Added explicit device registration, physical and simulated adapters, four
  logical probe channels and automatic recovery.
- Added bearer authentication and rotation, typed configuration, write-only
  secrets, a hardened systemd service, protected backups, upgrade, rollback
  and non-destructive uninstall.
- Passed the historical clean-Pi checks at commit
  `f3bc11488e72b966676c0f3a1844ea218259ab90fd`, including two physical
  probes, SSE, MQTT and reboot recovery. This is historical evidence, not
  v1.0.0 acceptance.
