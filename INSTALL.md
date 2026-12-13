# Install MIAB-MCP

The reference installation uses Mail-in-a-Box v78 with Roundcube 1.6.20 and Dovecot 2.3.16. For an existing installation, follow the [upgrade guide](OAUTH.md#upgrade).

## First installation

Run this in a Bash terminal on the MIAB server.

~~~bash
(set -o pipefail; curl -fsSL https://github.com/HanSolo72/miab-mcp/releases/latest/download/setup.sh | sudo bash -s -- install)
~~~

The `--language` option applies only to the setup script's console messages during installation and uninstallation. Roundcube uses the language selected by each user in their Roundcube settings.

The script downloads the latest stable release from GitHub, verifies its SHA-256 checksum and enables the integration. It skips APT when `python3-venv` and `ca-certificates` are already installed. If either package is needed, it waits up to two minutes for the APT lock. If APT remains busy, rerun the same command after the other package operation finishes.

Setup uses the primary hostname from `/etc/mailinabox.conf`. If it prompts for a hostname, enter the one shown in your mail client configuration. Successful activation prints the public MCP URL and the installed version.

1. Sign in to a mailbox in Roundcube and open **Settings → MCP access → Set up MCP access**.
2. Add the public MCP URL in your client. Sign in to the intended mailbox and approve the folders and tools on the Roundcube consent page. The default folder selection is `INBOX`.
3. Use `list_folders` in the client to confirm the connection can see the approved folders.

Setup generates the protected configuration and signing key. See the [example configuration](examples/config.example.json) and [field descriptions](docs/architecture.md#configuration-example).

See the [OAuth guide](OAUTH.md) for a read test, revocation, rollback and checks after a MIAB update.

## Uninstall

Run this on the MIAB server.

~~~bash
(set -o pipefail; curl -fsSL https://github.com/HanSolo72/miab-mcp/releases/latest/download/setup.sh | sudo bash -s -- uninstall)
~~~

The command downloads only the small setup script. It does not need the installation archive or its checksum.

The command removes the Roundcube integration and public MCP routes and stops the MCP services. It moves the application files, configuration and OAuth database to a protected `/root/miab-mcp-backup.*` directory. The success message is followed by the backup path and a warning. A backup containing the database and configuration also contains the key needed to decrypt the stored passwords. Protect it as credential material.

Reload Roundcube. Webmail remains available and the **MCP access** menu item disappears.
