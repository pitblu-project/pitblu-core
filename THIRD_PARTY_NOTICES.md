# Third-party notices

No third-party source code has been copied or substantially adapted into this
repository. Runtime and development packages retain their own licences and
copyright notices in their installed distributions.

Current direct dependencies are declared in [pyproject.toml](pyproject.toml).
The project's MIT licence does not relicense dependencies. Keep their copyright,
licence and notice files when redistributing an installed environment or image.
Such distributions also need a review of the system packages they contain.
The [development guide](docs/development.md#dependency-and-distribution-checks)
explains how CI produces resolved dependency inventories and advisory reports.

aiomqtt uses Eclipse Paho MQTT Python, offered under `EPL-2.0 OR BSD-3-Clause`;
this project selects the BSD-3-Clause option. Where dependencies offer
`Apache-2.0 OR BSD-2-Clause`, either stated option is available. Pathspec is an
unmodified build/development dependency under MPL-2.0. Preserve its licence and
source-availability obligations if distributing it or modifying its covered
files. Source-only gateway archives do not include dependency source code.

## Protocol research attribution

The Weber iGrill protocol implementation expresses independently implemented
protocol facts. These are the research sources and exact revisions recorded by
the project; no source code was copied or substantially adapted from them.

| Source | Reviewed revision | Recorded licence and copyright | Use |
| --- | --- | --- | --- |
| [jaydenk/igrill-remote-server](https://github.com/jaydenk/igrill-remote-server/tree/7dd1b198cdcd3ef793b9908d7c24348f27c88940) | `7dd1b198cdcd3ef793b9908d7c24348f27c88940` | MIT; 2022 Bendik Wang Andreassen and 2026 Jayden Kerr | Bluetooth lifecycle, V202 service UUID and challenge sequence. |
| [bendikwa/esphome-igrill](https://github.com/bendikwa/esphome-igrill/tree/b5edba3c87d16ff96d4aa2ee90a20a1921fb80ce) | `b5edba3c87d16ff96d4aa2ee90a20a1921fb80ce` | MIT; 2022 Bendik Wang Andreassen | UUIDs, model detection, challenge sequence, byte order and unplugged sentinel. |
| [pilot1981/weber-igrill-integration-HA](https://github.com/pilot1981/weber-igrill-integration-HA/tree/e89a7d87a541449b3593cad78ac7d93162b17ab5) | `e89a7d87a541449b3593cad78ac7d93162b17ab5` | MIT; 2016 Tore Birkeland and 2018 Bendik Wang Andreassen | Corroboration of authentication, probe and battery reads. |
| [1mckenna/esp32_iGrill](https://github.com/1mckenna/esp32_iGrill/tree/45c5f1d30e8b781f1c99640cf8088f95f5ed1719) | `45c5f1d30e8b781f1c99640cf8088f95f5ed1719` | MIT; 2021 Logan McKenna | Explicit V202 UUID and MQTT-related device behaviour. |
| [sanjay900/igrill](https://github.com/sanjay900/igrill/tree/b85cf0962b74d3a652a295c53d27b6b3cf9f39fe) | `b85cf0962b74d3a652a295c53d27b6b3cf9f39fe` | No root licence file found at the reviewed revision | Read-only corroboration of pairing and authentication. No source was incorporated because permission was unclear. |

Weber's [iGrill 2 support article](https://contact-emea.weber.com/hc/en-us/articles/4417735760403-What-are-the-differences-between-weber-connect-and-igrill-2)
and [manual, page 9](https://www.weber.com/on/demandware.static/-/Library-Sites-library-emea/default/dw323da46b/pdf/navigation/service/manuals/uk/igrill2-user-manual_en.pdf#page=9)
are the product-range references. They do not establish the unverified
below-zero wire encoding. The [adapter reference](docs/development.md#v202-protocol-and-compatibility)
states the decoder's limits and links to the sanitised physical payload fixture.
