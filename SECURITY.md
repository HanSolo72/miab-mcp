# Security policy

Report a potential vulnerability privately through **Security → Report a vulnerability** on GitHub. Include the MIAB-MCP version, affected component, impact and steps to reproduce with synthetic data. Keep passwords, tokens, message contents and other mailbox data out of reports.

Use [GitHub Issues](https://github.com/HanSolo72/miab-mcp/issues) for ordinary bugs and questions. See [architecture and data handling](docs/architecture.md) for the access model and stored data.

## Scope and known limitations

The access model protects one mailbox from another and enforces the active OAuth grant's folder and tool permissions in the application. An enrolled mailbox's regular password is encrypted in SQLite. A database-only leak does not expose the plaintext password. Both service processes share one system user, database, configuration and signing key. An attacker who takes over that user or the host can decrypt stored passwords and use the mailbox access they provide. Uninstallation backups contain both the database and key when present. Protect them as credentials.

Email is untrusted input. A client with read and send permissions can be induced to submit a message. The server checks the approved tool and preview reference. Human confirmation depends on the client.

Version 1.1 is planned to use a separately revocable mailbox credential. [Architecture and data handling](docs/architecture.md#stored-data-and-credentials)
