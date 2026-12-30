# Security policy

## Supported deployment

pitblu-core is intended for loopback or an explicitly trusted
LAN. Do not expose HTTP or the MQTT broker directly to the internet. There is
no built-in HTTPS, end-user account system or safety alarm. Use host and network
controls; API rate and body limits do not cover every resource or failure mode.

The administrator token grants full control. Keep it in a password manager or
trusted backend. The database and backups contain protected device identity and
may contain MQTT credentials; handle them as secrets.

## Local access without a token

Set `auth.mode` to `none` only on a dedicated, trusted Pi.  Every process with
loopback access can control devices, change settings and replace integration
secrets.  A local proxy or tunnel could extend that access to others.  Never
forward this listener.  Keep token mode for shared hosts and remote clients.
Browser and Host checks are additional safeguards.  They cannot authenticate
local software.  MQTT still needs its own broker permissions and TLS policy.

## Browser administration

Enable the HTTPS console only on a trusted private network.  Follow
[browser setup](docs/getting-started.md#browser-setup) to verify the certificate
over trusted SSH before entering credentials.  Do not expose it on the internet,
through a proxy or via router port forwarding.  A private IP address alone
does not establish trust.

The console uses TLS 1.2 or later, a one-year self-signed certificate and
a separate salted scrypt password verifier.  The privileged setup tool
replaces the protected account file atomically.  Login allows a burst of
five attempts and replenishes one every 12 seconds.  Only one password hash
runs at a time.  Session keys stay in memory, are bound to the peer address
and expire after 30 minutes.  Signing out revokes the session.  Reloading
discards the browser copy.  A restart ends all sessions.

The HTTPS listener checks Host, Origin, request method, Fetch Metadata and
a restricted list of paths.  It accepts no API bearer token and sets no
cookies.  The loopback API and its credential policy are independent.
Without an HTTPS account, local browser access retains the API mode.
Use [local recovery](docs/user-guide.md#console-recovery) for a lost password
or certificate change.  Protect backups as carefully as the live account.

Changing a password in the console terminates all sessions. The protected
state database holds the replacement salted verifier for the current
installation account. Privileged local recovery creates a new account
identity. Restoring state or rolling back software may restore earlier
credentials. Review access and rotate credentials after recovery.

The native installer installs a polkit rule where supported. It matches the
pitblu-core service account and system unit. It permits only restarting
that unit and requesting an ordinary reboot through logind. It does not
override inhibitors or authorise other units. Do not grant sudo or broaden
system bus permissions to fix a denied action. Bluetooth power uses the
existing Bluetooth group and never removes a radio block.

## Operating limits

- The bearer-token holder is an administrator. Keep the token server-side in
  browser integrations. Token rotation invalidates future requests but does
  not close an already-admitted [SSE stream](docs/advanced-features.md#sse-subscription-and-recovery); close existing
  streams when rotating it. Only `/health` is unconditionally public when
  authentication is enabled.
- The guided configuration client connects directly to IPv4 or IPv6 loopback with
  environment proxies disabled. It rejects redirects before forwarding any request.
- Treat Bluetooth advertisements and client input as untrusted. A powered
  controller, healthy process or successful readiness check does not prove
  fresh physical readings. Check device heartbeat, freshness and probe source
  before relying on telemetry. The gateway is not a safety alarm.
- Retained [MQTT](docs/advanced-features.md#mqtt-setup-and-subscriber-contract) values can outlive a device registration, and
  SSE has no replay. Reconcile with authenticated REST after a
  gap; check timestamps, availability and session identity when consuming
  telemetry. Last Will timestamps reflect when the message was prepared.
- Configuration changes require a service restart. Avoid restarts and upgrades
  during an active cook. The installer executes trusted source and package
  builds as root; use reviewed release source, not arbitrary archives or
  user-supplied backup paths. Backups support controlled rollback on the same
  host, not automatic disaster recovery.
- Keep the Pi and its dependencies patched. Process supervision, rate limits
  and physical testing do not guarantee continuous readings; use an
  independent thermometer where safety matters.

## Reporting

Report suspected security problems privately to the repository maintainer through
an existing private project channel. Provide the affected version, a sanitised
reproduction and expected versus actual behaviour. Do not post credentials,
private addresses or database backups in public issues.

Review the current [CI dependency audits](https://github.com/pitblu-project/pitblu-core/actions/workflows/ci.yml)
and [dependency declarations](pyproject.toml) when assessing an installation.
The [development guide](docs/development.md#dependency-and-distribution-checks)
explains their scope. Software checks do not establish complete physical
acceptance; [outstanding checks](docs/development.md#physical-validation-still-required)
remain unverified.
