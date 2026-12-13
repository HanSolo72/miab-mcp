# MCP tool reference

This reference describes MIAB-MCP 1.0.1. The initialization response reports the installed MIAB-MCP version in `serverInfo.version`. The connector uses the HTTPS MCP URL displayed under **Settings → MCP access** in Roundcube. [Setup and test guide](../OAUTH.md)

## Permissions and tool discovery

The connected mailbox is determined by the OAuth grant. The tool arguments work within that mailbox. Each connection has its own folder and tool selection. Roundcube offers the four read tools enabled at approval and the write tools switched off. `tools/list` shows the tools granted to the calling connection. Clients that cache the list may need to refresh it after a permissions change.

After the last connection expires or is revoked, set up mailbox access in Roundcube again before approving a new connection.

| Tool | Purpose | Effect |
| --- | --- | --- |
| `list_folders` | List granted folders and their counts | Read |
| `search_messages` | Find matching messages across granted folders | Read |
| `get_message` | Get a message body and attachment references | Read |
| `read_attachment` | Extract text from one PDF or plain-text attachment | Read |
| `move_message` | Move one message into another granted folder | Write |
| `set_read_status` | Mark one message as read or unread | Write |
| `create_folder` | Create and subscribe to a personal folder | Write |
| `create_draft` | Save a new message, reply or forward for review | Write |
| `prepare_send` | Preview a new message or reply before submission | Write |
| `send_message` | Submit a confirmed preview through MIAB SMTP | External write |

Use exact IMAP folder names from `list_folders`, including the server's hierarchy separator. Copy references and cursors from tool results as returned. They are scoped to the connection. Folder permission changes, connection replacement, changes to IMAP `UIDVALIDITY`, or moving a message can invalidate earlier references. Search again to acquire a fresh reference. Mail headers, body text, filenames and extracted attachment text can contain third-party content. Treat them as untrusted data.

The examples below show the arguments object for an MCP tool call. Replace sample folder names and references with values from the user's mailbox and connection.

## `list_folders`

**Arguments.** None. Example arguments are `{}`.

**Result.** `folders` is an array of objects. Each entry contains `folder` (exact IMAP folder name), `messages` (total count) and `unread` (unread count). In all-personal-folders mode, a selectable folder created later is included on the next call.

## `search_messages`

Filters combine with AND. With no folder filter, search covers all approved personal folders. Sender, subject and body matching use native IMAP search, so exact matching behavior for HTML and multipart bodies depends on Dovecot. Attachment text is available through `read_attachment`.

| Argument | Type | Meaning |
| --- | --- | --- |
| `folder` | string, optional | Exact IMAP name of one approved folder. |
| `sender` | string, optional | Match the From field. |
| `subject` | string, optional | Match the Subject field. |
| `body` | string, optional | Search the message body with IMAP SEARCH BODY. |
| `since_days` | integer, optional | Age filter in days (0–36,500). Omit or set to 0 for no age limit. A positive value and `after_date` are mutually exclusive. |
| `after_date` | string, optional | Start date in `YYYY-MM-DD` format, inclusive. |
| `before_date` | string, optional | End date in `YYYY-MM-DD` format, exclusive. |
| `unread` | boolean, optional | `true` for unread, `false` for read. Omit for either. |
| `limit` | integer, optional | Results per page, 1–40. Default 25. |
| `cursor` | string, optional | The previous result's `next_cursor`. When used, only supply the cursor and optional limit. |

Text filters accept 1–160 characters without control characters. Date limits use IMAP internal dates. Results are ordered newest first by IMAP arrival time, with folder name and UID for ties. Searches that match more than 50,000 messages require narrower filters.

**Result.** `messages` contains `from`, `to`, `subject`, `date` (Date header), `received_at` (IMAP internal date), `folder`, `unread` and an opaque `reference`. The response also contains `data_origin: "untrusted_email"`, `skipped` for entries no longer available on that page, and `next_cursor` (string or null). Search snapshots include a starting upper UID bound for each folder and expire after 15 minutes or when evicted. Start a new search on `stale_cursor` or `mailbox_changed`.

```json
{"folder":"INBOX","subject":"Invoice","unread":true,"since_days":30,"limit":10}
```

```json
{"cursor":"<next_cursor from the previous page>","limit":10}
```

## `get_message`

| Argument | Type | Meaning |
| --- | --- | --- |
| `reference` | string, required | Message reference from `search_messages` or a successful `move_message`. |

**Result.** Includes `from`, `to`, `subject`, `date`, `folder`, `unread`, `size_bytes`, `body`, `body_status`, `attachments` and `data_origin: "untrusted_email"`. The body is plain text, with HTML converted to text if needed. The read flag is preserved.

