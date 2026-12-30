# Getting Started

Use this guide to install pitblu-core on a Raspberry Pi® and register your Weber®
iGrill V202. If it is already installed, use the [User Guide](user-guide.md) for
daily checks or an [upgrade](user-guide.md#upgrade).

pitblu-core runs in the background. It passes
readings to other software; the separate
[pitblu-app](https://github.com/pitblu-project/pitblu-app) provides the application
interface. Developers should start with [Advanced Features](advanced-features.md).

## What you need

- A Raspberry Pi® with Bluetooth, reliable power and a 64-bit operating system.
  The supported installation target is Raspberry Pi® OS Trixie or Debian 13 on
  `aarch64`/`arm64`. Other Debian-like systems receive a warning; other
  architectures are rejected by the installer.
- Python 3.11, 3.12 or 3.13. The installer checks this before making changes.
- A terminal on the Pi, or an interactive SSH connection, and permission to use
  `sudo` for system changes.
- Internet access to GitHub, Debian package repositories and the Python package
  index during installation. Dependencies are not bundled for offline use.
- A Weber® iGrill V202 and suitable probes, within Bluetooth range. Only one
  thermometer can be connected to pitblu-core at a time.

The installer checks required packages and offers to install missing ones. These
are `python3`, `python3-venv`, `bluez`, `systemd`, `util-linux`, `passwd`, `git`
and `ca-certificates`.  The download below also needs `curl` and `unzip`.

**MQTT is optional and disabled initially.** It is a way to publish readings to
other software through a message broker. No broker is needed for the local API
or setup tools. If you use MQTT, provision the broker separately; the installer
does not install or configure Mosquitto.

## Download the release

These commands select v1.3.0. This version is a pre-release for Raspberry Pi®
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
optional tools do not prevent ordinary use. For network details the console
uses `iproute2` and, where available, `iw` or `iwgetid`. Restart and reboot
controls need `polkitd` and the managed service rule. On a minimal system
check these packages before installation if you need the controls.

For a **fresh test installation from current source** without a physical
thermometer, use these commands instead of the two above. The published
v1.3.0 archive does not support this option.

```bash
python3 ./pitblu-core-install check --simulate
python3 ./pitblu-core-install install --simulate
```

Both commands skip the Bluetooth controller check. The simulator warning is
expected. BlueZ and the usual system packages are still required. Follow
the same browser setup below and accept token protection. When pitblu-core starts, check
that Overview shows **Simulator · synthetic readings** before scanning. Select **Simulated iGrill
V202**. All readings are synthetic. A normal install never switches to the
simulator automatically.

The installer asks for `sudo` when needed. It creates a dedicated service account,
protected configuration and state, and a versioned Python environment. It does
not overwrite an existing installation; use **upgrade** for that.

### Browser setup

Use the current source for this option.  Run the installer in a private SSH
session from a trusted computer on your home network.  You need a modern
browser on that computer.  Raspberry Pi® OS Lite needs no desktop.

1. Keep token protection for the local API.  The API token is for
   integrations and local tools.
2. Answer **Yes** to enable HTTPS sign-in.  Enter your Pi account password
   when sudo asks.  Save the API token shown once in a password manager.
   Check the suggested private IPv4 address matches the Pi
   you connected to.  If there is no suggestion, use its home network address.
   Accept port `8443` unless it is already in use.
3. Choose an administrator username and enter a new console password twice.
   Use at least 15 characters.  Nothing appears as you type the password.
4. Answer **Yes** to enable and start pitblu-core.  Once the checks pass, open the
   **Console address** printed in the terminal on your computer.
5. pitblu-core creates its own certificate.  At the browser warning, view the
   certificate details and compare **every pair** of the SHA-256 fingerprint
   with the one in your SSH terminal.  Only allow this specific certificate
   for this address if they match.  If you cannot check it, the fingerprint
   differs or the certificate has expired, stop.  See [console recovery](user-guide.md#console-recovery).
6. Sign in with your new console username and password.  Choose **Add thermometer**.
   This opens **Thermometers**. You can leave **Advanced** until later.

Keep the Pi address stable with a router reservation where possible.  Do not
forward the console port on your router.  The separate API stays on the Pi
at `127.0.0.1:8080` by default.

## Register and connect the iGrill

For a simulator installation, check that Overview says **Simulator · synthetic readings**.  Select
**Scan for thermometers** and choose only **Simulated iGrill V202**.  All readings are
synthetic.

For a physical installation, turn on the iGrill and close competing Bluetooth
apps.  Keep the Pi away from heat and weather within Bluetooth range.
Choose **Scan for thermometers**.

Give the thermometer a name if you wish and choose **Connect**.  Check the
last reply, battery and probes.  A connected thermometer can have no probes
fitted.  Once communication is healthy, choose **Finish and check overview**.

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
