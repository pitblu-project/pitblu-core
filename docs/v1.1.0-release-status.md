# v1.1.0 release status

The [release notes](v1.1.0-release-notes.md) describe the changes. The
[review resolution](reviews/1.1.0-review-resolution.md) identifies the
implementation, tests and evidence limits for each finding. GitHub tags and
releases are the publication record for this version.

## Automated validation

The local Linux matrix ran the full suite with the repository's 90% coverage
minimum.

| Python | Pytest | Coverage |
| --- | --- | --- |
| 3.11.18 | 223 passed | 91.66% |
| 3.12.14 | 223 passed | 91.69% |
| 3.13.5 | 223 passed | 91.69% |

The matrix also ran Ruff linting and formatting, mypy, deployment shell
syntax, a clean standalone wheel install outside the checkout, CLI help and
entry-point checks, dependency inventories and `pip-audit`. The audits found
no known vulnerabilities after the CI-only setuptools pin was updated to
84.1.0. See the [dependency audit](dependency-audit.md).

GitHub Actions records the hosted results separately for each pushed commit.

## Physical and integration acceptance

| Check | v1.1.0 result |
| --- | --- |
| Raspberry Pi install, upgrade, rollback, systemd startup and reboot | Not run |
| BlueZ adapter and real iGrill V202 connection, cancellation and recovery | Not run |
| Temperature comparison across probe sockets and physical endurance | Not run |
| Live MQTT broker delivery and outage recovery | Not run |

Automated tests use controlled clocks, fake BLE clients, loopback HTTP
endpoints and a controlled MQTT client. The [Pi test record](physical-evidence.md)
and [physical acceptance checklist](physical-acceptance.md) document earlier
builds and the checks waived at v1.0.0 publication.

Weber specifies an iGrill 2 measurement range of −30 to 300 °C. The V202
wire representation of below-zero readings remains unverified. See the
[Bluetooth documentation](bluetooth.md) for the supported decoding and
[provenance](provenance.md) for the supporting evidence.
