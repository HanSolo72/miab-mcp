"""Private, separately authenticated endpoint for the local Roundcube plugin."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Callable

import anyio
from imapclient.exceptions import IMAPClientError
from starlette.requests import Request
from starlette.responses import JSONResponse

from .accounts import MailboxRegistry, identity_key
from .mailbox import MailboxError
from .oauth import CHALLENGE, ConsentError, PublicOAuth
from .oauth_store import valid_tools
from .settings import load_config


PATH = "/_internal/roundcube"
KEY_PATTERN = re.compile(rb"[0-9a-f]{64}")
LOG = logging.getLogger("miab_mcp")
MAX_BODY_BYTES = 64 * 1024


def response(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


async def json_object(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ValueError("JSON content type is required.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise ValueError("Request body is too large.")
        body.extend(chunk)
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("JSON object is required.")
    return value


def valid_folder_preference(folder) -> bool:
    return (
        isinstance(folder, str) and len(folder) <= 1024
        and not any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in folder)
    )


class RoundcubeBridge:
    def __init__(self, config: Path, key: Path, connect: Callable, *, oauth: PublicOAuth | None = None):
        self.config = config
        self.key = key
        self.connect = connect
        self.oauth = oauth
        self.capacity = anyio.CapacityLimiter(2)
        self.accounts = None
        if oauth is not None:
            settings = load_config(config)
            self.accounts = MailboxRegistry(oauth.store, settings.signing_key)
            self.accounts.import_legacy(settings.accounts)

    def identity(self, request: Request) -> str:
        if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            raise PermissionError
        expected_key = self.key.read_bytes().strip()
        headers = request.headers.getlist("authorization")
        if (
            not KEY_PATTERN.fullmatch(expected_key)
            or len(headers) != 1
            or not hmac.compare_digest(headers[0].encode("latin-1"), b"Bearer " + expected_key)
        ):
            raise PermissionError
        assertions = request.headers.getlist("x-miab-mcp-account")
        if len(assertions) != 1 or len(assertions[0]) > 2048:
            raise PermissionError
        try:
            return identity_key(base64.b64decode(assertions[0], validate=True).decode("utf-8"))
        except (binascii.Error, ValueError) as error:
            raise PermissionError from error

    async def handle(self, request: Request) -> JSONResponse:
        if request.url.path != PATH:
            return response({"error": "not_found"}, 404)
        if request.url.query:
            return response({"error": "invalid_request"}, 400)
        try:
            identity = self.identity(request)
        except (OSError, PermissionError):
            return response({"error": "unauthorized"}, 401)

        if request.method == "GET":
            payload = None
        elif request.method == "POST":
            try:
                payload = await json_object(request)
            except ValueError:
                return response({"error": "invalid_request"}, 400)
        else:
            return response({"error": "method_not_allowed"}, 405)

        try:
            return await anyio.to_thread.run_sync(self.manage, identity, payload, limiter=self.capacity)
        except ConsentError as error:
            return response({"error": error.code}, error.status)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            LOG.error("Roundcube management could not read or update OAuth settings.")
            return response({"error": "unavailable"}, 503)

    def manage(self, identity: str, payload: dict | None) -> JSONResponse:
        settings = load_config(self.config)
        action = payload.get("action") if payload is not None else None
        if self.oauth is None:
            if payload is None or action == "mailbox_state":
                return response({"status": "disabled"})
            return response({"error": "oauth_unavailable"}, 404)
        record = self.accounts.find(identity)
        if record is not None and record.credential is not None:
            self.oauth.store.expire_credentials(record.account_id)
            record = self.accounts.find(identity)
        if action in ("mailbox_state", "mailbox_sync_drafts", "mailbox_sync_special_folders"):
            fields = set(payload) - {"action"}
            if fields not in ({"drafts_folder"}, {"drafts_folder", "sent_folder"}) or any(
                not valid_folder_preference(payload[field]) for field in fields
            ):
                return response({"error": "invalid_request"}, 400)
            if record is not None and record.credential is not None and not self.accounts.sync_special_folders(
                record, payload["drafts_folder"], payload.get("sent_folder"),
            ):
                return response({"error": "mailbox_settings_changed"}, 409)
            if action != "mailbox_state":
                return response({"status": "saved"})
            payload = None
        if action in ("mailbox_enable", "mailbox_refresh", "mailbox_disable"):
            return self.save_mailbox(settings, identity, record, action, payload)
        if record is None or record.credential is None:
            if payload is not None:
                return response({"error": "not_configured"}, 404)
            connections = self.oauth.store.connections(record.account()) if record is not None else []
            return response({
                "status": "not_configured", "oauth_endpoint": self.oauth.resource, "connections": connections,
                "credential_expired": bool(record and record.credential_expired),
            })
        account = self.accounts.unlock(record)
        if payload is None:
            with self.oauth.store.session() as db:
                folders, enabled = self.oauth.store.folder_defaults(db, account)
            try:
                choices = self.choices(settings, account)
            except ConsentError:
                choices = None
            return response({
                "status": "configured", "defaults_enabled": enabled,
                "folders": folders, "available_folders": choices,
                "oauth_endpoint": self.oauth.resource, "connections": self.oauth.store.connections(account),
            })

        if action in ("oauth_set_defaults", "oauth_set_folders"):
            return self.save_folders(settings, account, action, payload)
        return self.manage_oauth(settings, account, action, payload)

    def save_mailbox(self, settings, identity, record, action: str, payload: dict) -> JSONResponse:
        if action == "mailbox_disable":
            if set(payload) != {"action"}:
                return response({"error": "invalid_request"}, 400)
            if record is None or record.credential is None:
                return response({"status": "disabled"})
            if not self.accounts.disable(record):
                return response({"error": "mailbox_settings_changed"}, 409)
            LOG.info("mailbox=%s management=%s outcome=ok", record.account_id, action)
            return response({"status": "disabled"})

        password = payload.get("password")
        if (set(payload) != {"action", "password"} or not isinstance(password, str) or not 1 <= len(password) <= 4096
                or any(char in password for char in ("\x00", "\r", "\n"))):
            return response({"error": "imap_credentials_unavailable"}, 400)
        active = record is not None and record.credential is not None
        if (action == "mailbox_refresh") != active:
            return response({"error": "mailbox_settings_changed"}, 409)

        mailbox_record = record if record is not None else self.accounts.new(identity)
        try:
            # The fixed MIAB IMAPS host checks the session credential against this mailbox only.
            with self.connect(settings, mailbox_record.account(password)):
                pass
        except (IMAPClientError, OSError, MailboxError, KeyError) as error:
            raise ConsentError("imap_credentials_unavailable", 409) from error
        if not self.accounts.save(mailbox_record, password, initial=record is None):
            return response({"error": "mailbox_settings_changed"}, 409)
        LOG.info("mailbox=%s management=%s outcome=ok", mailbox_record.account_id, action)
        return response({"status": "configured"})

    def choices(self, settings, account):
        try:
            with self.connect(settings, account) as mailbox:
                return mailbox.personal_folders()
        except (IMAPClientError, OSError, MailboxError, KeyError) as error:
            raise ConsentError("imap_unavailable", 503) from error

    def save_folders(self, settings, account, action: str, payload: dict) -> JSONResponse:
        fields = {"action", "mode", "folders"}
        if action == "oauth_set_folders":
            fields.add("id")
            if not isinstance(payload.get("id"), str) or not CHALLENGE.fullmatch(payload["id"]):
                return response({"error": "invalid_request"}, 400)
        if set(payload) != fields:
            return response({"error": "invalid_request"}, 400)
        mode, folders = payload["mode"], payload["folders"]
        if mode == "all" and folders == []:
            selection = None
        elif mode == "selected" and isinstance(folders, list) and folders and all(isinstance(item, str) for item in folders):
            if len(set(folders)) != len(folders):
                return response({"error": "invalid_selection"}, 400)
            if not set(folders).issubset(self.choices(settings, account)):
                return response({"error": "invalid_selection"}, 400)
            selection = folders
        else:
            return response({"error": "invalid_selection"}, 400)
        if action == "oauth_set_defaults":
            self.oauth.store.save_defaults(account, selection)
        elif not self.oauth.store.save_grant_folders(account, payload["id"], selection):
            return response({"error": "oauth_connection_unavailable"}, 404)
        LOG.info("mailbox=%s management=%s outcome=ok", account.account_id, action)
        return response({"status": "saved"})

    def manage_oauth(self, settings, account, action: str, payload: dict) -> JSONResponse:
        fields = {"action", "id", "tools"} if action in ("oauth_approve", "oauth_set_tools") else {"action", "id"}
        if action == "oauth_set_display_name":
            fields.add("display_name")
        replacement = None
        if action == "oauth_approve" and "replacement" in payload:
            fields.add("replacement")
            replacement = payload["replacement"]
            if not isinstance(replacement, str) or not CHALLENGE.fullmatch(replacement):
                return response({"error": "invalid_request"}, 400)
        if set(payload) != fields or not isinstance(payload["id"], str) or not CHALLENGE.fullmatch(payload["id"]):
            return response({"error": "invalid_request"}, 400)
        reference = payload["id"]
        if action == "oauth_revoke":
            if not self.oauth.store.revoke(account, reference):
                return response({"error": "not_found"}, 404)
            return response({"status": "revoked"})
        if action == "oauth_hide":
            if not self.oauth.store.hide_connection(account, reference):
                return response({"error": "oauth_history_unavailable"}, 404)
            return response({"status": "hidden"})
        if action == "oauth_preview":
            return response(self.oauth.preview(reference, account, self.choices(settings, account)))
        if action == "oauth_set_display_name":
            display_name = payload["display_name"]
            if not isinstance(display_name, str) or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", display_name):
                return response({"error": "oauth_invalid_display_name"}, 400)
            display_name = display_name.strip()
            if len(display_name) > 120:
                return response({"error": "oauth_invalid_display_name"}, 400)
            if not self.oauth.store.save_grant_display_name(account, reference, display_name or None):
                return response({"error": "oauth_connection_unavailable"}, 404)
            return response({"status": "saved"})
        if action == "oauth_set_tools":
            if not valid_tools(payload["tools"]):
                return response({"error": "oauth_invalid_tools"}, 400)
            error = self.oauth.store.save_grant_tools(account, reference, payload["tools"])
            if error is not None:
                return response({"error": error}, 409 if error == "oauth_reconnect_required" else 404)
            return response({"status": "saved"})
        if action == "oauth_approve":
            if not isinstance(payload["tools"], list):
                return response({"error": "oauth_invalid_tools"}, 400)
            return response({"redirect": self.oauth.decide(reference, account, True, payload["tools"], replacement)})
        if action == "oauth_deny":
            return response({"redirect": self.oauth.decide(reference, account, False)})
        return response({"error": "invalid_request"}, 400)