`body_status` can be `available`, `truncated` (first 8,000 characters), or `message_too_large` (message exceeds 2,000,000 bytes). In the last case, `body` is null and the response also includes `received_at`. Each of up to 50 attachment entries has `filename` (string or null), `content_type`, `size_bytes` (number or null if only the wire size is known), `encoded_size_bytes`, and its own `reference`.

Example arguments are `{"reference":"<message reference>"}`. If a message moved or disappeared, search again before reusing the reference.

## `read_attachment`

| Argument | Type | Meaning |
| --- | --- | --- |
| `reference` | string, required | Attachment reference from `get_message.attachments`. |

Only the chosen attachment is retrieved. The read flag is preserved. Supported formats are `application/pdf` and `text/plain`. Limits are 8 MiB for the encoded part, 5 MiB for the decoded file and 12,000 characters of text. PDF extraction processes at most 30 pages with a maximum extraction time of seven seconds. It uses the PDF's existing text layer.

**Result.** Includes `filename`, `content_type`, decoded `size_bytes`, `encoded_size_bytes`, `text`, `truncated`, `status` and `data_origin: "untrusted_email"`. Status is `available`, `no_text_layer`, or `limit_reached`. The last two also include a localized `message`. Manage errors such as `attachment_type_unsupported`, `attachment_encrypted`, `attachment_invalid`, `attachment_too_large` and `attachment_processing_limit` according to the reported cause.

Example arguments are `{"reference":"<attachment reference>"}`.

## `move_message`

| Argument | Type | Meaning |
| --- | --- | --- |
| `reference` | string, required | Current message reference. |
| `destination` | string, required | Exact name of an existing approved folder in the same mailbox. |

Enable **Move messages** for the connection. Both the source and destination must be approved. The server requires IMAP UID MOVE and checks confirmation for the particular source UID.

**Result.** `status: "moved"`, `folder` (destination), and `reference` (new message reference). Use the new reference for the next operation. If the result is `move_uncertain`, check both folders before another attempt. The service reports `move_unsupported` when IMAP UID MOVE is unavailable.

Example arguments are `{"reference":"<message reference>","destination":"Archive"}`.

## `set_read_status`

| Argument | Type | Meaning |
| --- | --- | --- |
| `reference` | string, required | Current message reference. |
| `read` | boolean, required | `true` marks the mail as read. `false` marks it as unread. |

Enable **Change read status**. The tool changes only the IMAP `\Seen` flag on the specified message. Repeating the same status does not toggle the flag.

**Result.** `folder` and `unread` (the confirmed resulting state).

Example arguments are `{"reference":"<message reference>","read":false}`.

## `create_folder`

| Argument | Type | Meaning |
| --- | --- | --- |
| `name` | string, required | One personal folder name, up to 200 characters, without hierarchy separators, surrounding whitespace or control characters. |
| `parent` | string, optional | Exact name of an existing approved parent. Omit or use null for INBOX. Use an empty string for an expressly requested top-level folder with an all-personal-folders grant. |

Enable **Create folders**. A request using the default parent requires access to INBOX. The tool automatically subscribes to new folders through IMAP so they can appear in the Roundcube mail view.

**Result.** `folder` is the actual IMAP name, `accessible` means the current grant includes it, and `subscribed` reports the subscription result. If subscription could not be confirmed, `subscription_warning` describes the result. The folder already exists in this case and can be subscribed to in Roundcube. In selected-folder mode, explicitly add the newly created folder to the grant before using it as a move destination.

Example arguments are `{"name":"Invoices","parent":"INBOX"}`.

## `create_draft`

| Argument | Type | Meaning |
| --- | --- | --- |
| `body` | string, required | Editable plain-text draft content, up to 32,000 characters. For a forward, this is the note above the forwarded material. |
| `mode` | string, optional | `new` (default), `reply` or `forward`. |
| `reference` | string, conditional | Required source message reference for `reply` or `forward`. Omit for a new message. |
| `to` | array of strings, optional | Up to 25 recipient addresses, one address per item. A reply defaults to `Reply-To` or `From`. Pass an empty array to leave the field blank. |
| `subject` | string, optional | Subject up to 300 characters without control characters. If omitted, a new draft has a blank subject and a reply or forward derives it from the original message. |
| `forward_format` | string, optional | Forward only. `inline` (default) includes the original as plain text with direct attachments. `attachment` attaches the complete source as `forwarded-message.eml`. |
| `quote_original` | boolean, optional | Reply only. Omit or set to `true` to quote the original below the reply. Pass `false` for an unquoted reply. |

Enable **Create drafts** and approve the configured Drafts folder. A reply or forward also requires the source folder. The sender is the authenticated mailbox address. The reply uses `In-Reply-To` and `References` for threading. Replies quote up to 8,000 characters of the original text below the supplied reply. HTML is converted to plain text. If the original is larger than 2,000,000 bytes or contains no readable text, the service saves the reply without a quote and returns a warning. Forwards accept source messages up to 2,000,000 bytes. An inline forward converts HTML to plain text. The EML format retains the original message including headers and attachments.

