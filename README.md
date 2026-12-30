# pitblu-core

pitblu-core connects a Raspberry Pi® to a Weber® iGrill V202 thermometer. It runs
in the background and gives other software access to current probe readings,
battery level and connection controls through REST, live SSE events and optional
MQTT publishing.

It has no cooking workflow, alarms or temperature-history database. Those features belong in a
separate application, such as [pitblu-app](https://github.com/pitblu-project/pitblu-app).

**Install over SSH and open [pitblu-core in your browser](docs/getting-started.md#browser-setup).**
With the current source, you can enable HTTPS on a private address and choose
a console username and password.  A headless Pi needs no desktop.  The
published v1.3.0 archive does not include the console.

The API uses a separate token by default.  [Local access without a token](docs/user-guide.md#administrator-access)
gives every program on the Pi administrator access to the loopback API.
The network console always requires a password. See the [User Guide](docs/user-guide.md#local-console) for Overview, Thermometers and Advanced.

## Start here

| Your task | Guide |
| --- | --- |
| Install on a Raspberry Pi® and connect an iGrill | [Getting Started](docs/getting-started.md) |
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
