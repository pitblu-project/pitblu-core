# pitblu-core

pitblu-core connects a Raspberry Pi to a Weber iGrill V202 thermometer. It runs
in the background and gives other software access to current probe readings,
battery level and connection controls through REST, live SSE events and optional
MQTT publishing.

Use it when you need a local thermometer gateway. It has no cooking
workflow, alarms or temperature-history database. Those features belong in a
separate application, such as [pitblu-app](https://github.com/pitblu-project/pitblu-app).
Only one thermometer can be connected at a time.

**Administrator access uses a token by default.**  The current source also
offers [local access without a token](docs/user-guide.md#administrator-access)
on a trusted Pi.  Every local user and program then has administrator access.
The published v1.3.0 installer still requires a token.

Fresh guided installation from source needs a browser on the Pi for the
one-time access choice. The current source includes a [local administration console](docs/user-guide.md#local-console)
at `http://127.0.0.1:8080/` on the Pi by default. The published v1.3.0
archive does not include the console.

## Start here

| Your task | Guide |
| --- | --- |
| Install on a Raspberry Pi and connect an iGrill | [Getting Started](docs/getting-started.md) |
| Check readings, change settings, troubleshoot or recover an installation | [User Guide](docs/user-guide.md) |
| Build a client or use REST, SSE, MQTT and advanced settings | [Advanced Features](docs/advanced-features.md) |
| Maintain the software or add a device adapter | [Development](docs/development.md) and [Contributing](CONTRIBUTING.md) |

The current source declares v1.3.0. Its [GitHub release](https://github.com/pitblu-project/pitblu-core/releases/tag/v1.3.0)
is a pre-release with [physical validation still required](docs/development.md#physical-validation-still-required).
A healthy service, a Bluetooth connection, recent thermometer communication and
fresh probe temperatures are separate facts. Check the physical readings before
relying on them; this gateway is not a safety alarm.

The standalone [pitblu-project/pitblu-core repository](https://github.com/pitblu-project/pitblu-core)
is the source of truth. Run source commands from its root. The guides live in
this repository and are not included in the Python package.

Read the [security policy](SECURITY.md) before allowing network access or sharing
diagnostics. The project uses the [MIT licence](LICENSE); see the
[third-party notices](THIRD_PARTY_NOTICES.md) for dependency obligations and
protocol research attribution.
