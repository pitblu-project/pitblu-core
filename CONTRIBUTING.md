# Contributing

Use Python 3.11 through 3.13 and write user-facing text in British English.
Read the [development guide](docs/development.md) for the architecture, adapter
rules and required checks. Public behaviour belongs in
[Advanced Features](docs/advanced-features.md); update it alongside code changes.

## Documentation policy

Keep one current installation path and one integration reference. Each page must
help someone understand, install, use, integrate with, troubleshoot, secure or
maintain the software. Merge useful information before deleting a page. Use Git
history, tags and GitHub releases for completed plans, test transcripts and release
history; do not add repository archives or duplicate the roadmap.

Check claims, commands, defaults, examples and links against the implementation.
Keep ordinary user guidance short and explain necessary technical terms. State
limitations and outstanding physical checks plainly. A simulator result or a test
of an earlier build does not establish that a published package passed on hardware.

Never commit credentials, Bluetooth addresses, private network details, databases,
backups or generated dependency inventories. Preserve the
[licence](LICENSE), [third-party notices](THIRD_PARTY_NOTICES.md) and
[security-reporting information](SECURITY.md).
