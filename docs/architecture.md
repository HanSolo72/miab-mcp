# MIAB-MCP architecture and data handling

MIAB-MCP runs alongside Mail-in-a-Box (MIAB) on the same host. Its Python services run as the dedicated `miab-mcp` system user. The Roundcube plugin adds **Settings → MCP access** and uses the signed-in mailbox for setup, approval and grant management. Clients connect to the MCP endpoint over HTTPS.

~~~mermaid
flowchart LR
    Client["MCP client"]
    Browser["User browser"]
    Recipient["Mail recipients"]
    subgraph Box["Mail-in-a-Box host"]
        Nginx["MIAB nginx · HTTPS 443"]
        Public["OAuth and MCP service · loopback 18766"]
        RC["Roundcube and MIAB-MCP plugin"]
        Bridge["Roundcube management · loopback 18765"]
        DB[("MIAB-MCP SQLite")]
        IMAP["Dovecot · IMAPS 993"]
        SMTP["Postfix · SMTP submission 587"]
    end
    Client <-->|MCP and OAuth| Nginx
    Browser -->|OAuth and webmail| Nginx
    Nginx <--> Public
    Nginx <--> RC
    RC <-->|Local authenticated requests| Bridge
    Public <--> DB
    Bridge <--> DB
    Bridge -->|Verify account and list folders| IMAP
    Public <-->|Read and update mail| IMAP
    Public -->|STARTTLS and SMTP AUTH| SMTP
    SMTP --> Recipient
~~~

## Configuration example

The [example JSON configuration](../examples/config.example.json) shows the required fields in `/etc/miab-mcp/config.json`. It contains placeholders and is intentionally invalid until the signing key is replaced.

| Field | How to set it |
| --- | --- |
| `imap_host` | Required. Setup reads `PRIMARY_HOSTNAME` from `/etc/mailinabox.conf` and prompts if it cannot determine the hostname. The setup subcommand accepts `--imap-host` for installations with a different TLS hostname. When editing the example manually, replace `mail.example.test` with the hostname covered by the IMAP and SMTP TLS certificate. Supply a hostname without a scheme, port or path. |
| `signing_key` | Required. Setup generates a random 32-byte key and writes it as 64 lowercase hexadecimal characters. Keep the existing key when upgrading or restoring its database. |

For a normal installation, run the setup command from the [installation guide](../INSTALL.md). It prompts for the hostname and creates the protected configuration with a new signing key. It refuses to overwrite an existing configuration. The example is a reference for the file format. Enroll mailboxes through Roundcube, and activate OAuth to set the public origin from the MIAB primary hostname. The Roundcube activation script generates the separate bridge key.

## Interfaces and deployment

| Interface | Address and purpose |
| --- | --- |
| Public MCP and OAuth | MIAB nginx serves HTTPS on the primary hostname, for example `https://mail.example.test/miab-mcp/mcp`. The add-on registers exact nginx locations for MCP, the two OAuth discovery documents, and the authorization, token, registration and revocation endpoints. Nginx forwards those requests to `miab-mcp-oauth.service` at `127.0.0.1:18766`. TLS terminates at nginx. |
| Roundcube and local management | The browser uses MIAB webmail under `/mail/`. The plugin calls `http://127.0.0.1:18765/_internal/roundcube` from the web server via `miab-mcp.service`. It sends the bridge key as a bearer credential and asserts the identity from the authenticated Roundcube session. The public nginx routes do not forward to this listener. |
| Mail services | The add-on uses the configured `imap_host` for Dovecot over IMAPS on port 993 and for Postfix submission on port 587 with STARTTLS. Both connections verify the server certificate. The mailbox credential is used for IMAP and for SMTP authentication when sending is approved. |

The installer places the independent service under `/opt/miab-mcp`. Activation registers the plugin with MIAB's Roundcube configuration and manages an nginx block in the MIAB per-host include. It uses MIAB's existing certificate and web update mechanism. See the [installation guide](../INSTALL.md) and [upgrade and rollback guide](../OAUTH.md).

## From Roundcube to the first MCP call

1. A user signs in to Roundcube and sets up MCP access for their mailbox. The plugin retrieves the current IMAP credential server-side and passes it over the loopback bridge. MIAB-MCP verifies the credential against Dovecot before storing it.
2. The client discovers the OAuth issuer and starts an Authorization Code flow with PKCE S256. The authorization endpoint creates a pending request and shows a page that leads to Roundcube. Roundcube binds consent to the signed-in mailbox, the registered client and the pending request.
3. The user approves folders and tools. New connections offer the four read tools by default. Write permissions start disabled. The browser returns a short-lived authorization code to the registered callback. The client exchanges that code and its PKCE verifier for OAuth credentials and uses the access token for Streamable HTTP requests.
4. For each request, MIAB-MCP checks the access token and grant against the resource, resolves the grant's mailbox to an enabled account and derives the available tools. Tool calls use that account only. The server checks authorized folders and validates connection-bound references and cursors again when they are used.

