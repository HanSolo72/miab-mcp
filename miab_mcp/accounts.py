"""Persist account-bound IMAP credentials independently of Roundcube sessions."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .oauth_store import OAuthStore, UNAPPROVED_CREDENTIAL_LIFETIME, now, random_token
from .settings import Account, HOSTNAME


def identity_key(address: str) -> str:
    local, separator, domain = address.rpartition("@")
    if (not separator or not local or "@" in local or len(address) > 254 or not HOSTNAME.fullmatch(domain)
            or any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in local)):
        raise ValueError("Invalid mailbox identity.")
    return f"{local}@{domain.lower()}"


@dataclass(frozen=True)
class MailboxRecord:
    account_id: str
    username: str
    credential: bytes | None = None
    revision: int = 0
    roundcube_drafts_folder: str | None = None
    roundcube_sent_folder: str | None = None
    credential_expired: bool = False

    def account(self, password: str = "") -> Account:
        return Account(
            self.account_id, self.username, password, ("INBOX",), None,
            self.roundcube_drafts_folder, self.roundcube_sent_folder,
        )


class MailboxRegistry:
    def __init__(self, store: OAuthStore, signing_key: bytes):
        self.store = store
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"MIAB-MCP mailbox credential encryption v1").derive(signing_key)
        self.cipher = Fernet(base64.urlsafe_b64encode(key))

    def seal(self, account_id: str, username: str, password: str) -> bytes:
        return self.cipher.encrypt(json.dumps([account_id, username, password]).encode("utf-8"))

    def unlock(self, record: MailboxRecord) -> Account:
        if record.credential is None:
            raise ValueError("Mailbox is disabled.")
        try:
            account_id, username, password = json.loads(self.cipher.decrypt(record.credential))
        except (InvalidToken, ValueError, TypeError) as error:
            raise ValueError("Invalid stored mailbox credential.") from error
        if (account_id, username) != (record.account_id, record.username) or not isinstance(password, str):
            raise ValueError("Invalid stored mailbox credential.")
        return record.account(password)

    def import_legacy(self, accounts: tuple[Account, ...]) -> None:
        # An existing record, including a disabled one, takes precedence over the old file.
        with self.store.session(write=True) as db:
            for account in accounts:
                db.execute("""
                    INSERT INTO mailbox_account(identity, account_id, username, credential, credential_setup_expires)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                """, (identity_key(account.username), account.account_id, account.username,
                      self.seal(account.account_id, account.username, account.password),
                      now() + UNAPPROVED_CREDENTIAL_LIFETIME))

    def find(self, identity: str) -> MailboxRecord | None:
        with self.store.session() as db:
            row = db.execute("""
                SELECT account_id, username, credential, revision, roundcube_drafts_folder, roundcube_sent_folder,
                    credential_expired
                FROM mailbox_account WHERE identity = ?
            """, (identity_key(identity),)).fetchone()
        return MailboxRecord(**dict(row)) if row is not None else None

    @staticmethod
    def new(identity: str) -> MailboxRecord:
        return MailboxRecord(random_token(), identity_key(identity))

    def save(self, record: MailboxRecord, password: str, *, initial: bool) -> bool:
        identity = identity_key(record.username)
        credential = self.seal(record.account_id, record.username, password)
        deadline = now() + UNAPPROVED_CREDENTIAL_LIFETIME
        with self.store.session(write=True) as db:
            if initial:
                updated = db.execute("""
                    INSERT INTO mailbox_account(identity, account_id, username, credential, credential_setup_expires)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                """, (identity, record.account_id, record.username, credential, deadline))
            else:
                updated = db.execute("""
                    UPDATE mailbox_account SET credential = ?, revision = revision + 1, credential_expired = 0,
                        credential_setup_expires = CASE
                            WHEN credential IS NULL OR credential_setup_expires IS NOT NULL THEN ? END
                    WHERE identity = ? AND account_id = ? AND revision = ?
                """, (credential, deadline, identity, record.account_id, record.revision))
            if updated.rowcount != 1:
                return False
            if record.credential is None:
                db.execute("""
                    INSERT INTO oauth_folder_defaults (account, username, folders, enabled) VALUES (?, ?, ?, 1)
                    ON CONFLICT(account, username) DO UPDATE SET enabled = 1
                """, (record.account_id, record.username, json.dumps(["INBOX"])))
            return True

    def sync_special_folders(self, record: MailboxRecord, drafts_folder: str, sent_folder: str | None) -> bool:
        if record.roundcube_drafts_folder == drafts_folder and sent_folder in (None, record.roundcube_sent_folder):
            return True
        with self.store.session(write=True) as db:
            updated = db.execute("""
                UPDATE mailbox_account
                SET roundcube_drafts_folder = ?, roundcube_sent_folder = COALESCE(?, roundcube_sent_folder)
                WHERE account_id = ? AND revision = ? AND credential IS NOT NULL
            """, (drafts_folder, sent_folder, record.account_id, record.revision))
            return updated.rowcount == 1

    def disable(self, record: MailboxRecord) -> bool:
        with self.store.session(write=True) as db:
            db.execute("PRAGMA secure_delete = ON")
            updated = db.execute("""
                UPDATE mailbox_account SET credential = NULL, revision = revision + 1,
                    credential_setup_expires = NULL, credential_expired = 0
                WHERE account_id = ? AND revision = ? AND credential IS NOT NULL
            """, (record.account_id, record.revision))
            if updated.rowcount != 1:
                return False
            key = record.account_id, record.username
            db.execute("UPDATE oauth_folder_defaults SET enabled = 0 WHERE account = ? AND username = ?", key)
            db.execute("UPDATE oauth_grant SET revoked = 1 WHERE account = ? AND username = ?", key)
            db.execute("DELETE FROM oauth_consent WHERE account = ? AND username = ?", key)
            return True
