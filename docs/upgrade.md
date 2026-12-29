# Upgrade pitblu-core

Use this guide to upgrade an existing pitblu-core service on a Raspberry Pi to
[v1.3.0](https://github.com/pitblu-project/pitblu-core/releases/tag/v1.3.0), a
pre-release. If you are setting up pitblu-core for the first time, follow the
[installation guide](installation.md).

## 1. Check your current setup

Open a terminal on the Pi or connect over SSH. Run the support check with your administrator token ready.

```bash
pitblu-core-config check
```

If the check already reports version `1.3.0`, you are up to date for this guide.
Otherwise, note the version and whether the iGrill is reporting readings. If
you use a different API port, put `--port` before `check`, for example
`pitblu-core-config --port 8090 check`. If your gateway runs under a different
service name, use the [migration guide](rename-migration.md).

The service stops briefly during the upgrade. Pick a time when you can pause
temperature monitoring.

## 2. Download the new release

If `curl`, `python3` or `unzip` is missing, run `sudo apt update`, then
`sudo apt install ca-certificates curl python3 unzip`.

```bash
mkdir -p ~/pitblu-core-upgrade
cd ~/pitblu-core-upgrade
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

## 3. Run the upgrade

Run these commands from the unpacked folder as your normal user. The installer
will ask for `sudo` when needed.

```bash
python3 ./pitblu-core-install check
python3 ./pitblu-core-install upgrade
```

The installer makes a backup before switching to the new release. Note the
backup path it prints under `/var/backups/pitblu-core`. Keep that backup and
the previous release until you have checked the new version.

## 4. Check the readings

```bash
pitblu-core-config check
```

Use your existing administrator token. Check that the service is active, the
version is `1.3.0`, and the iGrill is sending fresh readings for your plugged-in
probes. If you use MQTT, check that your subscriber receives a new reading.

If something fails, check [troubleshooting](troubleshooting.md). To return to
the previous version, use the backup path printed during the upgrade and
follow the [rollback instructions](upgrade-and-rollback.md#rollback).
