# MIAB-MCP

MIAB-MCP is a self-hosted add-on for Mail-in-a-Box that connects personal mailboxes to MCP clients over HTTPS. Users choose which folders and tools each OAuth connection can access in Roundcube and can revoke access at any time.

## Get started

The reference deployment is Mail-in-a-Box v78 on Ubuntu 22.04.5 LTS with Roundcube 1.6.20 and Dovecot 2.3.16. Use the installer on the Mail-in-a-Box server, then open **Settings → MCP access** in Roundcube.

- [Install and uninstall in English](INSTALL.md) or [auf Deutsch installieren und deinstallieren](INSTALL.de.md).
- [Upgrade an existing installation](OAUTH.md#upgrade).

## What clients can do

- List folders, search across approved folders and read messages without changing their read status.
- Extract text from PDF and plain-text attachments on demand.
- With separate permissions, move messages, change read status, create folders, save drafts or send new messages and replies after reviewing a preview.

## Documentation and support

- [Architecture, data handling and compatibility](docs/architecture.md) and [example configuration](examples/config.example.json).
- [MCP tool reference](docs/mcp-tools.md) and [language selection and catalogs](docs/i18n.md).
- [Release notes](RELEASE_NOTES.md).
- Use GitHub Issues for ordinary bugs and questions. See [contribution guidelines](CONTRIBUTING.md) and [security reporting](SECURITY.md).

## License

The original MIAB-MCP code and documentation are dedicated to the public domain under [CC0 1.0 Universal](LICENSE). Third-party dependencies retain their respective licenses.