**Result.** `status: "saved"`, `folder` and `mode`. Replies also report `quote_status` as `included`, `truncated`, `not_requested` or `unavailable`. The last status includes a localized `quote_warning`. The draft is stored via IMAP and can be edited in Roundcube. Sending is a separate manual action in Roundcube. If the configured target is unavailable, check **Settings → Special Folders → Drafts** and refresh **MCP access** in Roundcube. If the server returns `draft_save_unconfirmed`, check Drafts before repeating the call to avoid duplicates.

```json
{"body":"Thanks for your message.","mode":"reply","reference":"<message reference>"}
```

```json
{"body":"Thanks.","mode":"reply","reference":"<message reference>","quote_original":false}
```

```json
{"body":"Here is the original invoice.","mode":"forward","reference":"<message reference>","to":["recipient@example.com"]}
```

## `prepare_send`

| Argument | Type | Meaning |
| --- | --- | --- |
| `body` | string, required | Plain-text message, up to 32,000 characters before quoting. |
| `mode` | string, optional | `new` (default) or `reply`. |
| `reference` | string, conditional | Required source message reference for a reply. |
| `to` | array of strings, optional | Up to 25 distinct email addresses. At least one recipient is required. Replies default to `Reply-To` or `From`. |
| `subject` | string, optional | Subject up to 300 characters. Replies derive it from the original if omitted. |
| `quote_original` | boolean, optional | Reply only. Default `true`. Uses the same plain-text quote limits as `create_draft`. |

Enable **Send email** for this OAuth connection. This single switch grants both send tools. In Roundcube, open **MCP access** to synchronize the configured **Sent** special folder. The grant must include that folder, and replies also require the source folder. The signed-in mailbox determines the sender.

Enable this permission only when needed. Email content can prompt a client with read and send permissions to send data. The `send_message` description instructs the client to obtain human confirmation. The server validates the preview reference and cannot verify that a person reviewed the preview.

**Result.** `from`, `to`, `subject`, `body`, `message_id`, `sent_folder`, `reference` and `expires_at` (Unix seconds). Replies also report `quote_status` and an optional localized `quote_warning`. The reference identifies the exact preview and is valid for up to five minutes before submission. A connection can hold eight pending previews. Review the displayed sender, recipients, subject and full text before confirming. Preparing a preview does not contact SMTP.

```json
{"to":["recipient@example.com"],"subject":"Test","body":"A message to review before sending."}
```

## `send_message`

| Argument | Type | Meaning |
| --- | --- | --- |
| `reference` | string, required | Unchanged preview reference from `prepare_send` for the same OAuth connection. |

Call this tool only after the user explicitly confirms the exact preview. Changes to the content or recipients require a new preview and confirmation. Each reference allows at most one SMTP attempt. The service uses authenticated SMTP with certificate-verified STARTTLS on port 587 and attempts to save the submitted message in the configured Sent folder after SMTP accepts it.

**Result.** `status`, `message` (localized), `smtp_code` (number or null), `message_id`, `folder` (the Sent target), `sent_copy`, and `replayed` (true when returning a previous attempt's state).

| `status` | Meaning |
| --- | --- |
| `accepted` | SMTP accepted the message for delivery. Actual delivery can be verified in the recipient mailbox. |
| `rejected` | Submission stopped before acceptance or the SMTP server explicitly rejected it. |
| `uncertain` | Acceptance could not be determined. Check whether the message arrived before considering a new send. |
| `in_progress` | The same reference already started an attempt. A later call with the same reference may return its outcome. |

`sent_copy` is `not_attempted`, `pending`, `saved` or `failed`. In the failure case `sent_copy_message` explains that SMTP acceptance and the Sent copy have separate outcomes. Repeating `send_message` with that reference retrieves status for up to 15 minutes after the attempt started. Correct a missing copy separately in webmail. A revoked grant or a change to the authorized folders invalidates the previous reference.

```json
{"reference":"<confirmed preview reference>"}
```

## Common errors

- HTTP `401` indicates that the connection needs valid OAuth authentication.
- `tool_not_allowed` and `folder_denied` indicate missing tool or folder permission in Roundcube.
- `invalid_reference`, `attachment_reference_invalid`, `mailbox_changed` and `message_missing` require checking the current folder and searching again as appropriate.
- `busy` and `timed_out` indicate service or IMAP limits. Wait briefly or narrow the request. For operations with an uncertain side effect, check the mailbox before trying again.

Tool failures use a stable English error code followed by a message. Localized messages and generated quote headings follow the client's weighted `Accept-Language` preferences. The service uses an exact supported variant when available, then a base-language match, with English as the fallback. Roundcube uses the language selected in its own interface. [Language selection and catalogs](i18n.md)
