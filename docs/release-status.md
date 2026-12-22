# v1.3.0 release status

See the [release notes](v1.3.0-release-notes.md). The [v1.2.0 publication record](v1.2.0-release-status.md) describes the earlier pre-release.

## Automated validation

Local validation of the recovery changes on Python 3.13 passed 235 tests with
91.5% line coverage, Ruff lint and formatting, strict mypy and a wheel build.
The [GitHub Actions matrix](https://github.com/pitblu-project/pitblu-core/actions/workflows/ci.yml)
covers Python 3.11, 3.12 and 3.13 on Linux.

## Physical and integration acceptance

| Gate | Status |
| --- | --- |
| Managed upgrade on Raspberry Pi | Recovery code exercised on a Pi with the previous package version label |
| Physical iGrill reconnect and four fresh channels | Verified after that upgrade and a controlled reconnect |
| Clean install and rollback of the v1.3.0 package | Pending |
| Continuous 24-hour four-probe soak | Pending |
| Live MQTT broker outage and recovery for v1.3.0 | Pending |

The Pi verification used a registered iGrill and a separate application that saved
readings to an existing test cook. See the [physical acceptance checklist](physical-acceptance.md)
for the remaining gates. v1.3.0 is labelled a pre-release.
