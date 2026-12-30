# User Guide

Use this guide after [Getting Started](getting-started.md). Run the commands on
the Raspberry Pi®, in a terminal or interactive SSH session. For application
development, API access and integration settings, see
[Advanced Features](advanced-features.md).

## Local console

Open the HTTPS address from [browser setup](getting-started.md#browser-setup)
and sign in with your console username and password.  Choose **Sign out** when
finished.  Reloading clears your browser's session key.  Sign in again after
30 minutes or a service restart.  Only the four most recent sessions can
remain active.

### Overview

Check **Simulator · synthetic readings** or **Physical thermometer mode**
before using the readings. **Test connection** refreshes the gateway and
network details. The gateway shows the IPv4 default route, its interface
and router, and the Wi-Fi name where available. A router may ignore ping.
Unknown reachability does not establish an outage. Check **Advanced** for IPv6.

Read the Bluetooth power state, link, last successful reply, probes and battery
separately. A powered adapter need not be connected. A thermometer can reply
with no probes fitted. A stale or missing result is not a current measurement.

Each **Control** action requires your current console password and confirmation.

- **Reconnect to Weber® iGrill** retries the selected registration. Check the
  operation result and then the last reply. In simulator mode this uses the
  simulated thermometer.
- **Enable Bluetooth On RaspberryPi®** switches on an available, unblocked
  adapter in physical mode. It cannot remove a radio block.
- **Restart pitblu-core services** interrupts the gateway and applies **all**
  pending changes. Check saved settings first.
- **Reboot Raspberry Pi®** interrupts **every service on the computer**.
  Save your work and check that other users can disconnect first.

For a restart or reboot, leave the tab open. Sign in again when prompted.
Verification needs a healthy service with a new invocation and, for a reboot,
a new boot identifier. A service restart must leave the boot identifier
unchanged. If verification times out after two minutes, check the gateway
before retrying. Reloading the tab loses the check. These system actions
need the managed service and local authorisation. If unavailable, use the
[local checks](#check-everyday-operation) and [troubleshooting](#troubleshooting).

### Thermometers

Choose **Scan for thermometers**, select the right device by its identifier
and optionally name the thermometer. Choose **Connect**. Only one connection
can be active. Disconnect before scanning or switching. Rescan if a choice
expires. When communication is healthy, choose **Finish and check overview**.

Compare running and saved scan, probe and battery intervals. Choose **Save
changes**, then restart pitblu-core to apply them. If someone else has saved
changes, reload and check the current values before editing again.

### Advanced

Confirm a switch to save it. Compare **Running** and **Saved**, then use
**Restart pitblu-core services** on **Overview** to apply changes. A service
environment override can prevent editing.

- **MQTT** controls publication independently of the API. Check the broker
  and TLS setting before enabling it. Use `pitblu-core-config mqtt` to change
  broker settings while the API is enabled. Check the broker state afterwards.
- **API access** controls REST and server-sent events, including local tools.
  Disabling it leaves the authenticated HTTPS console and `/health` available.
  To use the tools again, turn access on here and restart. **Test event stream**
  opens and closes a subscription when enabled. This checks access only.
- **Simulator mode** uses synthetic temperatures and battery readings.
  Integrations can receive this data. Turning it off requires powered,
  unblocked Bluetooth. Check that a real thermometer is available and free
  to connect first. Each mode retains its own registrations. The development
  gateway `pitblu-dev` is restricted to simulation.
- **Change administrator password** requires the current password. Enter a
  different password of 15 to 128 characters twice. Confirm, then sign in
  again. All console sessions end. For a lost password use
  [console recovery](#console-recovery).
- **Generate / rotate API token** appears only in TOKEN mode. Enter your
  current console password and confirm. The old token stops working for new
  requests immediately. Save the new token privately before choosing **Close
  and clear**. Update all clients and reconnect existing streams. If you
  lose the new token, rotate it again. NONE stays local and needs no token.

For backups and recovery see [Restore or rebuild](#restore-or-rebuild).

## Check everyday operation

Turn on the Pi and iGrill, insert the probes you need, and close competing phone
apps. Keep the Pi powered and in Bluetooth range. Then run:

```bash
pitblu-core-config check
```

Enter the administrator token if prompted.  The report checks the
service, local API, registered thermometer, communication, fresh probe-response count,
battery and optional MQTT connection. Run it again for an updated snapshot;
printed results do not update themselves. The count includes valid replies from
empty sockets. It does not confirm probe presence, print temperatures or identify
their physical/simulated source. Check those through your consuming
application or the [API](advanced-features.md).

Read the text beside **PASS**, **WARN** and **FAIL**. A warning can be expected,
such as no registered thermometer before setup or no reading from an unused
probe. Disabled MQTT is supported. A failure means a required check failed;
start with [troubleshooting](#troubleshooting).

These are four separate checks:

| Check | What it tells you |
| --- | --- |
| Service and API health | The gateway software is running and can answer a request. |
| Bluetooth connection | A wireless connection exists or is being established. |
| Thermometer communication | The iGrill has answered a recognised exchange recently. This is its communication heartbeat. |
| Fresh probe readings | Recent measurements exist for the probes you intend to use. |

A healthy heartbeat is possible with no probes inserted. A connected device can
stop answering. An old displayed temperature is not evidence that the
temperature has stayed the same. Check the iGrill directly if readings stop.
pitblu-core has no cooking targets, alarms or temperature-history storage. Keep
independent temperature and food-safety checks.

After use, the Pi can stay running. Turning off the iGrill makes missing readings
expected. With automatic reconnection enabled, the gateway keeps trying to find
it. A deliberate **Disconnect** stops recovery until you choose **Connect**
again. Shut down the Pi properly before removing its power.

## Use the configuration tools

Open the menu with `pitblu-core-config`, or run a focused command:

| Command | Purpose |
| --- | --- |
| `pitblu-core-config check` | Run the support report. `doctor` is an alias. |
| `pitblu-core-config show` | Show effective settings and where each came from; secrets are not displayed. |
| `pitblu-core-config igrill` | Scan, register, connect, disconnect, rename or change automatic reconnection. |
| `pitblu-core-config igrill reconnect` | Force an immediate reconnect for a registered thermometer. |
| `pitblu-core-config mqtt` | Configure optional MQTT publishing. |
| `pitblu-core-config api` | Configure the listening address, port and allowed browser origins. |
| `pitblu-core-config restart` | Confirm a service restart and check local API health. |

The tool uses `127.0.0.1` or, with `--ipv6`, `::1`.  It does not accept a
remote host or token on the command line. Tokens and MQTT passwords use hidden
terminal prompts. To use a different API port, put the option **before** the
subcommand:

```bash
pitblu-core-config --port 8090 check
```

Saved application settings and MQTT password changes need a service restart.
The tool offers one; declining leaves the settings saved for the next start.
Restarting briefly interrupts monitoring. After changing the port, use the new
port for subsequent commands. If you continue in an already open menu, exit and
reopen it with the new port.

### Manage the thermometer

Run `pitblu-core-config igrill` and choose the registered device. **Connect**
requests a connection; **Disconnect** cancels automatic recovery. **Change
automatic reconnection** controls recovery after a lost connection.

If normal recovery is taking too long, check power, range and competing apps
first. **Force reconnect now**, or the command below, bypasses the usual retry
delay:

```bash
pitblu-core-config igrill reconnect
```

You may append a registered `device-id` when selecting between registrations.
This is the service's identifier, not a Bluetooth address. The command waits for
the operation to finish and checks recent communication afterwards. A completed
operation still needs fresh probe readings before you rely on temperatures.
Only one thermometer can own the adapter at a time.

### Set up optional MQTT

MQTT sends readings to subscribers through a broker. Provision the broker and
subscriber separately, then run:

```bash
pitblu-core-config mqtt
```

Enable MQTT and enter the broker host, port, TLS choice, username and base topic.
Use a dedicated publisher identity with permission for the selected topic tree.
Disable anonymous broker access. Use TLS and appropriate network protection when
traffic leaves a trusted host. Enter the password at the hidden prompt; it is
write-only and cannot be read back. The supported delivery setting, QoS, is fixed
at `1`.

After a restart, the tool reports whether MQTT is connected. Verify that your
subscriber receives a **new** reading as well. A saved password proves storage,
and a broker connection proves connectivity; neither proves successful
end-to-end delivery. Topic formats, retained messages and subscriber checks are
in [Advanced Features](advanced-features.md).

### Allow application access

The default API address, `127.0.0.1:8080`, is available only on the Pi. Run
`pitblu-core-config api` to change the port or allow network listening. Network
listening requires a second confirmation and keeps token authentication enabled.

Protect network access with host and network controls. There is no built-in
HTTPS; never expose the HTTP API directly to the internet. Keep the administrator
token in a trusted backend rather than browser code. Allowed browser origins
control which websites may call the API; an empty list disables cross-origin
browser access. See the [security policy](../SECURITY.md) and
[integration guidance](advanced-features.md) before opening access.

## Troubleshooting

Start with `pitblu-core-config check`. It reports safely without displaying
credentials or Bluetooth addresses.

| Symptom | Next step |
| --- | --- |
| Connection refused | Check the service and configured port. `127.0.0.1` means the computer running the command; run the tool on the Pi. |
| Authentication failure or HTTP `401` | Use the administrator token, not the MQTT password. A rotated token replaces the previous one. |
| No registered thermometer | Run `pitblu-core-config igrill` to scan and register it. |
| Scan result expired | Rescan and select a new result. Never guess a Bluetooth address. |
| `connecting`, `initialising` or `backoff` | Allow recovery time, then check iGrill power, battery, range and competing apps. |
| `disconnected` after choosing Disconnect | Choose Connect; deliberate disconnection suppresses recovery. |
| Connected, but communication is stale | The wireless link is not proof that the thermometer is answering. Allow recovery, then consider force reconnect. |
| Healthy communication, but no temperatures in the client | Check probe presence and the iGrill display. Communication and fresh responses can occur with empty sockets. |
| MQTT warning or readiness HTTP `503` | If MQTT is enabled, check the broker, credentials and network access. API health alone does not verify MQTT. |
| Saved settings do not take effect | Restart outside active monitoring, then use `show` to check effective values and their sources. |
| Test or simulated readings in a client | Check `simulation.enabled` using `show`. Use physical mode and restart before relying on readings; see advanced configuration. |
| An integration misses updates after reconnecting | Refetch current API state. SSE has no replay; retained MQTT messages can be old. |

If the guided report is not enough, inspect service status and recent logs locally:

```bash
systemctl status pitblu-core --no-pager
sudo journalctl -u pitblu-core -n 50 --no-pager
```

Review logs before sharing them. Report the version, time of failure, safe
`errorCode`, `failureStage` and `failureDetail` if present, and whether readings
were physical or simulated. Include what the iGrill display showed. Never share
tokens, passwords, private addresses, databases, backups or unreviewed settings.

Do not run `pitblu-ble-proof`, `pitblu-v202-check` or another API process against
the same thermometer while the service owns it. Avoid resetting Bluetooth,
removing pairing, deleting state or repeatedly restarting as a first response.
If the service reaches its restart limit, diagnose and fix the cause before
resetting the limit.  For a lost token, follow [administrator recovery](#administrator-access).
Never delete the database to reset authentication.

## Console recovery

To check the address and certificate fingerprint from a private SSH terminal, run

```bash
sudo /opt/pitblu-core/current/venv/bin/python -I -m pitblu_core.first_run show
```

If the page does not open, check the Pi still has that address, the service
is running and your computer can reach the same private network.  A guest
network may isolate devices.  Check the clock on both machines.  Never ignore
an unexpected certificate change.

An upgrade keeps the existing credentials and listener settings.  If HTTPS
is off, you can choose to enable it.  Press Enter to leave it off.
Without a configured HTTPS console, the current source retains the local console on the numeric loopback API address using
the existing TOKEN or NONE mode.  Never forward that listener.

To enable HTTPS after upgrading, finish an interrupted console setup, replace
a forgotten password, renew the one-year certificate or change the address,
[back up](#back-up) and choose a time when pitblu-core can be stopped.  Use these
commands one at a time in your SSH terminal.

```bash
sudo systemctl stop pitblu-core
sudo /opt/pitblu-core/current/venv/bin/python -I -m pitblu_core.first_run
sudo systemctl start pitblu-core
sudo /opt/pitblu-core/current/venv/bin/python -I -m pitblu_core.first_run check
```

Confirm replacement only if intended.  Enter the Pi's private IPv4 address,
a free port, username and new password.  Check the new fingerprint before
signing in.  If setup fails, the previous credentials remain until the new
file is saved.  Start pitblu-core again and check the service.  On a fresh installation
that has never started, use `sudo systemctl enable --now pitblu-core` in place
of the start command to enable it at boot.

The console uses OpenSSL and the protected file `/etc/pitblu-core/console.json`.
The file contains a private key and a password verifier.  Keep backups private.
A browser password change stores a replacement verifier in the protected
state database. Restoring earlier state or returning to older software may
restore a previous password. Verify access after recovery and replace the
account locally if in doubt. An older release
without HTTPS support cannot serve the console.  Changing the console account
leaves the API token, MQTT credentials and registrations intact.

## Administrator access

These settings apply to the API.  Changing API mode never removes the
password requirement on the HTTPS console.

The following options require the newer source.  The published v1.3.0 managed
service requires a token.  Upgrade with the existing token before changing mode.

**Before upgrading a custom installation**, back up the configuration and
check your current token.  If the YAML contains `mode: disabled`, change it
to `mode: token` before upgrading.  Remove obsolete environment overrides.
The service rejects `disabled` even if another setting forces token mode.
It never converts `disabled` to `none`.

1. [Back up](#back-up).  Run `pitblu-core-config show` and check the bind address
   and port.  Before switching to local access, use `pitblu-core-config api` to
   turn off network listening.  Saved settings override YAML for the listener.
2. Stop the service with `sudo systemctl stop pitblu-core`.  Use
   `sudoedit /etc/pitblu-core/config.yaml` and edit the existing sections.
   Keep other settings.  Use these settings for token protection.

```yaml
server:
  bind: 127.0.0.1
  port: 8080
auth:
  mode: token
```

3. For local access without a token, replace `mode: token` with `mode: none`.
   Only `127.0.0.1` and `"::1"` work.  Every local user and program can now
   administer the gateway.  Never forward the port.  No token is created or
   removed.  Check `/etc/pitblu-core/environment` for conflicting overrides.
   `PITBLU_AUTH__MODE=token` forces token mode.  Other environment modes fail.
4. To restore protection, set `mode: token`.  Reuse your previous token.  If
   you never had one, run the following in a private terminal while stopped.
   Bootstrap leaves existing credentials unchanged.  For a lost token only,
   substitute `recover` for `bootstrap` to replace it and update all clients.

```bash
sudo -u pitblu-core /opt/pitblu-core/current/venv/bin/pitblu-state bootstrap /var/lib/pitblu-core/state.sqlite3
```

5. Save any new token securely.  Run `sudo systemctl restart pitblu-core`,
   then `pitblu-core-config check`.  Look for **TOKEN** or **NONE**.  For IPv6
   use `pitblu-core-config --ipv6 check`.  A failed start or 401 never selects
   local access.  Check the file, overrides and credentials before retrying.
   A 403 in local mode means the client, Host or browser headers were refused.

For unattended fresh installation from reviewed source, `sudo bash deploy/manage.sh install`
defaults to token mode.  Without a terminal on standard output, the installer
writes the token once to `/root/pitblu-core-initial-token` with owner-only access.
Move it to a password manager and remove the file before taking a system image.
To skip token creation, run `sudo bash deploy/manage.sh install none` instead.  Start with
`sudo systemctl enable --now pitblu-core`.  Upgrade preserves the selected mode.
For rollback, restore the matching pre-upgrade backup, including YAML and state.
Older binaries reject `none`.  Never point them at the newer configuration.

## Managed files

The standard installer uses these locations. Use the configuration tool for
routine changes; the paths are useful when backing up or arranging recovery.

| Location | Contents |
| --- | --- |
| `/opt/pitblu-core/current` | Link to the selected release, including its Python environment and `manage.sh`. |
| `/opt/pitblu-core/releases` | Installed releases; keep those referenced by backups. |
| `/etc/pitblu-core/config.yaml` | Startup settings. |
| `/etc/pitblu-core/environment` | Startup environment overrides, read by systemd. |
| `/var/lib/pitblu-core/state.sqlite3` | Protected registrations, token hash, saved settings and integration secrets. |
| `/etc/systemd/system/pitblu-core.service` | Service definition. |
| `/var/backups/pitblu-core` | Protected application backups. |

Except for administrator mode, saved API settings take priority over startup YAML and environment values.  Do
not edit or copy the live database by hand; use the supported backup command.

## Back up

Back up before maintenance and keep a protected copy on another device. Source
code in GitHub does not contain your registrations, token hash, MQTT password,
broker settings or operating-system configuration.

```bash
sudo bash /opt/pitblu-core/current/manage.sh backup
```

The command prints a new directory under `/var/backups/pitblu-core`. It contains
a consistent SQLite database snapshot, configuration, the service unit and the
selected release path. It is root-only and contains secrets. Avoid changing
configuration while the backup runs. Do not upload it to GitHub or attach it to
a support request.

Keep the referenced release directory and its source archive. The backup records
the release path; it does not copy the release's Python environment. Old releases
and backups are retained without automatic clean-up.

## Upgrade

Schedule downtime outside a cook. This procedure applies to the managed
`pitblu-core` service and its standard paths. If an older installation uses a
different service or directory name, use [controlled recovery](#restore-or-rebuild)
instead of upgrading across identities.

1. If API access is off, use Overview for steps 1 and 5. Otherwise run
   `pitblu-core-config check`. Note the current version, communication and
   fresh probe-response count. Keep the administrator token available.
2. [Download and verify the release](getting-started.md#download-the-release).
   Use a new setup directory if the previous download already exists. From the
   unpacked source folder, run:

   ```bash
   python3 ./pitblu-core-install check
   python3 ./pitblu-core-install upgrade
   ```

   For a simulator installation from current source, use `check --simulate`
   for the first command. Run `upgrade` without options. The guided installer
   checks the protected configuration before stopping pitblu-core and verifies
   the adapter again before switching releases. If the settings cannot be
   read or physical Bluetooth is unavailable, correct the problem locally.

3. Note the protected backup path printed by the installer. Keep it and the old
   release until verification is complete.
4. If HTTPS is configured, the installer checks the console and prints the
   address and certificate fingerprint.  Verify the fingerprint before
   signing in.  If HTTPS is off, choose **Yes** to [set up browser access](getting-started.md#browser-setup)
   and restart pitblu-core once more.  Press Enter to skip this.  The API mode and
   adapter stay unchanged.  The terminal menu is available separately with
   `pitblu-core-config`.
5. Run `pitblu-core-config check` using the existing token and the configured
   port. Confirm the expected version, active service, recent communication,
   fresh probe-response count and battery. Check probe presence and physical temperatures against the
   iGrill through your client. If using MQTT, verify a new subscriber reading.

The installer builds the new environment before stopping the service. It then
backs up state and configuration, selects the new release and starts the service.
It preserves credentials and registrations. A failure after backup leaves the
service stopped rather than silently starting old code against changed state.
A later startup failure still needs inspection and explicit rollback. A
successful `systemctl start` alone does not verify readings.

For an administrator who needs the low-level equivalent, run
`sudo bash deploy/manage.sh upgrade` from the verified source folder. The guided
installer remains the usual path. Do not use a retained installed launcher as a
substitute for new reviewed source.

## Roll back

Rollback restores the state and application selected by a protected backup on
the **same Pi**. It interrupts monitoring and replaces later settings,
registrations and secret changes with the saved snapshot. The older token hash
is restored, so have the token that was valid when the backup was made.

Use the exact backup path printed before the upgrade. Replace the placeholder:

```bash
sudo bash /opt/pitblu-core/current/manage.sh rollback /var/backups/pitblu-core/backup-REPLACE_ME
```

The command validates the target release, stops the service, makes a safety
backup of the current state, checks the saved database and restores the selected
database, managed configuration files, service unit and release selection. It
starts the restored service. The safety backup retains the state from before
rollback. Additional administrator-created configuration files are left alone.

Run the support check again, then verify authentication and fresh physical
readings. Keep both backups until the result is satisfactory. Do not rename or
remove releases referenced by backups.

## Restore or rebuild

Before replacing or erasing storage, keep a verified full-card image and
protected application and broker backups elsewhere. Store credentials privately.
The repository does not back up broker passwords/ACLs, SSH setup or your Pi's
network configuration. A broker ACL is its list of permissions for each user.

For a fresh installation, use [Getting Started](getting-started.md), save the new
token and register the thermometer again. For a full image restoration, restore
the protected image using your normal Pi recovery process and check the service,
authentication, clock, thermometer and optional MQTT delivery before use.

The application backup tool supports same-host rollback, not automatic recovery
onto a replacement Pi. Restoring application state to another host or moving from
a differently named service needs an administrator to inventory the actual unit,
release paths, configuration, database and broker permissions first. Keep a
verified original backup, recreate the service account and required absolute
release paths, and preserve restrictive file ownership and permissions.

Stop the original gateway before starting a replacement. Never run two instances
against the same thermometer or database. Review startup variables and saved
overrides, and coordinate any MQTT topic or credential changes with subscribers.
Old retained availability messages must not be mistaken for a live publisher.
Verify the original token, fresh physical readings, subscriber delivery, restart
recovery and a new backup. If recovery fails, stop the replacement before
returning to the original deployment.

## Uninstall and restore the service

To disable the managed service while preserving its data:

```bash
sudo bash /opt/pitblu-core/current/manage.sh uninstall
```

This stops and disables the service, moves its unit to
`/opt/pitblu-core/pitblu-core.service.disabled.TIMESTAMP`, and removes the
configuration launcher. The account, releases, configuration, state and backups
remain. There is no data-purge command. The installation launcher is retained
for host checks and recovery guidance; reinstalling still requires reviewed
source and an explicit recovery decision.

To restore this preserved installation, identify the saved unit and use its
exact name in place of `TIMESTAMP`:

```bash
sudo install -o root -g root -m 0644 /opt/pitblu-core/pitblu-core.service.disabled.TIMESTAMP /etc/systemd/system/pitblu-core.service
sudo ln -s /opt/pitblu-core/current/venv/bin/pitblu-core-config /usr/local/bin/pitblu-core-config
sudo systemctl daemon-reload
sudo systemctl enable --now pitblu-core.service
pitblu-core-config check
```

The link command should create the absent launcher; if a path already exists,
inspect it rather than overwriting it. Verify authentication and fresh readings
as after an upgrade. If an installation or recovery stops part-way through,
inspect the retained paths before retrying. Do not recursively delete production
directories to make the installer proceed.
