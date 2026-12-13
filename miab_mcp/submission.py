"""Authenticated SMTP submission and one-attempt preview persistence."""

from __future__ import annotations

import json
import smtplib
import ssl
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, InvalidToken

from .mailbox import MessageKey, MailboxError
from .oauth_store import SEND_TOOL, OAuthStore, now, random_token

if TYPE_CHECKING:
    from .server import Request


PREVIEW_LIFETIME = 300
RESULT_LIFETIME = 900
SUBMISSION_TIMEOUT = 30
MAX_PREVIEWS_PER_GRANT = 8


class PreparedSends:
    def __init__(self, store: OAuthStore, cipher: Fernet):
        self.store = store
        self.cipher = cipher

    def prepare(
        self, request: Request, wire: bytes, message_id: str, sent_folder: str, source: MessageKey | None,
    ) -> tuple[str, int]:
        identifier = random_token()
        expires = now() + PREVIEW_LIFETIME
        payload = self.cipher.encrypt(wire)
        scope = (request.oauth_grant_id, request.account.account_id, request.scope_version)
        original = (source.folder, source.uid_validity, source.uid) if source else (None, None, None)
        with self.store.session(write=True) as db:
            db.execute("DELETE FROM prepared_send WHERE expires <= ?", (now(),))
            db.execute("""
                DELETE FROM prepared_send WHERE id IN (
                    SELECT id FROM prepared_send WHERE grant_id = ? AND status = 'prepared'
                    ORDER BY rowid DESC LIMIT -1 OFFSET ?
                )
            """, (request.oauth_grant_id, MAX_PREVIEWS_PER_GRANT - 1))
            db.execute("""
                INSERT INTO prepared_send
                    (id, grant_id, account, scope_version, message_id, sent_folder, source_folder,
                     source_uid_validity, source_uid, payload, expires)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (identifier, *scope, message_id, sent_folder, *original, payload, expires))
        return identifier, expires

    @staticmethod
    def _lookup(db, request: Request, identifier: str):
        row = db.execute("""
            SELECT * FROM prepared_send
            WHERE id = ? AND grant_id = ? AND account = ? AND scope_version = ? AND expires > ?
        """, (identifier, request.oauth_grant_id, request.account.account_id, request.scope_version, now())).fetchone()
        if row is None:
            raise MailboxError("send_reference_unavailable")
        return row

    def lookup(self, request: Request, identifier: str):
        with self.store.session() as db:
            return self._lookup(db, request, identifier)

    def wire(self, row) -> bytes:
        try:
            return self.cipher.decrypt(row["payload"])
        except (InvalidToken, TypeError) as error:
            raise MailboxError("send_reference_unavailable") from error

    def claim(self, request: Request, identifier: str) -> bool:
        clock = now()
        with self.store.session(write=True) as db:
            if self._lookup(db, request, identifier)["status"] != "prepared":
                return False
            grant = db.execute("""
                SELECT g.tools, m.roundcube_sent_folder
                FROM oauth_grant g JOIN mailbox_account m ON m.account_id = g.account AND m.username = g.username
                WHERE g.id = ? AND g.account = ? AND g.client = ? AND g.scope_version = ?
                  AND g.revoked = 0 AND g.expires > ? AND m.credential IS NOT NULL
            """, (request.oauth_grant_id, request.account.account_id, request.oauth_client_id,
                  request.scope_version, clock)).fetchone()
            if grant is None or SEND_TOOL not in json.loads(grant["tools"] or "[]"):
                raise MailboxError("tool_not_allowed")
            if grant["roundcube_sent_folder"] != request.account.roundcube_sent_folder:
                raise MailboxError("send_target_changed")
            db.execute("""
                UPDATE prepared_send SET status = 'in_progress', payload = NULL, claimed_at = ?, expires = ?
                WHERE id = ?
            """, (clock, clock + RESULT_LIFETIME, identifier))
            return True

    def record(self, identifier: str, status: str, smtp_code: int | None, sent_copy: str) -> None:
        with self.store.session(write=True) as db:
            db.execute("""
                UPDATE prepared_send SET status = ?, smtp_code = ?, sent_copy = ? WHERE id = ?
            """, (status, smtp_code, sent_copy, identifier))

    @staticmethod
    def result(row) -> dict:
        status = row["status"]
        sent_copy = row["sent_copy"]
        if now() - row["claimed_at"] > SUBMISSION_TIMEOUT + 10:
            if status == "in_progress":
                status = "uncertain"
            elif sent_copy == "pending":
                sent_copy = "failed"
        return {
            "status": status, "message_id": row["message_id"], "folder": row["sent_folder"],
            "smtp_code": row["smtp_code"], "sent_copy": sent_copy,
            "replayed": True,
        }


def submit_mail(
    host: str, username: str, password: str, recipients: tuple[str, ...], wire: bytes,
) -> tuple[str, int | None]:
    deadline = time.monotonic() + SUBMISSION_TIMEOUT
    client = None
    data_started = False

    def check_time() -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        client.sock.settimeout(min(8, remaining))

    try:
        client = smtplib.SMTP(host, 587, timeout=8)
        check_time()
        client.starttls(context=ssl.create_default_context())
        check_time()
        client.login(username, password)
        check_time()
        code, _ = client.mail(username)
        if code != 250:
            return "rejected", code
        for recipient in recipients:
            check_time()
            code, _ = client.rcpt(recipient)
            if code not in (250, 251, 252):
                return "rejected", code
        check_time()
        data_started = True
        code, _ = client.data(wire)
        if code == 250:
            return "accepted", code
        if 400 <= code <= 599:
            return "rejected", code
        return "uncertain", None
    except smtplib.SMTPResponseException as error:
        return "rejected", error.smtp_code
    except (OSError, smtplib.SMTPException):
        return ("uncertain" if data_started else "rejected"), None
    finally:
        if client is not None:
            with suppress(OSError):
                client.close()
