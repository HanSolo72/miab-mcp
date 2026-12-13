-- SQLite schema from MIAB-MCP v1.0.0. Tests insert synthetic records.
CREATE TABLE IF NOT EXISTS oauth_client (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, redirects TEXT NOT NULL,
    method TEXT NOT NULL, secret TEXT, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_request (
    id TEXT PRIMARY KEY, uri TEXT NOT NULL, client TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_consent (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL, account TEXT NOT NULL, username TEXT NOT NULL,
    folders TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mailbox_account (
    identity TEXT PRIMARY KEY, account_id TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
    credential BLOB, revision INTEGER NOT NULL DEFAULT 0, roundcube_drafts_folder TEXT, roundcube_sent_folder TEXT
);
CREATE TABLE IF NOT EXISTS oauth_folder_defaults (
    account TEXT NOT NULL, username TEXT NOT NULL, folders TEXT NOT NULL, enabled INTEGER NOT NULL,
    PRIMARY KEY (account, username)
);
CREATE TABLE IF NOT EXISTS oauth_grant (
    id TEXT PRIMARY KEY, account TEXT NOT NULL, username TEXT NOT NULL, client TEXT NOT NULL,
    resource TEXT NOT NULL, folders TEXT NOT NULL, expires INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0, last_used INTEGER, hidden_from_history INTEGER NOT NULL DEFAULT 0,
    scope_version INTEGER NOT NULL DEFAULT 0, allow_move INTEGER NOT NULL DEFAULT 0, tools TEXT,
    managed_tools INTEGER NOT NULL DEFAULT 0, display_name TEXT
);
CREATE TABLE IF NOT EXISTS oauth_code (
    hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL, client TEXT NOT NULL, redirect TEXT NOT NULL,
    challenge TEXT NOT NULL, scope TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_token (
    access_hash TEXT PRIMARY KEY, refresh_hash TEXT UNIQUE, grant_id TEXT NOT NULL,
    scope TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS prepared_send (
    id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, account TEXT NOT NULL, scope_version INTEGER NOT NULL,
    message_id TEXT NOT NULL, sent_folder TEXT NOT NULL, source_folder TEXT, source_uid_validity INTEGER, source_uid INTEGER,
    payload BLOB, expires INTEGER NOT NULL, claimed_at INTEGER, status TEXT NOT NULL DEFAULT 'prepared',
    smtp_code INTEGER, sent_copy TEXT NOT NULL DEFAULT 'not_attempted'
);
CREATE INDEX IF NOT EXISTS prepared_send_grant ON prepared_send(grant_id, status);
