# Upgrade and test MIAB-MCP 1.0.1

This guide targets MIAB v78 with Roundcube 1.6.20 and Dovecot 2.3.16. For a first installation, follow the [installation guide](INSTALL.md).

<a id="upgrade"></a>

## Upgrade to 1.0.1

Before upgrading, keep a backup of the current application, configuration and OAuth database. The [backup requirements](docs/architecture.md#stored-data-and-credentials) describe which files belong together.

Place `miab-mcp-1.0.1.tar.gz` and its matching `.sha256` file in `/root` on the MIAB server. Run the entire block as `root`.

~~~bash
mkdir -p -m 700 /root/miab-mcp-upload &&
cd /root &&
sed 's/\r$//' miab-mcp-1.0.1.tar.gz.sha256 | sha256sum -c - &&
cd /root/miab-mcp-upload &&
tar -xzf /root/miab-mcp-1.0.1.tar.gz &&
cd miab-mcp-1.0.1 &&
systemctl stop miab-mcp-oauth.service miab-mcp.service &&
bash install.sh &&
bash /opt/miab-mcp/roundcube.sh enable &&
bash /opt/miab-mcp/oauth.sh enable
~~~

The installer prints `Installed MIAB-MCP v1.0.1.`. Successful HTTPS activation prints `HTTPS check passed for MCP and both OAuth metadata routes.` followed by `MCP URL:`. The public URL stays the same. The upgrade preserves mailbox IDs, OAuth connections, folder access, revocations and history. Existing connections keep their approved tools.

Starting with 1.0.1, the service removes stored mailbox passwords after the last active connection is revoked or expires. Mailboxes set up without an approved client have an initial 24-hour period. The upgrade starts that period at migration for existing mailboxes without a recorded approval. If Roundcube reports that access has expired, set up mailbox access again before approving a new connection.

### Remove legacy plaintext accounts

If the journal reports legacy `accounts` in `config.json`, run the following command as root on the upgraded installation with its existing OAuth database.

~~~bash
cd /opt/miab-mcp &&
.venv/bin/python -m miab_mcp.configure scrub-legacy-accounts
~~~

The command verifies missing account credentials over IMAPS, imports them into the encrypted database, then atomically removes `accounts` from `config.json`. It preserves the other configuration fields, owner and file mode. Existing database records take precedence, including disabled mailboxes. Repeat runs are safe. Existing backup copies may still contain plaintext credentials.

The legacy `token_digest` still maps file-based accounts to folder defaults and revocation state from `grants.db` during migration. OAuth access tokens use a separate store.

## Verify the language and installed version

1. Switch Roundcube to Georgian under **Settings → User Interface → Language** and save. Open **Settings → MCP access**. The menu entry should read `MCP წვდომა`. The page shows `MIAB-MCP v1.0.1` to the right of the OAuth connections heading.
2. Repeat the switch with French and German. Check for `Accès MCP` and `MCP-Zugriff`.
3. Switch to Russian. Check for `Доступ MCP` and Cyrillic tool labels and switches. Spanish and Italian are also available.

The public OAuth page and MCP responses follow the HTTP language preference sent by the browser or client. [Language selection](docs/i18n.md)

## Test direct sending with two owned test mailboxes

1. Sign in to test mailbox B. Check its target under **Settings → Special Folders → Sent** and open **Settings → MCP access** to synchronize it. For a selected-folder grant, include **Sent** and the source folder for replies.
2. Enable **Send email** for the test connector. Refresh the client tool list if it caches discovery. Older connections without editable permissions require one OAuth approval.
3. Request a preview for a new test message to the other test mailbox and have the client wait for your confirmation. Check the sender, recipient, subject and body. Then explicitly confirm that exact send.
4. Check for `status: accepted` and `sent_copy: saved`. Open the received message in the recipient mailbox and the copy in the sender's **Sent** folder.
5. Repeat with a reply to an existing message between the two mailboxes. Verify its recipient and quote in the preview. After confirmation and receipt, check the thread and the Sent copy.
6. Disable **Send email** and verify that the connection's preview and send calls are denied.

A preview is valid for five minutes and can start at most one SMTP attempt. For `uncertain`, check whether the message arrived before using a new preview. With `accepted` and `sent_copy: failed`, SMTP accepted the message. Check the copy separately. [Tool reference](docs/mcp-tools.md)

Local tests cover grants, mailbox isolation, concurrent and repeated calls, rejection, uncertain acceptance and failure to save a Sent copy. The target box's port 587 was checked externally with STARTTLS, a valid certificate and advertised SMTP AUTH. The live test confirmed delivery of the new message and its reply, both Sent copies, the threading headers, and `tool_not_allowed` after send permission was disabled. [MIAB v78 Postfix setup](https://github.com/mail-in-a-box/mailinabox/blob/v78/setup/mail-postfix.sh#L75-L103)

## Synchronize the Roundcube Drafts folder

If the mailbox has already synchronized its draft folder, retry creating a draft after upgrading. The service can resolve previously stored folder names in IMAP encoding. For the first synchronization, open **Settings → MCP access** while signed in to the mailbox. The plugin takes the folder from **Settings → Special Folders → Drafts** and synchronizes later changes when you save them. Folder names with accented characters are converted from Roundcube's IMAP encoding. The existing OAuth connection stays usable. For a selected-folder grant, approve the configured folder.

The service uses its previous IMAP discovery behavior until the first synchronization. After synchronization, it reports an error if the chosen folder is missing, outside the personal namespace, or excluded from the connection's folders. Existing drafts stay in their original folders.

## Test new messages, replies and forwards as drafts

1. Sign in to Roundcube as test mailbox B. Open **Settings → MCP access → Change tools for this connection**, enable **Create drafts**, then confirm and save. For selected-folder grants, include **Drafts** and the folder containing the test message. Connections with editable tool permissions only need the switch. Refresh the client's tool list if needed.
2. Ask Grok or ChatGPT to save a new email with the subject “MCP draft” and the body “This is a test” as a draft. Open it under **Drafts** in Roundcube and verify the subject and body. Recipients can be provided at creation or added in Roundcube.
3. Ask the client to save a reply to an existing test message as a draft. Verify the recipient, subject and plain-text quotation below the reply. Save a second reply explicitly **without quoting** (`quote_original=false`). Replies use `Reply-To` or `From` and link to the original message through `In-Reply-To` and `References`.
4. Ask the client to forward a test message with a PDF as a draft. Verify that the original text appears below your note and that the PDF is attached directly to the draft. HTML message bodies are converted to plain text.
5. Ask the client to forward the same message **as an attachment** in a draft. This calls the tool with `forward_format="attachment"`. Verify that `forwarded-message.eml` contains the complete original message, including headers and attachments.
6. Check **Sent** for new messages after the draft calls. Turn off **Create drafts** and confirm another call is denied.

`create_draft` stores editable plain-text drafts over IMAP. It uses the synchronized Roundcube Drafts folder. A reply or forward requires a valid reference to a message in an approved folder. Forwarding supports original messages up to 2 MB. If IMAP cannot confirm the save, check **Drafts** before retrying.

## Test newly created folders in Grok and Roundcube

1. Ask Grok to create `MCP-Test` in the test mailbox without specifying a parent. It should appear under **Inbox**. Refresh the Roundcube mail view if necessary.
2. Ask Grok to create a second folder explicitly at the top level. The tool uses `parent=""` for this. For a different parent, use its exact IMAP name from `list_folders`.
3. Open **Settings → Folders** and verify that subscription is enabled for both new folders. You can manually subscribe to existing folders there.

The default requires access to INBOX. Top-level creation requires **All personal folders, including new ones**. For selected-folder grants, explicitly approve the new folder if the connector should access it. If the tool returns `subscribed: false`, the folder was created and you can subscribe to it in Roundcube.

## Test tool permissions and OAuth reconnection

Use **Change display name** next to an active connection to give it a name such as **Grok personal**. Roundcube displays the registered OAuth client name below it. Save an empty field to restore the registered name. The display name belongs to that connection and is kept when you explicitly replace it.

1. In Grok, reconnect the existing connector for mailbox B. On the Roundcube consent page, use **Replace an existing connection** and identify the intended entry by registration time and last use. Confirm the displayed folders and tools. Check that the connection count stays the same and the connector can read a test message again.
2. In Roundcube, open **Settings → MCP access → Change tools for this connection**. Turn on **Change read status**, confirm and save. Refresh the client's tool list if it caches tools. Try `set_read_status` on a test message.
3. Turn off **Change read status** and save. The next call to that tool is denied. Approved read tools still work with the same connection.

Roundcube offers a connection for replacement when it is active, belongs to the same mailbox and matches the client name and registered callback URL. **Create a new connection** remains available. Entries with the same name stay separate until you explicitly replace or revoke them.

Local tests cover changing tools with the same token, replacing a connection across client IDs, and invalidating the old access and refresh tokens. Reconnecting and refreshing Grok's tool list on your MIAB box is the live test.

## Test with a third mailbox

1. Sign in to Roundcube with a third existing MIAB mailbox. Open **Settings → MCP access**, choose **Set up MCP access** and confirm. In **Folders for new connections**, include INBOX and at least one other personal folder.
2. Add the public URL as a custom MCP connector in Grok or ChatGPT. Approve access as the third mailbox in Roundcube. Select **Change read status** and **Create folders** in addition to the read tools. You can also turn on those permissions later in the tool editor.
3. Put test mails containing the same Unicode term, such as “Überweisung”, in both approved folders. Use plain text and HTML or multipart mail if available. Put another matching mail in an excluded folder. Call `search_messages` with `body="Überweisung"` and no folder argument. Verify the matches, folders and unchanged read flags. The excluded folder must yield no results.
4. Use `set_read_status` to mark a result as read and then unread. Verify both states in Roundcube.
5. Use `create_folder` with `name="MCP-Test"` and an existing approved `parent`. Verify the returned folder name under **Settings → Folders**. In selected-folder mode, explicitly add the new folder if you want the connector to access it.
6. Sign out of Roundcube and make another MCP call. Check that an existing OAuth connection for an older test mailbox still works. If desired, disable MCP access for the third mailbox and confirm its old connection is rejected.

`body` uses Dovecot's native IMAP search. HTML and multipart matching and search performance depend on the target server's Dovecot configuration. Text extraction from individual attachments remains available through `read_attachment`. Search duration appears as `duration_ms` in the service journal.

~~~bash
journalctl -u miab-mcp-oauth.service --since '15 minutes ago' --no-pager | grep 'tool=search_messages'
~~~

Local checks cover enrollment of a third simulated mailbox, preservation of existing account mappings, credential refresh and revocation, UTF-8 search and pagination, read/unread and root/nested folder creation. The live Dovecot 2.3.16 checks and timing on MIAB remain pending.

## IMAP credentials and password changes

After explicit confirmation, Roundcube sends its current session credential through the local management interface. MIAB-MCP verifies it with the configured MIAB host over IMAPS. Credentials are encrypted in `/var/lib/miab-mcp/oauth.db` with a separate key derived from protected configuration in `/etc/miab-mcp/config.json`. The service authenticates to IMAP as the enrolled user and continues working after Roundcube logout.

After a password change, sign in to Roundcube again with the new password and choose **Update IMAP access**. Existing OAuth connections keep working with the updated credential. **Disable MCP access** removes the active database credential and revokes all connections for the mailbox.

## MIAB updates and rollback

If the menu or HTTPS route is missing after a MIAB update, run the following and retry a connection.

~~~bash
bash /opt/miab-mcp/roundcube.sh enable &&
bash /opt/miab-mcp/oauth.sh enable
~~~

### Take the integration offline and verify rollback

Back up a consistent snapshot of the OAuth database together with the configuration used to derive its key. See [stored data and backup requirements](docs/architecture.md#stored-data-and-credentials).

Run the following as `root` to remove the public routes and Roundcube integration, then stop the private listener.

~~~bash
bash /opt/miab-mcp/oauth.sh disable &&
bash /opt/miab-mcp/roundcube.sh disable &&
systemctl disable --now miab-mcp.service
~~~

Both local ports (18765 and 18766) should be closed and the public MCP endpoint and its two OAuth discovery documents should return HTTP 404. Reload Roundcube and verify normal webmail works and the **MCP access** entry is gone. This procedure keeps the installed files, OAuth data and mail. Existing drafts remain editable through Roundcube.

To restore the current installation after disabling it, run `roundcube.sh enable` and `oauth.sh enable` from `/opt/miab-mcp`. To recover after a failed upgrade, stop both MCP units and restore the application, configuration and OAuth database from the same pre-upgrade backup before running those activation commands. Use an existing connection to verify mailbox access.
