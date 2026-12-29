# Install pitblu-core for the first time

Use this guide on a Pi running 64-bit Raspberry Pi OS (Trixie) or 64-bit
Debian 13. Open a terminal on the Pi or connect over SSH. These steps install
[pitblu-core v1.3.0](https://github.com/pitblu-project/pitblu-core/releases/tag/v1.3.0),
a pre-release.

## Upgrade an existing installation

If pitblu-core is already installed, follow the [upgrade guide](upgrade.md).
If your gateway runs under a different service name, see the
[migration guide](rename-migration.md).

## 1. Download the release

If `curl`, `python3` or `unzip` is missing, run `sudo apt update`, then
`sudo apt install ca-certificates curl python3 unzip`.

```bash
mkdir -p ~/pitblu-core-setup
cd ~/pitblu-core-setup
release=https://github.com/pitblu-project/pitblu-core/releases/download/v1.3.0
curl -fLO "$release/pitblu-core-v1.3.0-source.zip"
curl -fLO "$release/SHA256SUMS"
sha256sum --check SHA256SUMS
```

When the checksum reports **OK**, unpack the release.

```bash
unzip pitblu-core-v1.3.0-source.zip
cd pitblu-core-1.3.0
```

## 2. Run the installer

Run both commands from the unpacked folder as your normal user. The installer
will ask for `sudo` when needed.

```bash
python3 ./pitblu-core-install check
python3 ./pitblu-core-install install
```

The check reports whether the Pi and its Bluetooth adapter are ready. If the
installer offers to add missing packages, accept and let it finish.

The administrator token appears once. Save it in your password manager. Answer
**Yes** when asked to enable and start pitblu-core so it runs now and after
a reboot. The gateway uses `127.0.0.1:8080` by default.

## 3. Connect the iGrill

Turn on the iGrill near the Pi and plug in a probe. Choose **Set up iGrill** in
the setup menu. If you skipped the menu, open the iGrill setup with this command.

```bash
pitblu-core-config igrill
```

Enter your administrator token at the prompt. Select the iGrill from the scan,
register it and connect. Then check that the readings are coming through.

```bash
pitblu-core-config check
```

Look for an active service, version `1.3.0`, a connected iGrill and fresh
readings for the probes you plugged in. Compare those readings with the iGrill
display. If a check fails, see [troubleshooting](troubleshooting.md).

See the [terminal tool guide](terminal-tools.md) for other settings, including
MQTT and using a different API port.
