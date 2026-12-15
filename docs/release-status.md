# v1.2.0 release status

The [release notes](v1.2.0-release-notes.md) and [review resolution](reviews/1.2.0-review-resolution.md)
describe the v1.2.0 pre-release, pending hardware acceptance. Earlier [v1.1.0 validation](v1.1.0-release-status.md)
is historical and does not establish v1.2.0 acceptance.

## Automated validation

Publication validation on Windows/Python 3.13.18 installed the actual pinned
runtime, development and build dependencies without import shims. All 232 tests
passed with 91.53% line coverage (90% required). Ruff 0.16.8 lint and formatting,
mypy 2.3.1 strict checking of 64 source/test files, deployment Bash syntax and
pip-audit 2.10.1 passed; the audit reported no known vulnerabilities.
Formatting and typing failures in the supplied bundle were corrected.

The GitHub CI matrix runs these checks on Linux/Python 3.11, 3.12 and 3.13,
including standalone wheel installation, entry-point smoke checks and dependency
inventories/audits. Matrix results will be recorded before tagging.

Comparison baseline: main `f726a4ee6a09ace57026ef44cc619bcf4e0af07e`, whose
tracked tree matches v1.1.0. All tracked files were present in the supplied bundle;
only changed or new files were integrated, preserving history and unrelated files.

## Physical and integration acceptance

| Gate | Status |
| --- | --- |
| Raspberry Pi installation, upgrade, rollback, reboot and systemd environment preflight | Not run |
| Real iGrill V202 and BlueZ discovery, release and recovery | Not run |
| Four physical probes and 24-hour endurance run | Not run |
| Live MQTT broker delivery and outage recovery | Not run |

The [physical acceptance checklist](physical-acceptance.md) and earlier
[physical evidence](physical-evidence.md) are retained. The decoder's below-zero
representation is still unverified. Do not rely on the gateway as the sole food
safety thermometer. The GitHub release is a pre-release; no v1.2.0 physical
hardware testing or live deployment has been performed as part of publication.
