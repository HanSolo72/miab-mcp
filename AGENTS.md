# MIAB-MCP project instructions

These instructions apply to the entire repository. MIAB-MCP is a clean implementation of a self-hosted MCP add-on for Mail-in-a-Box (MIAB), with an optional Roundcube plugin.

## Repository and language

- Keep live credentials, connector URLs, caches, virtual environments, and production data out of Git and release artifacts.
- Keep internal acceptance reports, test procedures and feasibility notes local. Public documentation may summarize tested workflows and compatibility limits.
- Commit each completed step separately after its relevant checks pass. Use descriptive commit messages and keep unrelated changes out of each commit.
- Update [the MCP tool reference](docs/mcp-tools.md) in the same change whenever a tool's arguments, results, permissions, defaults, or user-facing behavior change.
- Keep development and test packages local. Use patch version increments for test packages and publish versions after project owner approval.
- Write identifiers, environment variables, API fields, tool names, error codes, source comments, and developer documentation in English. Use English for the public README and contribution documentation. Choose the implementation stack on its merits and record the versions actually tested.
- Support English (`en`) and German (`de`) from the first user-facing release. Keep all user-facing UI text, validation messages, and consent and revocation text in translation catalogs. Use Roundcube localization for the plugin. Use English as the fallback, keep programmatic identifiers and error codes stable across locales, and test both translations. Preserve the original language of email data.
- Use reproducible dependencies, placeholder-only example configuration, and a public open-source license selected before release. Document installation, upgrades, removal, supported versions, and the data sent to MCP clients. Keep the add-on independently installable. An upstream MIAB integration is a later discussion about a small, upgrade-compatible extension point.

## First release

- Disable the service by default. After activation, run it under a dedicated system identity. Keep the Roundcube plugin lightweight and use the `settings_actions` hook with the stock skin.
- Provide **Settings → MCP access** with the server URL, connected clients, authorized folders, last use, and revocation. Use the authenticated Roundcube identity to approve the exact pending OAuth request. Keep browser consent in Roundcube and the MCP protocol on its own endpoint.
- Expose `list_folders`, `search_messages`, and `get_message` as read-only tools. Show message and unread counts for authorized folders. The all-folders option covers newly created selectable personal folders. An explicit selection grants only the listed folders. Support sender, subject, date, and read-status filters, a single folder or all authorized folders, and `since_days=0` for searches without an age limit. Return at most 40 rows per page. Listing results contain metadata. Message retrieval returns bounded body text and attachment metadata while preserving the read flag.
- Use opaque, integrity-protected cursors bound to the grant, filters, folders, and folder `UIDVALIDITY`. For cross-folder chronological results, use a deterministic tie-breaker and an initial upper UID bound per folder. Reject stale or invalid references clearly. A message reference binds the account, folder, `UIDVALIDITY`, and UID.

## Authorization and data handling

- Use Streamable HTTP over HTTPS with MCP OAuth Authorization Code and PKCE. Use a standard OAuth implementation and verify the protocol and registration methods supported by the tested clients. Keep the service client-neutral. Grok Web is a candidate for the first real client test.
- Enforce an active grant and its permissions on every tool call. Resolve the mail account server-side from the grant. A caller may select an authorized folder within that account. Recheck permissions for message references and cursors. Revocation blocks the next call with an already issued token and blocks token renewal.
- Keep MCP credentials separate from IMAP credentials. Use revocable, account-bound IMAP access. Validate the applicable OAuth mechanism and token checks on the target Dovecot version before enabling that deployment. A global Dovecot master credential may be evaluated only with synthetic accounts in an isolated experiment.
- Treat message and attachment contents as untrusted data. Mark read-only tools accordingly and enforce permissions in the service. Limit request rates, execution time, and response size. Audit the account, client, action, timestamp, and outcome. Keep message content, search text, tokens, and passwords out of logs.
- Limit access to the authorized personal mailbox. Measure cross-folder full-text search before introducing an indexing dependency. Retrieve attachments on demand with size and time limits. Enforce separate permissions for write tools. Require a preview and explicit user confirmation before direct sending.

## Verification and release

- Develop with synthetic data and exercise authorization locally. Verify real IMAP behavior on the owner's existing MIAB installation using dedicated test mailboxes.
- The two-account test uses synthetic accounts A and B with distinguishable messages. Each account reads its own messages. A cannot read B's message or continue B's search using B's valid reference or cursor, and vice versa. Verify each grant independently and confirm that revoking one grant blocks its next call while the other account can still read. The Dovecot integration test also verifies account-bound login and continued authorized access after closing the Roundcube session when Roundcube is part of the test.
- Test MCP discovery and calls with the MCP Inspector. Test OAuth end to end on two real clients and document their protocol versions and registration methods. Keep local protocol, OAuth, and integration results distinct.
- Test paging across more than 11,000 synthetic messages. Cover stable pagination, new or moved messages, deleted messages, stale cursors, and changed `UIDVALIDITY`.
- The owner installs and tests the add-on on the existing MIAB server using two dedicated test mailboxes. Document activation, deactivation, and rollback. Verify update compatibility at the next regular MIAB update and report its status accurately in the meantime. A second MIAB installation is outside the project scope.
- Use MIAB v78, Dovecot 2.3.16 and Roundcube 1.6.20 as the reference installation. Keep detailed test evidence local and summarize compatibility in [the architecture guide](docs/architecture.md#compatibility-and-verification).
