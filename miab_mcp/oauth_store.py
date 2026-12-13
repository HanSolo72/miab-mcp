"""SQLite state for OAuth clients and mailbox grants."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path
from urllib.parse import urlsplit


DATABASE = Path("/var/lib/miab-mcp/oauth.db")
ORIGIN_FILE = Path("/etc/miab-mcp/oauth-origin")
PREFIX = "/miab-mcp/oauth"
ISSUER_PATH = "/miab-mcp"
RESOURCE_PATH = "/miab-mcp/mcp"
RESOURCE_METADATA = "/.well-known/oauth-protected-resource/miab-mcp/mcp"
SERVER_METADATA = "/.well-known/oauth-authorization-server/miab-mcp"
SCOPE = "mail:read"
MOVE_SCOPE = "mail:move"
MOVE_TOOL = "move_message"
READ_STATUS_TOOL = "set_read_status"
CREATE_FOLDER_TOOL = "create_folder"
CREATE_DRAFT_TOOL = "create_draft"
SEND_TOOL = "send_message"
PREPARE_SEND_TOOL = "prepare_send"
WRITE_SCOPES = {
    MOVE_TOOL: MOVE_SCOPE, READ_STATUS_TOOL: "mail:flags", CREATE_FOLDER_TOOL: "mail:folders:create",
    CREATE_DRAFT_TOOL: "mail:drafts:create", SEND_TOOL: "mail:send",
}
MANAGED_TOOLS_SCOPE = "mail:tools"
RESOURCE_SCOPES = (SCOPE, MANAGED_TOOLS_SCOPE, *WRITE_SCOPES.values())
READ_TOOLS = ("list_folders", "search_messages", "get_message", "read_attachment")
TOOLS = (*READ_TOOLS, *WRITE_SCOPES)
ACCESS_LIFETIME = 900
GRANT_LIFETIME = 30 * 24 * 3600
HISTORY_LIFETIME = 30 * 24 * 3600
UNAPPROVED_CREDENTIAL_LIFETIME = 24 * 3600


SCHEMA = """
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
"""


def now() -> int:
    return int(time.time())


def random_token() -> str:
    return secrets.token_urlsafe(32)


def valid_tools(tools) -> bool:
    return (
        isinstance(tools, list) and len(tools) <= len(TOOLS)
        and all(isinstance(tool, str) and tool in TOOLS for tool in tools)
        and len(set(tools)) == len(tools)
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_origin(path: Path = ORIGIN_FILE) -> str:
    value = path.read_text(encoding="ascii").strip()
    url = urlsplit(value)
    if (
        url.scheme != "https" or not url.hostname or url.username or url.password or url.port
        or url.path or url.query or url.fragment or value != "https://" + url.hostname
        or len(url.hostname) > 253
        or not all(c in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in url.hostname)
    ):
        raise ValueError("Use the lowercase HTTPS origin of the MIAB primary hostname.")
    return value


class OAuthStore:
    def __init__(self, path: Path):
        self.path = path
        with self.session() as db:
            db.executescript(SCHEMA)
        # Both listeners open this database. Serialize upgrades from existing schemas.
        with self.session(write=True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(oauth_grant)")}
            for name in ("hidden_from_history", "scope_version", "allow_move", "managed_tools"):
                if name not in columns:
                    db.execute(f"ALTER TABLE oauth_grant ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
            for name in ("tools", "display_name"):
                if name not in columns:
                    db.execute(f"ALTER TABLE oauth_grant ADD COLUMN {name} TEXT")
            account_columns = {row["name"] for row in db.execute("PRAGMA table_info(mailbox_account)")}
            for name in ("roundcube_drafts_folder", "roundcube_sent_folder"):
                if name not in account_columns:
                    db.execute(f"ALTER TABLE mailbox_account ADD COLUMN {name} TEXT")
            if "credential_setup_expires" not in account_columns:
                db.execute("ALTER TABLE mailbox_account ADD COLUMN credential_setup_expires INTEGER")
                db.execute("""
                    UPDATE mailbox_account SET credential_setup_expires = ?
                    WHERE credential IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM oauth_grant
                        WHERE account = mailbox_account.account_id AND username = mailbox_account.username
                    )
                """, (now() + UNAPPROVED_CREDENTIAL_LIFETIME,))
            if "credential_expired" not in account_columns:
                db.execute("ALTER TABLE mailbox_account ADD COLUMN credential_expired INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def session(self, *, write: bool = False):
        with closing(sqlite3.connect(self.path, timeout=4)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def migrate_defaults(self, accounts, legacy_grants=None) -> None:
        defaults = []
        for account in accounts:
            legacy = legacy_grants.get(account.token_digest) if legacy_grants is not None and account.token_digest else None
            folders = legacy.apply(account).folders if legacy else account.folders
            defaults.append((account.account_id, account.username, json.dumps(folders), int(not (legacy and legacy.revoked))))
        with self.session(write=True) as db:
            db.executemany("INSERT OR IGNORE INTO oauth_folder_defaults VALUES (?, ?, ?, ?)", defaults)

    @staticmethod
    def folder_defaults(db, account):
        row = db.execute("SELECT folders, enabled FROM oauth_folder_defaults WHERE account = ? AND username = ?",
                         (account.account_id, account.username)).fetchone()
        if row is None:
            return account.folders, False
        folders = json.loads(row["folders"])
        return (None if folders is None else tuple(folders)), bool(row["enabled"])

    @staticmethod
    def mailbox_enabled(db, account) -> bool:
        return db.execute("""
            SELECT 1 FROM mailbox_account WHERE account_id = ? AND username = ? AND credential IS NOT NULL
            AND (credential_setup_expires > ? OR EXISTS (
                SELECT 1 FROM oauth_grant WHERE account = mailbox_account.account_id
                AND username = mailbox_account.username AND revoked = 0 AND expires > ?
            ))
        """, (account.account_id, account.username, now(), now())).fetchone() is not None

    @staticmethod
    def clear_inactive_credentials(db, account_id: str | None = None) -> None:
        clock = now()
        db.execute("PRAGMA secure_delete = ON")
        db.execute("""
            UPDATE mailbox_account SET credential = NULL, credential_setup_expires = NULL,
                credential_expired = 1, revision = revision + 1
            WHERE credential IS NOT NULL AND (? IS NULL OR account_id = ?)
            AND (credential_setup_expires IS NULL OR credential_setup_expires <= ?)
            AND NOT EXISTS (
                SELECT 1 FROM oauth_grant WHERE account = mailbox_account.account_id
                AND username = mailbox_account.username AND revoked = 0 AND expires > ?
            )
        """, (account_id, account_id, clock, clock))

    def expire_credentials(self, account_id: str | None = None) -> None:
        with self.session(write=True) as db:
            self.clear_inactive_credentials(db, account_id)

    def save_defaults(self, account, folders) -> None:
        with self.session(write=True) as db:
            db.execute("""
                INSERT INTO oauth_folder_defaults VALUES (?, ?, ?, 1)
                ON CONFLICT(account, username) DO UPDATE SET folders = excluded.folders, enabled = 1
            """, (account.account_id, account.username, json.dumps(folders)))

    def save_grant_folders(self, account, grant_id: str, folders) -> bool:
        encoded = json.dumps(folders)
        with self.session(write=True) as db:
            result = db.execute("""
                UPDATE oauth_grant SET folders = ?, scope_version = scope_version + (folders <> ?)
                WHERE id = ? AND account = ? AND username = ? AND revoked = 0 AND expires > ?
            """, (encoded, encoded, grant_id, account.account_id, account.username, now()))
            return result.rowcount == 1

    def save_grant_tools(self, account, grant_id: str, tools: list[str]) -> str | None:
        with self.session(write=True) as db:
            row = db.execute("""
                SELECT tools, managed_tools FROM oauth_grant
                WHERE id = ? AND account = ? AND username = ? AND revoked = 0 AND expires > ?
            """, (grant_id, account.account_id, account.username, now())).fetchone()
            if row is None:
                return "oauth_connection_unavailable"
            previous = json.loads(row["tools"]) if row["tools"] is not None else READ_TOOLS
            if not row["managed_tools"] and not set(tools).issubset(previous):
                return "oauth_reconnect_required"
            db.execute("UPDATE oauth_grant SET tools = ?, allow_move = ? WHERE id = ?",
                       (json.dumps(tools), int(MOVE_TOOL in tools), grant_id))
            if SEND_TOOL not in tools:
                db.execute("DELETE FROM prepared_send WHERE grant_id = ? AND status = 'prepared'", (grant_id,))
            return None

    def save_grant_display_name(self, account, grant_id: str, display_name: str | None) -> bool:
        with self.session(write=True) as db:
            result = db.execute("""
                UPDATE oauth_grant SET display_name = ?
                WHERE id = ? AND account = ? AND username = ? AND revoked = 0 AND expires > ?
            """, (display_name, grant_id, account.account_id, account.username, now()))
            return result.rowcount == 1

    @staticmethod
    def prune(db) -> None:
        clock = now()
        for table in ("oauth_consent", "oauth_request", "oauth_code", "prepared_send"):
            db.execute(f"DELETE FROM {table} WHERE expires <= ?", (clock,))
        db.execute("""
            DELETE FROM oauth_token
            WHERE (expires <= ? AND refresh_hash IS NULL)
            OR grant_id IN (SELECT id FROM oauth_grant WHERE expires <= ? OR revoked = 1)
        """, (clock, clock))
        db.execute("""
            DELETE FROM oauth_grant WHERE expires <= ? AND NOT EXISTS (
                SELECT 1 FROM oauth_token WHERE grant_id = oauth_grant.id
            )
        """, (clock - HISTORY_LIFETIME,))
        db.execute("""
            DELETE FROM oauth_client WHERE created <= ?
            AND id NOT IN (SELECT client FROM oauth_request UNION SELECT client FROM oauth_grant)
        """, (clock - 24 * 3600,))

    def connections(self, account) -> list:
        clock = now()
        with self.session() as db:
            rows = db.execute("""
                SELECT g.id, c.name, g.display_name, g.folders, g.last_used, g.revoked, g.expires, g.tools, g.managed_tools
                FROM oauth_grant g JOIN oauth_client c ON c.id = g.client
                WHERE g.account = ? AND g.username = ? AND g.expires > ?
                AND (g.hidden_from_history = 0 OR (g.revoked = 0 AND g.expires > ?))
                ORDER BY (g.revoked = 0 AND g.expires > ?) DESC, g.rowid DESC LIMIT 50
            """, (account.account_id, account.username, clock - HISTORY_LIFETIME, clock, clock)).fetchall()
        return [{
            "id": row["id"], "name": row["name"], "display_name": row["display_name"], "folders": json.loads(row["folders"]),
            "last_used": row["last_used"], "managed_tools": bool(row["managed_tools"]),
            "tools": json.loads(row["tools"]) if row["tools"] is not None else list(READ_TOOLS),
            "status": "revoked" if row["revoked"] else ("expired" if row["expires"] <= clock else "active"),
        } for row in rows]

    @staticmethod
    def replacement_candidates(db, account, client_id: str, resource: str, redirect: str) -> list:
        rows = db.execute("""
            SELECT g.id, g.display_name, g.last_used, c.created, c.redirects
            FROM oauth_grant g JOIN oauth_client c ON c.id = g.client
            JOIN oauth_client incoming ON incoming.id = ? AND incoming.name = c.name
            WHERE g.account = ? AND g.username = ? AND g.resource = ?
              AND g.revoked = 0 AND g.expires > ?
            ORDER BY g.rowid DESC
        """, (client_id, account.account_id, account.username, resource, now()))
        return [
            {"id": row["id"], "display_name": row["display_name"],
             "last_used": row["last_used"], "client_created": row["created"]}
            for row in rows if redirect in json.loads(row["redirects"])
        ]

    def hide_connection(self, account, grant_id: str) -> bool:
        with self.session(write=True) as db:
            result = db.execute("""
                UPDATE oauth_grant SET hidden_from_history = 1
                WHERE id = ? AND account = ? AND username = ? AND (revoked = 1 OR expires <= ?)
            """, (grant_id, account.account_id, account.username, now()))
            return result.rowcount == 1

    def revoke(self, account, grant_id: str) -> bool:
        with self.session(write=True) as db:
            result = db.execute(
                "UPDATE oauth_grant SET revoked = 1 WHERE id = ? AND account = ? AND username = ?",
                (grant_id, account.account_id, account.username),
            )
            if result.rowcount != 1:
                return False
            self.clear_inactive_credentials(db, account.account_id)
            return True

    def record_use(self, grant: str) -> None:
        with self.session(write=True) as db:
            db.execute("UPDATE oauth_grant SET last_used = ? WHERE id = ? AND revoked = 0", (now(), grant))

    def token_grant(self, token: str, resource: str):
        with self.session() as db:
            return db.execute("""
                SELECT g.*, t.scope AS token_scope FROM oauth_token t
                JOIN oauth_grant g ON g.id = t.grant_id
                JOIN oauth_client c ON c.id = g.client
                WHERE t.access_hash = ? AND t.expires > ? AND g.expires > ?
                  AND g.revoked = 0 AND g.resource = ? AND g.client = c.id
                  AND instr(' ' || t.scope || ' ', ' ' || ? || ' ') > 0
            """, (digest(token), now(), now(), resource, SCOPE)).fetchone()