An all-personal-folders grant follows newly created selectable personal folders. A selected-folders grant covers the approved folder names. Saved folder changes apply to the next request and can invalidate earlier references. Tool permission changes also apply to the next request. Clients that cache tool discovery may need to refresh it. Some older connections require one fresh approval before they can gain tool permissions.

## Stored data and credentials

Use a regular mailbox for MCP access. The Roundcube session identifies the mailbox. MIAB v78 checks the same mailbox password hash during control-panel login, applies a second factor when configured, and then returns the account privileges. MIAB-MCP displays an administrator warning at enrollment and requires the user to confirm that, for an administrator mailbox, the stored password is also the control-panel password. [MIAB v78 authentication code](https://github.com/mail-in-a-box/mailinabox/blob/v78/management/auth.py#L85-L127)

The main state database is `/var/lib/miab-mcp/oauth.db`. Its metadata columns are readable with database access. Encryption is applied to individual sensitive payloads.

Both systemd units run as `miab-mcp` and share the database, configuration and signing key. The processes have separate listeners and no operating-system isolation from one another. Encryption protects the mailbox password against disclosure of the database alone. A host or service-user compromise can expose both the ciphertext and the key. The service authenticates to IMAP with the regular password and has full access to the mailbox at that layer. Folder and tool limits are enforced in the application.

| Data | Location and representation |
| --- | --- |
| Mailbox credentials | SQLite stores the enrolled IMAP password in a Fernet-encrypted credential record bound to the account ID and username. The encryption key is derived with HKDF-SHA-256 from the signing key in `/etc/miab-mcp/config.json`. Mailbox identities, account IDs and Roundcube special-folder names are stored as metadata. |
| Signing key and bridge key | The file `/etc/miab-mcp/config.json` holds the signing key in hexadecimal. The bridge key is generated separately. Its service-side copy is `/etc/miab-mcp/roundcube.key` and its Roundcube-side copy is `/etc/miab-mcp-roundcube/key`. The installed files use restricted permissions. |
| OAuth registration and consent | SQLite stores client IDs, display names, registered callbacks and authentication methods as metadata. Confidential client secrets are stored as SHA-256 digests. Pending request and consent rows hold identifiers, the request URI, mailbox information where applicable, folder selections and expiration timestamps. Authorization codes are stored as SHA-256 digests with their binding metadata. |
| Grants and tokens | SQLite stores mailbox and client identities, authorized resource and folders, tool permissions, expiry, revocation and last-use information as metadata. Access and refresh tokens are stored as SHA-256 digests. Access tokens last 15 minutes. Grants expire 30 days after approval. Refresh tokens rotate when used and require an active grant. |
| Prepared sends | SQLite stores the complete prepared message as an encrypted payload using the same derived Fernet cipher. The row also holds grant and folder references, the message ID, expiry and submission status as metadata. A preview is valid for up to five minutes. Claiming it for submission clears the payload from the row and keeps the result metadata for up to 15 minutes. |
| Mail and search results | Dovecot holds the messages, drafts, Sent copies and attachments. MIAB-MCP retrieves content on demand. Search pagination keeps bounded result state in process memory. |

For a restorable backup, keep a consistent snapshot of `oauth.db` with the matching `config.json`. The original signing key is needed to decrypt saved credentials and prepared messages and validate references. Preserve the deployment's OAuth origin in `/etc/miab-mcp/oauth-origin` or recreate it through activation on the same MIAB primary hostname. Preserve both matching bridge key files or recreate the pair through `roundcube.sh enable`. Protect backups as credential material. An older database snapshot restores its grant state as of the backup, so review connections and revocations before re-exposing the service.

Uninstallation moves the database and configuration containing the signing key into the same protected directory under `/root/miab-mcp-backup.*`. Anyone who obtains that backup can recover passwords present in the database snapshot.

| Operator action | Effect |
| --- | --- |
| Update IMAP access after a password change | Sign in to Roundcube with the new password and choose **Update IMAP access**. The service verifies and replaces the stored credential. Existing OAuth grants retain their mailbox association. |
| Revoke one connection | The revoked grant can no longer authorize another MCP request or refresh. Revoking the last active connection clears the credential in the same transaction. History remains in the database. |
| Let the last connection expire | The private service removes the credential on its next cleanup pass. Set up MCP access again in Roundcube before approving a new connection. |
| Set up MCP access without approving a client | The credential expires after 24 hours. **Update IMAP access** restarts that initial period. The upgrade starts the period on migration for an existing mailbox without recorded approvals. |
| Disable MCP access for the mailbox | The registry clears its credential, disables new approvals and revokes all grants for that mailbox. Backups can still contain previously saved credentials. |

The private service checks for expired credentials at startup and once per minute. This covers idle deployments and downtime while keeping cleanup inside the existing database transaction model.

The service journal records internal mailbox and OAuth client IDs, tool names, outcomes and elapsed times. It also records successful mailbox setup, credential changes and folder updates, dynamic registration details and the MCP revision header when supplied. Tool audit entries omit passwords, tokens, search terms and message bodies. The nginx MCP access log and the Python listeners' access logs are disabled by the supplied configuration. Dovecot, Postfix and Roundcube have their own logging configurations.

## Data sent to MCP clients

| MCP tool | Data returned to the calling client |
| --- | --- |
| `list_folders` | Authorized folder names and total and unread counts. |
| `search_messages` | Message addresses, subjects, dates, folder, read status, message references and any continuation cursor. |
| `get_message` | Message metadata, bounded plain text and attachment names, MIME types, sizes where known and attachment references. |
| `read_attachment` | Extracted PDF or plain-text attachment text, filename, MIME type and size, plus extraction or truncation status. |
| `move_message`, `set_read_status`, `create_folder` | The resulting folder, message reference or confirmed read state, depending on the operation. Folder creation also reports subscription and accessibility. |
| `create_draft` | Save status, target folder, draft mode and quote status for replies. Roundcube can open the saved draft through IMAP. |
| `prepare_send` | Sender, recipients, subject, rendered message text, message ID, target folder and a short-lived preview reference. |
| `send_message` | Submission outcome, SMTP response code when available, message ID and Sent-copy status. |

Approved data leaves the MIAB host when the connector returns it to a remote MCP client. The client's provider or operator determines how it stores or processes those results. Revocation controls future requests to MIAB-MCP. Clients may retain data they already received.

For direct sending, the `send_message` tool description instructs the client to show the preview and obtain explicit confirmation. The server validates the bound preview reference and the grant. It cannot verify that a person reviewed the preview. Email content can contain instructions that induce a client with read and send permissions to send data. Enable **Send email** only when needed. MIAB-MCP sends the prepared message and envelope addresses to Postfix, which handles delivery. An SMTP acceptance confirms receipt by Postfix. After acceptance, MIAB-MCP attempts to save a copy in the configured Roundcube Sent folder through IMAP. A repeat call on the same preview cannot start a second SMTP attempt. See the [MCP tool reference](mcp-tools.md) for all parameters, limits, and error states.

## Compatibility and verification

The reference installation uses **Ubuntu 22.04.5 LTS**, **Mail-in-a-Box v78**, **Roundcube 1.6.20** and **Dovecot 2.3.16**. It is the basis for the current operator guides.

| Evidence | Status |
| --- | --- |
| Local tests | Python tests with synthetic mailboxes exercise tool permissions, cross-account isolation, OAuth flows, paging and SMTP outcomes. PHP and JavaScript tests cover Roundcube. Local fixtures cover HTTPS activation and rollback behavior. The MCP Inspector was used in earlier local protocol testing. |
| Generic MCP client on the reference installation | MIAB-MCP 1.0.1 passed the two-mailbox OAuth, read, isolation, refresh rotation and revocation tests. The client negotiated MCP revision `2025-11-25` and registered dynamically with `none` and `client_secret_basic`. |
| Grok Web and ChatGPT | Not yet verified for 1.0.1. |
| Other confirmed reference-server workflows | Tests covered scoped search, PDF extraction, selected write actions, SMTP delivery with Sent copies, the version display and localized settings in Russian, Spanish and Italian. |
| Reference-server installation and rollback | A clean installation from GitHub, OAuth folder access, shutdown and rollback were verified. Webmail remained available and the original OAuth connection worked after restoration. Automatic hostname selection passed a separate test on the reference installation. |
| Pending reference-server checks | A regular MIAB or Roundcube version update is still pending. The same-version reinstall and add-on upgrades verify separate paths. |

Supported folders belong to the authenticated mailbox's selectable personal IMAP namespace. Shared or delegated mailboxes are outside the current access model. Full-text search uses Dovecot's native IMAP search, so matching and performance depend on the server and message format. Attachment extraction supports PDF text layers and plain text. Direct sending covers new messages and replies and requires the separate **Send email** permission, authenticated SMTP submission with certificate-verified STARTTLS, and an approved synchronized Sent folder. A reply also requires access to its source folder.
