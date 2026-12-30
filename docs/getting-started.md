# Getting Started

Use this guide to install pitblu-core on a Raspberry Pi and register your Weber
iGrill V202. If it is already installed, use the [User Guide](user-guide.md) for
daily checks or an [upgrade](user-guide.md#upgrade).

pitblu-core runs in the background. It passes
readings to other software; the separate
[pitblu-app](https://github.com/pitblu-project/pitblu-app) provides the application
interface. Developers should start with [Advanced Features](advanced-features.md).

## What you need

- A Raspberry Pi with Bluetooth, reliable power and a 64-bit operating system.
  The supported installation target is Raspberry Pi OS Trixie or Debian 13 on
  `aarch64`/`arm64`. Other Debian-like systems receive a warning; other
  architectures are rejected by the installer.
- Python 3.11, 3.12 or 3.13. The installer checks this before making changes.
- A terminal on the Pi, or an interactive SSH connection, and permission to use
  `sudo` for system changes.
- Internet access to GitHub, Debian package repositories and the Python package
  index during installation. Dependencies are not bundled for offline use.
- A Weber iGrill V202 and suitable probes, within Bluetooth range. Only one
  thermometer can be connected to pitblu-core at a time.

The installer checks required packages and offers to install missing ones. These
are `python3`, `python3-venv`, `bluez`, `systemd`, `util-linux`, `passwd`, `git`
and `ca-certificates`.  The download below also needs `curl` and `unzip`.

**MQTT is optional and disabled initially.** It is a way to publish readings to
other software through a message broker. No broker is needed for the local API
or setup tools. If you use MQTT, provision the broker separately; the installer
does not install or configure Mosquitto.

## Download the release

These commands select v1.3.0. This version is a pre-release for Raspberry Pi
testing. Clean installation and rollback of its published package, a continuous
24-hour four-probe soak and live MQTT outage recovery remain unverified. A
successful installation check does not establish those results.

If the download tools are missing, install them first:

```bash
sudo apt update
sudo apt install ca-certificates curl python3 unzip
```

Download the source and its checksum file. A checksum checks whether the download
matches the release asset.

```bash
mkdir -p ~/pitblu-core-setup
cd ~/pitblu-core-setup
release=https://github.com/pitblu-project/pitblu-core/releases/download/v1.3.0
curl -fLO "$release/pitblu-core-v1.3.0-source.zip"
curl -fLO "$release/SHA256SUMS"
sha256sum --check SHA256SUMS
```

Continue only when the checksum reports **OK**:

```bash
unzip pitblu-core-v1.3.0-source.zip
cd pitblu-core-1.3.0
```

## Install and start

Run these commands from the unpacked folder as your normal user:

```bash
python3 ./pitblu-core-install check
python3 ./pitblu-core-install install
```

The first command reports host, package and Bluetooth checks. Missing required
packages are offered for installation by the second command. Read each warning;
missing optional MQTT client tools do not prevent ordinary use.

For a **fresh test installation from current source** without a physical
thermometer, use these commands instead of the two above. The published
v1.3.0 archive does not support this option.

```bash
python3 ./pitblu-core-install check --simulate
python3 ./pitblu-core-install install --simulate
```

Both commands skip the Bluetooth controller check. The simulator warning is
expected. BlueZ and the usual system packages are still required. Follow
the same browser setup below and choose **TOKEN**. When Core starts, check
that Overview shows **simulated** before scanning. Select **Simulated iGrill
V202**. All readings are synthetic. A normal install never switches to the
simulator automatically.

The installer asks for `sudo` when needed. It creates a dedicated service account,
protected configuration and state, and a versioned Python environment. It does
not overwrite an existing installation; use **upgrade** for that.

### Browser setup

The published v1.3.0 archive always uses a token. For a fresh installation
from current source, keep the installer terminal private and open.

On a Pi with a desktop, open the printed setup address directly. On Raspberry
Pi OS Lite, use a trusted computer with an existing SSH connection to the Pi.
You can leave the Pi without a screen, keyboard or desktop.

1. If using SSH, open a second terminal on your computer. Copy the installer's
   SSH command. Replace `USER@PI` with your usual login and host or SSH alias.
   Include any usual key or port options before the destination. For example,
   **only if the installer shows port 49152**, use

   ```bash
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:49152:127.0.0.1:49152 USER@PI
   ```

   Check the host identity. SSH normally stays silent after connecting. Keep
   it running. If SSH fails or the port is busy, do not enter any credentials.
   Close any previous tunnel you own. If necessary, cancel the installer at
   the unanswered setup prompt and start it again for a new port and code.
2. Open the exact printed `http://127.0.0.1` address including its port in a
   modern browser. Enter the one-time code within ten minutes. After expiry
   or five failed attempts, close the tunnel and restart the setup command.
3. Choose **TOKEN** for headless access. **NONE** gives every local program
   full control. Only use it on a private Pi with local access.
4. Choose **Continue installation**. Close the tab and press Ctrl+C in the
   tunnel terminal. Return to the installer. Save the administrator token
   shown once in a password manager. The setup code cannot sign you in.

Answer **Yes** to **Enable and start pitblu-core now?** to run the service now
and after a reboot. The local API, which is how software talks to the gateway,
listens at `127.0.0.1:8080` by default. It stays on loopback.
For headless access, use the new [console tunnel](user-guide.md#local-console)
printed after the checks, then open the console address on your computer.
Post-install checks should show the service active, the installed version and a
healthy local API.

## Register and connect the iGrill

Turn on the iGrill and insert a probe. Close the Weber phone app and any other
software that might connect to it. Keep the Pi away from heat and weather while
maintaining a dependable Bluetooth signal.

With the current source, open
`http://127.0.0.1:8080/` using the configured port. Enter the administrator
token if requested. Choose **Add thermometer**, **Scan nearby**, then
**Connect** beside your iGrill. A name is optional. Check for healthy
communication, then check each probe. See [Local console](user-guide.md#local-console).
This option is unavailable in the published v1.3.0 archive.

To register from a terminal after installation, run:

```bash
pitblu-core-config igrill
```

Enter the administrator token if prompted.  Choose **Scan for and
register an iGrill**, select the matching name/model, and give it a friendly name
if wanted. Accept **Reconnect automatically?** and **Connect now?** for normal
operation. If a scan result expires, rescan and select it again.

Installation alone does not choose a thermometer. Registration and connection
are separate steps.

## Make the first useful check

```bash
pitblu-core-config check
```

Enter the token when asked. Look for:

- **Service** active, a healthy **Local API** and runtime version `1.3.0`.
- The iGrill in **connected** or **polling** state.
- Recent successful **Communication** with the thermometer.
- A fresh probe-response count and a fresh battery level.

The count includes valid replies from empty probe sockets. It does not tell you
how many probes are inserted or show temperatures. To check probe presence and
compare actual temperatures with the iGrill display, use a connected application or the
[authenticated probe endpoint](advanced-features.md). Confirm that the readings
are physical and fresh before relying on them. A healthy service or solid
Bluetooth light alone does not prove that temperatures are arriving.

For help, see [troubleshooting](user-guide.md#troubleshooting). For settings,
daily checks, backup and recovery, continue with the [User Guide](user-guide.md).
