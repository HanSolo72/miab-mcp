# MIAB-MCP release notes

## 1.0.1

- The service clears a saved mailbox password when the last active connection is revoked or expires. Mailbox setup without an approved connection expires after 24 hours. Updating the password during initial setup restarts that period. Set up MCP access again in Roundcube to approve a new connection after cleanup.
- The additive SQLite migration starts the initial 24-hour period for existing mailboxes without a recorded approval. Active connections retain their mailbox access and permissions.
- Roundcube explains password storage, administrator credentials and the risk of granting both read and send access. The uninstaller warns that recovery backups can include both the encrypted database and its decryption key.
- Operators can verify and remove plaintext account entries with `scrub-legacy-accounts`. Both systemd services have additional hardening. The repository includes Python and Node CI checks.

[Upgrade and rollback guide](OAUTH.md#upgrade) · [Security policy](SECURITY.md)

## 1.0.0

MIAB-MCP is an independent, self-hosted Mail-in-a-Box add-on for mailbox access through MCP. Roundcube users enroll their own mailbox and control which folders and tools each OAuth connection can access.

- List folders, search messages across approved folders and read messages without changing their read status. Extract text from PDF and plain-text attachments.
- Grant separate permissions to move messages, change their read status, create folders, save drafts and submit new messages or replies. Direct sending uses an explicit preview and confirmation and reports SMTP acceptance separately from the Sent copy.
- Manage OAuth connections, permission changes and revocation in Roundcube. Roundcube and the MCP service support 26 language variants, including Brazilian and European Portuguese. See [language selection and catalogs](docs/i18n.md).
- Install and remove the integration from GitHub with one command each. Setup uses the MIAB primary hostname when available. Uninstallation stores a protected backup of the installation and OAuth state.

The reference deployment uses Mail-in-a-Box v78, Roundcube 1.6.20 and Dovecot 2.3.16 on Ubuntu 22.04.5 LTS. Grok Web and ChatGPT completed the basic read and revoke workflow on this deployment. Exact protocol revisions and registration flows for those clients, and compatibility after a regular MIAB or Roundcube version update, remain unverified. See [architecture and compatibility](docs/architecture.md) and the [MCP tool reference](docs/mcp-tools.md).

[Install or uninstall in English](INSTALL.md) or [auf Deutsch installieren und deinstallieren](INSTALL.de.md). The [upgrade and rollback guide](OAUTH.md#upgrade) covers existing installations.

MIAB-MCP is dedicated to the public domain under [CC0 1.0 Universal](LICENSE).
