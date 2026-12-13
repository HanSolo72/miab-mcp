"""Exercise the OAuthLib authorization code flow and separate MCP ingress."""

import asyncio
import base64
import hashlib
import io
import logging
import sqlite3
import smtplib
import unittest
from contextlib import closing
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
from imapclient.exceptions import IMAPClientError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from miab_mcp.mailbox import BODY_CHARS_MAX, MESSAGE_BYTES_MAX, Mailbox, MessageKey, MailboxError, UIDIMAPClient
from miab_mcp.accounts import MailboxRegistry
from miab_mcp.drafts import build_draft
from miab_mcp.grants import GrantStore
from miab_mcp.oauth import PublicOAuth
from miab_mcp.oauth_store import (
    CREATE_DRAFT_TOOL, CREATE_FOLDER_TOOL, HISTORY_LIFETIME, MOVE_TOOL, PREFIX, READ_STATUS_TOOL, READ_TOOLS, RESOURCE_METADATA,
    PREPARE_SEND_TOOL, SEND_TOOL, SERVER_METADATA, UNAPPROVED_CREDENTIAL_LIFETIME, OAuthStore, digest, now,
)
from miab_mcp.pdf_text import ATTACHMENT_BYTES_MAX
from miab_mcp.server import create_app, create_management_app
from miab_mcp.settings import Account, load_config
from miab_mcp.submission import submit_mail
import test_mailbox as fixtures


ORIGIN = "https://mail.example.test"
CALLBACK = "https://grok.example.test/callback"
VERIFIER = "q" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


def sample_pdf(*, text=True, encrypted=False):
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    if text:
        def names(mapping):
            return DictionaryObject({NameObject(key): value for key, value in mapping.items()})

        font = names({"/Type": NameObject("/Font"), "/Subtype": NameObject("/Type1"), "/BaseFont": NameObject("/Helvetica")})
        page[NameObject("/Resources")] = names({"/Font": names({"/F1": font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 14 Tf 20 100 Td (PDF attachment test) Tj ET")
        page.replace_contents(stream)
    if encrypted:
        writer.encrypt("test password", algorithm="RC4-128")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class OAuthTests(unittest.IsolatedAsyncioTestCase):
    request = fixtures.MailboxTests.request
    tool = fixtures.MailboxTests.tool

    async def asyncSetUp(self):
        await fixtures.MailboxTests.asyncSetUp(self)
        self.oauth = PublicOAuth(ORIGIN, OAuthStore(self.config.with_name("oauth.db")))
        self.oauth.store.migrate_defaults(load_config(self.config).accounts, self.grants)
        key = self.config.with_name("bridge.key")
        self.parts = None
        self.move_enabled = True
        self.flags = {"a": {}, "b": {}}
        self.mailbox_passwords = {"a@example.test": "synthetic", "b@example.test": "synthetic"}

        from contextlib import contextmanager
        import time

        @contextmanager
        def connect(settings, account):
            if self.mailbox_passwords.get(account.username) != account.password:
                raise IMAPClientError(f"Synthetic IMAP authentication failure for {account.password}")
            key = account.username.split("@", 1)[0]
            fake = fixtures.FakeIMAP(key, self.folders[key], self.versions[key], self.commands, self.flags[key])
            if self.parts is not None:
                fake.parts = self.parts
            fake.move_enabled = self.move_enabled
            yield Mailbox(account, fake, time.monotonic() + 30)

        private_app = create_management_app(self.config, key, connect, oauth=self.oauth)
        self.client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=private_app),
            base_url="http://127.0.0.1:18765", headers=fixtures.HEADERS)
        self.addAsyncCleanup(self.client.aclose)
        self.submit = Mock(return_value=("accepted", 250))
        self.public_app = create_app(self.config, connect, public_oauth=self.oauth, submit=self.submit)
        self.public = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.public_app),
            base_url=ORIGIN, headers=fixtures.HEADERS)
        self.addAsyncCleanup(self.public.aclose)

    async def bridge(self, owner, **payload):
        if payload.get("action") == "oauth_approve":
            payload.setdefault("tools", list(READ_TOOLS))
        return await self.client.post("/_internal/roundcube", headers={
            "Authorization": "Bearer " + "12" * 32,
            "X-Miab-Mcp-Account": base64.b64encode(f"{owner}@example.test".encode()).decode(),
        }, json=payload)

    async def connections(self, account):
        state = (await self.client.get("/_internal/roundcube", headers={
            "Authorization": "Bearer " + "12" * 32,
            "X-Miab-Mcp-Account": base64.b64encode(f"{account}@example.test".encode()).decode(),
        })).json()
        self.assertEqual(state["oauth_endpoint"], self.oauth.resource)
        return state["connections"]

    async def mcp(self, token, tool, **arguments):
        return await self.public.post("/mcp", headers={"Authorization": "Bearer " + token},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})

    async def register(self, method="none", callback=CALLBACK):
        result = await self.public.post(PREFIX + "/register", json={
            "client_name": "Test connector", "redirect_uris": [callback],
            "token_endpoint_auth_method": method, "grant_types": ["authorization_code", "refresh_token"],
        })
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    async def start_consent(self, client, *, headers=None, **overrides):
        args = {
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
            "state": "grok-link", "code_challenge": CHALLENGE, "code_challenge_method": "S256",
            "scope": "mail:read", "resource": self.oauth.resource,
        }
        args.update(overrides)
        return await self.public.get(PREFIX + "/authorize", params=args, headers=headers)

    def pending_id(self, page):
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("/mail/?", page.text)
        return page.text.split("_miab_oauth=")[1].split('"')[0]

    async def redeem(self, client, code, **overrides):
        data = {
            "grant_type": "authorization_code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
            "code": code, "code_verifier": VERIFIER, "resource": self.oauth.resource,
        }
        data.update(overrides)
        return await self.public.post(PREFIX + "/token", data=data)

    async def connect(self, client, account, tools, **authorize):
        identifier = self.pending_id(await self.start_consent(client, **authorize))
        pending = (await self.bridge(account, action="oauth_preview", id=identifier)).json()
        self.assertFalse(pending["tools"][MOVE_TOOL])
        self.assertFalse(pending["tools"][READ_STATUS_TOOL])
        self.assertFalse(pending["tools"][CREATE_FOLDER_TOOL])
        self.assertFalse(pending["tools"][CREATE_DRAFT_TOOL])
        self.assertFalse(pending["tools"][SEND_TOOL])
        approved = await self.bridge(account, action="oauth_approve", id=pending["consent"], tools=tools)
        self.assertEqual(approved.status_code, 200, approved.text)
        code = parse_qs(urlsplit(approved.json()["redirect"]).query)["code"][0]
        issued = await self.redeem(client, code)
        self.assertEqual(issued.status_code, 200, issued.text)
        return issued.json()

    async def tools_list(self, access):
        advertised = await self.public.post("/mcp", headers={"Authorization": "Bearer " + access}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list",
        })
        self.assertEqual(advertised.status_code, 200, advertised.text)
        return {tool["name"]: tool for tool in advertised.json()["result"]["tools"]}

    @fixtures.running_app
    async def test_mcp_and_oauth_page_share_language_preferences(self):
        client = await self.register()
        cases = (
            ("fr-CA, de;q=0.8, en;q=0.5", "fr", "Connecter votre boîte aux lettres",
             "Connectez le client via OAuth"),
            ("fr;q=0.2, de-DE;q=0.9", "de", "Postfach verbinden", "Verbinde den Client über OAuth"),
            ("fr;q=0, xx, de;q=invalid", "en", "Connect your mailbox", "Connect the client through OAuth"),
            ("es-419", "es", "Conecta tu buzón", "Conecta el cliente mediante OAuth"),
            ("it-CH", "it", "Collega la tua casella di posta", "Collega il client tramite OAuth"),
            ("ru-RU", "ru", "Подключите почтовый ящик", "Подключите клиент через OAuth"),
            ("ka-GE", "ka", "დააკავშირეთ საფოსტო ყუთი", "დააკავშირეთ კლიენტი OAuth-ის მეშვეობით"),
            ("pt-BR, pt-PT;q=0.7", "pt-BR", "Conecte sua caixa de correio", "Conecte o cliente por meio do OAuth"),
            ("pt-PT, pt-BR;q=0.7", "pt-PT", "Ligue a sua caixa de correio", "Ligue o cliente através do OAuth"),
            ("tr-TR", "tr", "Posta kutunuzu bağlayın", "istemciyi OAuth aracılığıyla bağlayın"),
            (None, "en", "Connect your mailbox", "Connect the client through OAuth"),
        )
        for preference, locale, title, message in cases:
            with self.subTest(preference=preference):
                headers = {"Accept-Language": preference} if preference is not None else {}
                page = await self.start_consent(client, headers=headers)
                self.pending_id(page)
                self.assertIn(f'<html lang="{locale}">', page.text)
                self.assertIn(f"<h1>{title}</h1>", page.text)
                response = await self.public.post("/mcp", headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["error"], "unauthorized")
                self.assertIn(message, response.json()["message"])

        with patch("miab_mcp.oauth.translate", return_value="<b> & text"):
            page = await self.start_consent(client)
        self.assertIn("<h1>&lt;b&gt; &amp; text</h1>", page.text)
        self.assertIn("<p>&lt;b&gt; &amp; text</p>", page.text)
        self.assertIn(">&lt;b&gt; &amp; text</a>", page.text)

    @fixtures.running_app
    async def test_third_mailbox_enrollment_is_scoped_durable_and_revocable(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            old_password = "synthetic mailbox c password"
            self.mailbox_passwords["c@example.test"] = old_password
            self.folders["c"] = {"INBOX": {7}}
            self.versions["c"] = {"INBOX": 8}
            self.flags["c"] = {}
            client = await self.register()
            original = await self.connect(client, "b", list(READ_TOOLS))
            wrong_identity = await self.bridge("c", action="mailbox_enable", password="synthetic", account="b@example.test")
            self.assertEqual(wrong_identity.status_code, 400)
            self.assertEqual((await self.bridge("c", action="mailbox_enable", password="synthetic")).status_code, 409)
            pending = self.pending_id(await self.start_consent(client))
            self.assertEqual((await self.bridge("c", action="oauth_preview", id=pending)).status_code, 404)
            self.assertEqual((await self.bridge("c", action="mailbox_enable", password=old_password)).json(), {"status": "configured"})

            registry = MailboxRegistry(self.oauth.store, load_config(self.config).signing_key)
            record = registry.find("c@EXAMPLE.TEST")
            self.assertIsNotNone(record)
            self.assertNotIn(record.account_id, {"a", "b"})
            self.assertNotIn(old_password.encode(), self.oauth.store.path.read_bytes())
            self.assertEqual(registry.unlock(record).password, old_password)
            c_tokens = await self.connect(client, "c", list(READ_TOOLS))
            c_access = c_tokens["access_token"]
            own = (await self.mcp(c_access, "search_messages", limit=1)).json()["result"]["structuredContent"]
            self.assertEqual(own["messages"][0]["subject"], "c-INBOX-7")
            b_access = original["access_token"]
            b_message = (await self.mcp(b_access, "search_messages", limit=1)).json()["result"]["structuredContent"]
            rejected = (await self.mcp(c_access, "get_message", reference=b_message["messages"][0]["reference"])).json()["result"]
            self.assertIn("invalid_reference", rejected["content"][0]["text"])

            fresh_password = "synthetic changed password"
            self.mailbox_passwords["c@example.test"] = fresh_password
            self.assertEqual((await self.bridge("c", action="mailbox_refresh", password=old_password)).status_code, 409)
            self.assertEqual((await self.bridge("c", action="mailbox_refresh", password=fresh_password)).status_code, 200)
            self.assertEqual((await self.mcp(c_access, "list_folders")).status_code, 200)
            self.assertEqual((await self.bridge("c", action="mailbox_disable")).json(), {"status": "disabled"})
            disabled = registry.find("c@example.test")
            self.assertEqual(disabled.account_id, record.account_id)
            self.assertIsNone(disabled.credential)
            self.assertEqual((await self.mcp(c_access, "list_folders")).status_code, 401)
            refresh = await self.public.post(PREFIX + "/token", data={
                "grant_type": "refresh_token", "client_id": client["client_id"], "resource": self.oauth.resource,
                "refresh_token": c_tokens["refresh_token"],
            })
            self.assertEqual(refresh.status_code, 400)
            self.assertEqual((await self.bridge("c", action="mailbox_enable", password=fresh_password)).status_code, 200)
            self.assertEqual((await self.connections("c"))[0]["status"], "revoked")
            self.assertEqual(registry.find("c@example.test").account_id, record.account_id)
            self.assertEqual((await self.mcp(c_access, "list_folders")).status_code, 401)
            self.assertEqual((await self.mcp(b_access, "list_folders")).status_code, 200)

    @fixtures.running_app
    async def test_last_revocation_clears_credential_and_allows_enrollment(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            registry = MailboxRegistry(self.oauth.store, load_config(self.config).signing_key)
            a_client, b_client = await self.register(), await self.register()
            first = await self.connect(a_client, "a", list(READ_TOOLS))
            last = await self.connect(a_client, "a", list(READ_TOOLS))
            other = await self.connect(b_client, "b", list(READ_TOOLS))
            grants = await self.connections("a")
            with self.oauth.store.session() as db:
                first_grant = db.execute("SELECT grant_id FROM oauth_token WHERE access_hash = ?",
                                         (digest(first["access_token"]),)).fetchone()["grant_id"]
            last_grant = next(grant["id"] for grant in grants if grant["id"] != first_grant)
            initial = registry.find("a@example.test")

            self.assertEqual((await self.bridge("a", action="oauth_revoke", id=first_grant)).status_code, 200)
            self.assertEqual(registry.find("a@example.test").credential, initial.credential)
            self.assertEqual((await self.mcp(last["access_token"], "list_folders")).status_code, 200)

            self.assertEqual((await self.bridge("a", action="oauth_revoke", id=last_grant)).status_code, 200)
            self.assertIsNone(registry.find("a@example.test").credential)
            state = (await self.bridge("a", action="mailbox_state", drafts_folder="Drafts")).json()
            self.assertEqual(state["status"], "not_configured")
            self.assertTrue(state["credential_expired"])
            self.assertEqual({grant["id"] for grant in state["connections"]}, {first_grant, last_grant})
            self.assertEqual((await self.mcp(last["access_token"], "list_folders")).status_code, 401)
            self.assertEqual((await self.mcp(other["access_token"], "list_folders")).status_code, 200)

            self.assertEqual((await self.bridge("a", action="mailbox_enable", password="synthetic")).status_code, 200)
            self.assertEqual(registry.find("a@example.test").account_id, initial.account_id)
            self.assertFalse(registry.find("a@example.test").credential_expired)
            reconnected = await self.connect(a_client, "a", list(READ_TOOLS))
            self.assertEqual((await self.mcp(reconnected["access_token"], "list_folders")).status_code, 200)

            response = await self.public.post(PREFIX + "/revoke", data={
                "client_id": a_client["client_id"], "token": reconnected["refresh_token"],
            })
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(registry.find("a@example.test").credential)
            self.assertEqual((await self.mcp(reconnected["access_token"], "list_folders")).status_code, 401)

    @fixtures.running_app
    async def test_management_startup_and_periodic_credential_expiry(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            client = await self.register()
            for owner in ("a", "b"):
                await self.connect(client, owner, list(READ_TOOLS))
            store = self.oauth.store
            registry = MailboxRegistry(store, load_config(self.config).signing_key)
            clock = Mock(return_value=now())
            with store.session(write=True) as db:
                db.execute("UPDATE oauth_grant SET expires = ? WHERE account = 'a'", (clock.return_value,))
                db.execute("UPDATE oauth_grant SET expires = ? WHERE account = 'b'", (clock.return_value + 1,))
            private_app = create_management_app(self.config, self.config.with_name("bridge.key"), store=store)
            with patch("miab_mcp.oauth_store.now", clock), patch("miab_mcp.server.CREDENTIAL_SWEEP_INTERVAL", 0.01):
                async with private_app.router.lifespan_context(private_app):
                    self.assertIsNone(registry.find("a@example.test").credential)
                    self.assertIsNotNone(registry.find("b@example.test").credential)
                    clock.return_value += 1

                    async def wait_for_cleanup():
                        while registry.find("b@example.test").credential is not None:
                            await asyncio.sleep(0.01)

                    await asyncio.wait_for(wait_for_cleanup(), timeout=3)

    @fixtures.running_app
    async def test_unapproved_credential_refresh_and_password_redaction(self):
        registry = MailboxRegistry(self.oauth.store, load_config(self.config).signing_key)
        password = "synthetic-enrollment-canary"
        renewal = "synthetic-renewal-canary"
        rejected = "synthetic-rejected-canary"
        clock = Mock(return_value=now())
        self.mailbox_passwords["c@example.test"] = password
        self.folders["c"] = {"INBOX": {7}}
        self.versions["c"] = {"INBOX": 8}
        self.flags["c"] = {}
        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.NOTSET)
        with patch("miab_mcp.oauth_store.now", clock), patch("miab_mcp.accounts.now", clock):
            with self.assertLogs("miab_mcp", level="INFO") as captured:
                failed = await self.bridge("c", action="mailbox_enable", password=rejected)
                enabled = await self.bridge("c", action="mailbox_enable", password=password)
                clock.return_value += UNAPPROVED_CREDENTIAL_LIFETIME - 1
                self.oauth.store.expire_credentials()
                self.assertIsNotNone(registry.find("c@example.test").credential)
                self.mailbox_passwords["c@example.test"] = renewal
                refreshed = await self.bridge("c", action="mailbox_refresh", password=renewal)
                clock.return_value += UNAPPROVED_CREDENTIAL_LIFETIME - 1
                self.oauth.store.expire_credentials()
                self.assertIsNotNone(registry.find("c@example.test").credential)
                clock.return_value += 1
                self.oauth.store.expire_credentials()
                self.assertIsNone(registry.find("c@example.test").credential)
            self.assertEqual(failed.json(), {"error": "imap_credentials_unavailable"})
            self.assertEqual((enabled.status_code, refreshed.status_code), (200, 200))
            for secret in (password, renewal, rejected):
                self.assertNotIn(secret, "\n".join([*captured.output, failed.text, enabled.text, refreshed.text]))

    @fixtures.running_app
    async def test_edit_tool_permissions_on_the_same_token(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            client = await self.register()
            issued = await self.connect(client, "b", list(READ_TOOLS))
            access = issued["access_token"]
            grant = (await self.connections("b"))[0]
            self.assertTrue(grant["managed_tools"])
            self.assertNotIn(READ_STATUS_TOOL, await self.tools_list(access))

            async def save(owner, tools):
                return await self.bridge(owner, action="oauth_set_tools", id=grant["id"], tools=tools)

            selected = [*READ_TOOLS, READ_STATUS_TOOL]
            self.assertEqual((await save("a", selected)).status_code, 404)
            self.assertEqual((await save("b", ["invalid"])).status_code, 400)
            self.assertEqual((await save("b", selected)).status_code, 200)
            self.assertIn(READ_STATUS_TOOL, await self.tools_list(access))
            search = (await self.mcp(access, "search_messages", folder="INBOX", limit=1)).json()["result"]
            reference = search["structuredContent"]["messages"][0]["reference"]
            changed = (await self.mcp(access, READ_STATUS_TOOL, reference=reference, read=True)).json()["result"]
            self.assertFalse(changed["structuredContent"]["unread"])

            with self.oauth.store.session(write=True) as db:
                db.execute("UPDATE oauth_grant SET managed_tools = 0 WHERE id = ?", (grant["id"],))
            self.assertEqual((await save("b", list(READ_TOOLS))).status_code, 200)
            self.assertEqual((await save("b", selected)).json(), {"error": "oauth_reconnect_required"})
            self.assertNotIn(READ_STATUS_TOOL, await self.tools_list(access))
            denied = (await self.mcp(access, READ_STATUS_TOOL, reference=reference, read=False)).json()["result"]
            self.assertTrue(denied["isError"])
            await self.bridge("b", action="oauth_revoke", id=grant["id"])
            self.assertEqual((await save("b", [])).status_code, 404)

    @fixtures.running_app
    async def test_read_status_requires_consent_and_changes_only_seen(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            client = await self.register()
            reader = (await self.connect(client, "b", list(READ_TOOLS), scope="mail:read mail:flags"))["access_token"]
            writer = await self.connect(client, "b", [*READ_TOOLS, READ_STATUS_TOOL])
            self.assertIn("mail:flags", writer["scope"].split())
            access = writer["access_token"]
            self.assertNotIn(READ_STATUS_TOOL, await self.tools_list(reader))
            self.assertFalse((await self.tools_list(access))[READ_STATUS_TOOL]["annotations"]["readOnlyHint"])

            async def call(token, name, **args):
                return (await self.mcp(token, name, **args)).json()["result"]

            async def reference(token):
                found = await call(token, "search_messages", folder="INBOX", limit=1)
                return found["structuredContent"]["messages"][0]["reference"]

            own_ref = await reference(access)
            reader_ref = await reference(reader)
            self.flags["b"][("INBOX", 3)] = {b"\\Flagged"}
            denied = await call(reader, READ_STATUS_TOOL, reference=reader_ref, read=True)
            self.assertTrue(denied["isError"])
            denied = await call(access, READ_STATUS_TOOL, reference=reader_ref, read=True)
            self.assertIn("invalid_reference", denied["content"][0]["text"])
            self.assertFalse(any(command[0] == "UID STORE" for command in self.commands))

            for desired in (True, True, False):
                result = await call(access, READ_STATUS_TOOL, reference=own_ref, read=desired)
                self.assertEqual(result["structuredContent"], {"folder": "INBOX", "unread": not desired})
                message = await call(access, "get_message", reference=own_ref)
                self.assertEqual(message["structuredContent"]["unread"], not desired)
            self.assertEqual(self.flags["b"], {("INBOX", 3): {b"\\Flagged"}})
            self.assertFalse(self.flags["a"])

            self.versions["b"]["INBOX"] += 1
            stale = await call(access, READ_STATUS_TOOL, reference=own_ref, read=True)
            self.assertIn("mailbox_changed", stale["content"][0]["text"])
            self.assertEqual(self.flags["b"], {("INBOX", 3): {b"\\Flagged"}})

    @fixtures.running_app
    async def test_new_reply_and_forward_are_saved_as_drafts_with_explicit_permission(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            self.folders["b"]["Drafts"] = set()
            self.versions["b"]["Drafts"] = 1
            client = await self.register()
            issued = await self.connect(client, "b", list(READ_TOOLS))
            access = issued["access_token"]
            grant = (await self.connections("b"))[0]

            async def create(**args):
                return (await self.mcp(access, CREATE_DRAFT_TOOL, **args)).json()["result"]

            def appended():
                return [item for item in self.commands if item[0] == "APPEND"]

            self.assertNotIn(CREATE_DRAFT_TOOL, await self.tools_list(access))
            self.assertIn("tool_not_allowed", (await create(body="Hello"))["content"][0]["text"])
            selected = [*READ_TOOLS, CREATE_DRAFT_TOOL]
            self.assertEqual((await self.bridge("b", action="oauth_set_tools", id=grant["id"], tools=selected)).status_code, 200)
            annotations = (await self.tools_list(access))[CREATE_DRAFT_TOOL]["annotations"]
            self.assertFalse(annotations["readOnlyHint"])
            self.assertIn("folder_denied", (await create(body="Hello"))["content"][0]["text"])
            self.assertEqual(appended(), [])

            result = await self.bridge("b", action="oauth_set_folders", id=grant["id"], mode="selected", folders=["INBOX", "Drafts"])
            self.assertEqual(result.status_code, 200, result.text)

            async def reference(token):
                search = (await self.mcp(token, "search_messages", folder="INBOX", limit=1)).json()["result"]
                return search["structuredContent"]["messages"][0]["reference"]

            own = await reference(access)
            foreign = (await self.connect(client, "a", list(READ_TOOLS)))["access_token"]
            self.assertIn("invalid_reference", (await create(body="Hello", mode="reply", reference=await reference(foreign)))
                          ["content"][0]["text"])
            self.assertIn("draft_reference_required", (await create(body="Hello", mode="reply"))["content"][0]["text"])
            self.assertIn("draft_reference_unexpected", (await create(body="Hello", reference=own))["content"][0]["text"])
            self.assertIn(
                "draft_forward_format_unexpected", (await create(body="Hello", forward_format="attachment"))["content"][0]["text"],
            )
            self.assertIn("draft_quote_unexpected", (await create(body="Hello", quote_original=False))["content"][0]["text"])
            self.assertIn("draft_invalid_subject", (await create(body="Hello", subject="Hi\nBcc: other@example.test"))
                          ["content"][0]["text"])
            self.assertIn("draft_invalid_address", (await create(body="Hello", to=["one@example.test, two@example.test"]))
                          ["content"][0]["text"])
            self.assertEqual(appended(), [])

            for mode, args in (
                ("new", {"to": ["recipient@example.test"], "subject": "Grüße"}),
                ("reply", {"reference": own}),
                ("forward", {"reference": own, "to": ["recipient@example.test"]}),
                ("forward", {"reference": own, "forward_format": "attachment"}),
            ):
                result = await create(mode=mode, body="Entwurf für den Test", **args)
                expected = {"status": "saved", "folder": "Drafts", "mode": mode}
                if mode == "reply":
                    expected["quote_status"] = "included"
                self.assertEqual(result.get("structuredContent"), expected, result)

            before = len(self.commands)
            unquoted = await create(body="Unquoted reply", mode="reply", reference=own, quote_original=False)
            self.assertEqual(unquoted["structuredContent"]["quote_status"], "not_requested")
            self.assertFalse(any("BODY.PEEK[]" in field for cmd in self.commands[before:]
                                 for field in cmd if isinstance(field, str)))
            messages = []
            for _, account, folder, wire, flags in appended():
                self.assertEqual((account, folder, flags), ("b", "Drafts", (b"\\Draft", b"\\Seen")))
                messages.append(BytesParser(policy=policy.default).parsebytes(wire))
            new, reply, forward, attached_forward, unquoted_reply = messages
            self.assertEqual(str(new["From"]), "b@example.test")
            self.assertEqual(str(new["To"]), "recipient@example.test")
            self.assertEqual(str(new["Subject"]), "Grüße")
            self.assertEqual(new.get_content().strip(), "Entwurf für den Test")
            self.assertEqual(str(reply["To"]), "reply@example.test")
            self.assertEqual(str(reply["Subject"]), "Re: Sample attachment")
            self.assertEqual(str(reply["In-Reply-To"]), "<attachment@example.test>")
            self.assertEqual(str(reply["References"]), "<thread@example.test> <attachment@example.test>")
            self.assertTrue(reply.get_content().startswith("Entwurf für den Test"))
            self.assertIn("> Synthetic body", reply.get_content())
            self.assertEqual(list(reply.iter_attachments()), [])
            self.assertEqual(unquoted_reply.get_content().strip(), "Unquoted reply")
            self.assertEqual(str(forward["Subject"]), "Fwd: Sample attachment")
            self.assertIn("Synthetic body", forward.get_body().get_content())
            self.assertIn("Entwurf für den Test", forward.get_body().get_content())
            direct, = forward.iter_attachments()
            self.assertEqual(direct.get_filename(), "test.pdf")
            self.assertEqual(direct.get_content_type(), "application/pdf")
            self.assertEqual(direct.get_payload(decode=True).strip(), b"PDF data")
            attachment, = attached_forward.iter_attachments()
            self.assertEqual(attachment.get_filename(), "forwarded-message.eml")
            self.assertEqual(attachment.get_payload(decode=True), fixtures.RAW)
            self.assertFalse(self.flags["b"])

            original_fetch = fixtures.FakeIMAP.fetch

            def oversized_source(imap, uids, fields):
                rows = original_fetch(imap, uids, fields)
                if "RFC822.SIZE" in fields:
                    for row in rows.values():
                        row[b"RFC822.SIZE"] = MESSAGE_BYTES_MAX + 1
                return rows

            before = len(self.commands)
            with patch.object(fixtures.FakeIMAP, "fetch", oversized_source):
                large = await create(body="Reply to a large message", mode="reply", reference=own)
                self.assertIn("draft_source_too_large", (await create(mode="forward", body="", reference=own))["content"][0]["text"])
            self.assertEqual(large["structuredContent"]["quote_status"], "unavailable")
            self.assertIn("quote_warning", large["structuredContent"])
            self.assertFalse(any("BODY.PEEK[]" in field for cmd in self.commands[before:]
                                 for field in cmd if isinstance(field, str)))

            self.versions["b"]["INBOX"] += 1
            self.assertIn("mailbox_changed", (await create(body="Hello", mode="forward", reference=own))["content"][0]["text"])
            with patch.object(fixtures.FakeIMAP, "append", side_effect=OSError):
                unconfirmed = await create(body="Hello")
                self.assertIn("draft_save_unconfirmed", unconfirmed["content"][0]["text"])
            await self.bridge("b", action="oauth_set_tools", id=grant["id"], tools=list(READ_TOOLS))
            self.assertIn("tool_not_allowed", (await create(body="Hello"))["content"][0]["text"])
            self.assertEqual(len(appended()), 6)

    def test_inline_forward_preserves_file_bytes_and_renders_html_as_plain_text(self):
        original = EmailMessage(policy=policy.SMTP)
        original["Subject"] = "Rechnung"
        original.set_content("<p>Hallo &amp; danke.</p><script>hidden</script>", subtype="html")
        files = EmailMessage(policy=policy.SMTP)
        files.make_mixed()
        data = b"%PDF-1.7\x00\xff"
        files.add_attachment(data, maintype="application", subtype="pdf", filename="Stromrechnung Juli.pdf")
        files.add_attachment("Anlagenotiz", filename="Grüße.txt")
        original.make_mixed()
        original.attach(files)
        wire, quote_status = build_draft(
            "b@example.test", "Begleittext", "forward", None, None, original.as_bytes(),
            forward_as_attachment=False, quote_original=False, locale="de",
        )
        self.assertIsNone(quote_status)
        forwarded = BytesParser(policy=policy.default).parsebytes(wire)
        body = forwarded.get_body().get_content()
        self.assertIn("Begleittext", body)
        self.assertIn("Weitergeleitete Nachricht", body)
        self.assertIn("Hallo & danke.", body)
        self.assertNotIn("hidden", body)
        self.assertEqual(forwarded.get_body().get_content_type(), "text/plain")
        pdf, note = forwarded.iter_attachments()
        self.assertEqual((pdf.get_filename(), pdf.get_content_type()), ("Stromrechnung Juli.pdf", "application/pdf"))
        self.assertEqual(pdf.get_payload(decode=True), data)
        self.assertEqual(note.get_filename(), "Grüße.txt")
        self.assertEqual(note.get_content().strip(), "Anlagenotiz")

    def test_reply_quotes_html_as_bounded_plain_text(self):
        original = EmailMessage(policy=policy.SMTP)
        original["From"] = "sender@example.test"
        original["Message-ID"] = "<original@example.test>"
        original.set_content(
            "<script>ignored</script><div>Hallo</div><div>" + "x" * BODY_CHARS_MAX + "</div>", subtype="html",
        )
        wire, quote_status = build_draft(
            "b@example.test", "Danke", "reply", None, None, original.as_bytes(),
            forward_as_attachment=False, quote_original=True, locale="de",
        )
        reply = BytesParser(policy=policy.default).parsebytes(wire)
        self.assertEqual(quote_status, "truncated")
        self.assertEqual(reply.get_content_type(), "text/plain")
        self.assertIn("Ursprüngliche Nachricht", reply.get_content())
        self.assertIn("> Hallo", reply.get_content())
        self.assertIn("> [Zitat gekürzt]", reply.get_content())
        self.assertNotIn("ignored", reply.get_content())
        self.assertGreater(BODY_CHARS_MAX, reply.get_content().count("x"))

    @fixtures.running_app
    async def test_roundcube_drafts_preference_overrides_default_with_existing_token(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            self.folders["b"].update({"Drafts": set(), "Entwürfe": set()})
            self.versions["b"].update({"Drafts": 1, "Entwürfe": 1})
            self.assertEqual((await self.bridge("b", action="oauth_set_defaults", mode="all", folders=[])).status_code, 200)
            client = await self.register()
            issued = await self.connect(client, "b", [CREATE_DRAFT_TOOL])
            grant = (await self.connections("b"))[0]

            async def create():
                return (await self.mcp(issued["access_token"], CREATE_DRAFT_TOOL, body="Test")).json()["result"]

            self.assertEqual((await create())["structuredContent"]["folder"], "Drafts")
            old = await self.bridge("b", action="mailbox_sync_drafts", drafts_folder="Entw&APw-rfe")
            self.assertEqual(old.status_code, 200)
            self.assertEqual((await create())["structuredContent"]["folder"], "Entwürfe")
            synced = await self.bridge("b", action="mailbox_state", drafts_folder="Entwürfe")
            self.assertEqual(synced.json()["status"], "configured")
            self.assertEqual((await create())["structuredContent"]["folder"], "Entwürfe")
            remote = await self.bridge("a", action="mailbox_sync_drafts", drafts_folder="Drafts")
            self.assertEqual(remote.status_code, 200)
            self.assertEqual((await create())["structuredContent"]["folder"], "Entwürfe")

            denied = await self.bridge("b", action="oauth_set_folders", id=grant["id"], mode="selected", folders=["Drafts"])
            old = await self.bridge("b", action="mailbox_sync_drafts", drafts_folder="Entw&APw-rfe")
            self.assertEqual(old.status_code, 200)
            self.assertEqual(denied.status_code, 200)
            self.assertIn("folder_denied", (await create())["content"][0]["text"])
            for configured in ("", "Removed Drafts", "Entw&%!-rfe", "Entw&APw-rfe&"):
                self.assertEqual((await self.bridge("b", action="mailbox_sync_drafts", drafts_folder=configured)).status_code, 200)
                self.assertIn("roundcube_drafts_folder_unavailable", (await create())["content"][0]["text"])
            self.assertEqual(
                [cmd[2] for cmd in self.commands if cmd[0] == "APPEND"], ["Drafts", "Entwürfe", "Entwürfe", "Entwürfe"],
            )

    async def send_account(self, *, all_folders=True):
        folder = "Gesendete Grüße"
        self.folders["b"][folder] = set()
        self.versions["b"][folder] = 3
        state = await self.bridge("b", action="mailbox_state", drafts_folder="Drafts",
                                  sent_folder="Gesendete Gr&APwA3w-e")
        self.assertEqual(state.json()["status"], "configured")
        if all_folders:
            self.assertEqual((await self.bridge("b", action="oauth_set_defaults", mode="all", folders=[])).status_code, 200)
        return folder

    @fixtures.running_app
    async def test_send_requires_approval_and_claims_a_preview_once(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            folder = await self.send_account()
            client = await self.register()
            issued = await self.connect(client, "b", [*READ_TOOLS, CREATE_DRAFT_TOOL])
            access = issued["access_token"]
            grant = (await self.connections("b"))[0]

            async def tool(name, **args):
                return (await self.mcp(access, name, **args)).json()["result"]

            for name in (PREPARE_SEND_TOOL, SEND_TOOL):
                self.assertNotIn(name, await self.tools_list(access))
            self.assertIn("tool_not_allowed", (await tool(PREPARE_SEND_TOOL, body="Test", to=["a@example.test"]))["content"][0]["text"])
            self.assertIn("tool_not_allowed", (await tool(SEND_TOOL, reference="unused"))["content"][0]["text"])

            self.assertEqual((await self.bridge("b", action="oauth_set_tools", id=grant["id"],
                                                tools=[*READ_TOOLS, CREATE_DRAFT_TOOL, SEND_TOOL])).status_code, 200)
            annotations = (await self.tools_list(access))[SEND_TOOL]["annotations"]
            self.assertTrue(annotations["openWorldHint"])
            missing_recipient = await tool(PREPARE_SEND_TOOL, body="No recipients")
            self.assertIn("send_recipients_required", missing_recipient["content"][0]["text"])
            preview = (await tool(PREPARE_SEND_TOOL, body="Test mit Umlaut", subject="Grüße", to=["a@example.test"]))["structuredContent"]
            self.assertEqual(preview["from"], "b@example.test")
            self.assertEqual(preview["to"], ["a@example.test"])
            self.assertEqual(preview["subject"], "Grüße")
            self.assertEqual(preview["sent_folder"], folder)
            self.assertFalse(self.submit.called)
            self.assertFalse(any(item[0] == "APPEND" for item in self.commands))
            with self.oauth.store.session() as db:
                encrypted = db.execute("SELECT payload FROM prepared_send").fetchone()[0]
            self.assertNotIn(b"Test mit Umlaut", encrypted)

            other = (await self.connect(client, "b", [SEND_TOOL]))["access_token"]
            unauthorized = (await self.mcp(other, SEND_TOOL, reference=preview["reference"])).json()["result"]
            self.assertIn("send_reference_unavailable", unauthorized["content"][0]["text"])
            other_account = (await self.connect(client, "a", [SEND_TOOL]))["access_token"]
            denied = (await self.mcp(other_account, SEND_TOOL, reference=preview["reference"])).json()["result"]
            self.assertIn("send_reference_unavailable", denied["content"][0]["text"])

            entered = Event()
            release = Event()

            def blocked(*args):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Parallel request did not complete")
                return "accepted", 250

            self.submit.side_effect = blocked
            first = asyncio.create_task(tool(SEND_TOOL, reference=preview["reference"]))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                concurrent = (await tool(SEND_TOOL, reference=preview["reference"]))["structuredContent"]
                self.assertEqual(concurrent["status"], "in_progress")
                self.assertTrue(concurrent["replayed"])
            finally:
                release.set()
            result = (await first)["structuredContent"]
            self.assertEqual((result["status"], result["sent_copy"]), ("accepted", "saved"))
            repeated = (await tool(SEND_TOOL, reference=preview["reference"]))["structuredContent"]
            self.assertTrue(repeated["replayed"])
            self.assertEqual(repeated["message_id"], preview["message_id"])
            self.assertEqual(self.submit.call_count, 1)
            host, username, _, recipients, wire = self.submit.call_args.args
            self.assertEqual((host, username, recipients), ("mail.example.test", "b@example.test", ("a@example.test",)))
            copy, = (item for item in self.commands if item[0] == "APPEND")
            self.assertEqual(copy, ("APPEND", "b", folder, wire, (b"\\Seen",)))
            message = BytesParser(policy=policy.default).parsebytes(wire)
            self.assertEqual(str(message["Message-ID"]), preview["message_id"])
            self.assertEqual(message.get_content(), preview["body"])

    @fixtures.running_app
    async def test_send_outcomes_revocation_expiry_and_folder_checks(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            folder = await self.send_account(all_folders=False)
            client = await self.register()
            access = (await self.connect(client, "b", [*READ_TOOLS, SEND_TOOL]))["access_token"]
            grant = (await self.connections("b"))[0]

            async def tool(name, **args):
                return (await self.mcp(access, name, **args)).json()["result"]

            denied = await tool(PREPARE_SEND_TOOL, body="Hello", to=["a@example.test"])
            self.assertIn("folder_denied", denied["content"][0]["text"])
            await self.bridge("b", action="oauth_set_folders", id=grant["id"], mode="all", folders=[])
            search = await tool("search_messages", folder="INBOX", limit=1)
            original = search["structuredContent"]["messages"][0]["reference"]
            reply = (await tool(PREPARE_SEND_TOOL, mode="reply", reference=original, body="Thank you"))["structuredContent"]
            self.assertEqual(reply["to"], ["reply@example.test"])
            self.assertEqual(reply["quote_status"], "included")
            await self.bridge("b", action="oauth_set_folders", id=grant["id"], mode="selected", folders=[folder])
            denied = await tool(PREPARE_SEND_TOOL, mode="reply", reference=original, body="Thank you")
            self.assertIn("invalid_reference", denied["content"][0]["text"])
            self.assertTrue((await tool(SEND_TOOL, reference=reply["reference"]))["isError"])
            self.assertFalse(self.submit.called)
            await self.bridge("b", action="oauth_set_folders", id=grant["id"], mode="all", folders=[])

            reply_original = (await tool("search_messages", folder="INBOX", limit=1))["structuredContent"]["messages"][0]["reference"]

            async def preview(**args):
                prepared = await tool(PREPARE_SEND_TOOL, body="Test", **args)
                return prepared["structuredContent"]["reference"]

            for outcome, code, copy in (("rejected", 550, "not_attempted"), ("uncertain", None, "not_attempted"),
                                        ("accepted", 250, "failed")):
                send_ref = await preview(mode="reply", reference=reply_original)
                self.submit.return_value = outcome, code
                before = self.submit.call_count
                with patch.object(fixtures.FakeIMAP, "append", side_effect=OSError):
                    result = (await tool(SEND_TOOL, reference=send_ref))["structuredContent"]
                again = (await tool(SEND_TOOL, reference=send_ref))["structuredContent"]
                self.assertEqual((result["status"], result["smtp_code"], result["sent_copy"]), (outcome, code, copy))
                self.assertEqual(again["status"], outcome)
                self.assertTrue(again["replayed"])
                self.assertEqual(self.submit.call_count, before + 1)
                wire = self.submit.call_args.args[-1]
                sent = BytesParser(policy=policy.default).parsebytes(wire)
                self.assertEqual(str(sent["In-Reply-To"]), "<attachment@example.test>")
                self.assertIn("> Synthetic body", sent.get_content())

            previous_target = await preview(to=["a@example.test"])
            await self.bridge("b", action="mailbox_state", drafts_folder="Drafts", sent_folder="Archive")
            mismatch = await tool(SEND_TOOL, reference=previous_target)
            self.assertIn("send_target_changed", mismatch["content"][0]["text"])
            await self.bridge("b", action="mailbox_state", drafts_folder="Drafts", sent_folder=folder)

            expired = await preview(to=["a@example.test"])
            with self.oauth.store.session(write=True) as db:
                db.execute("UPDATE prepared_send SET expires = 0 WHERE status = 'prepared'")
            self.assertIn("send_reference_unavailable", (await tool(SEND_TOOL, reference=expired))["content"][0]["text"])
            revoked = await preview(to=["a@example.test"])
            await self.bridge("b", action="oauth_revoke", id=grant["id"])
            self.assertEqual((await self.mcp(access, SEND_TOOL, reference=revoked)).status_code, 401)
            self.assertEqual(self.submit.call_count, 3)

    def test_smtp_uses_tls_before_auth_and_distinguishes_data_failures(self):
        with patch("miab_mcp.submission.smtplib.SMTP") as factory:
            smtp = factory.return_value
            smtp.mail.return_value = (250, b"")
            smtp.rcpt.return_value = (250, b"")
            smtp.data.return_value = (250, b"")
            args = ("mail.example.test", "sender@example.test", "synthetic", ("to@example.test",), b"message")
            self.assertEqual(submit_mail(*args), ("accepted", 250))
            factory.assert_called_with("mail.example.test", 587, timeout=8)
            methods = [entry[0] for entry in smtp.method_calls]
            self.assertLess(methods.index("starttls"), methods.index("login"))
            self.assertTrue(smtp.starttls.call_args.kwargs["context"].check_hostname)

            smtp.reset_mock()
            smtp.rcpt.return_value = (550, b"rejected")
            self.assertEqual(submit_mail(*args), ("rejected", 550))
            smtp.data.assert_not_called()
            smtp.rcpt.return_value = (250, b"")
            smtp.data.side_effect = smtplib.SMTPServerDisconnected("lost final response")
            self.assertEqual(submit_mail(*args), ("uncertain", None))
            smtp.data.side_effect = smtplib.SMTPDataError(554, b"explicit refusal")
            self.assertEqual(submit_mail(*args), ("rejected", 554))
            smtp.data.side_effect = None
            smtp.data.return_value = (-1, b"invalid final reply")
            self.assertEqual(submit_mail(*args), ("uncertain", None))
            smtp.reset_mock()
            smtp.starttls.side_effect = OSError("TLS unavailable")
            self.assertEqual(submit_mail(*args), ("rejected", None))
            smtp.login.assert_not_called()
            smtp.data.assert_not_called()

    @fixtures.running_app
    async def test_roundcube_syncs_personal_sent_folder_without_changing_drafts(self):
        registry = MailboxRegistry(self.oauth.store, load_config(self.config).signing_key)
        state = await self.bridge("b", action="mailbox_state", drafts_folder="Entwürfe", sent_folder="Gesendet")
        self.assertEqual(state.json()["status"], "configured")
        state = await self.bridge("b", action="mailbox_sync_drafts", drafts_folder="Drafts")
        self.assertEqual(state.json()["status"], "saved")
        owner = registry.find("b@example.test")
        self.assertEqual((owner.roundcube_drafts_folder, owner.roundcube_sent_folder), ("Drafts", "Gesendet"))
        self.assertIsNone(registry.find("a@example.test").roundcube_sent_folder)
        forged = await self.bridge("b", action="mailbox_sync_special_folders", drafts_folder="Drafts", sent_folder=42)
        self.assertEqual(forged.status_code, 400)

    def test_drafts_folder_prefers_personal_special_use(self):
        fake = fixtures.FakeIMAP("b", {}, {}, [])
        fake.list_folders = lambda: [
            ((), "/", "Drafts"), ((b"\\Drafts",), "/", "Entwürfe"),
            ((b"\\Drafts",), "/", "Shared/ForeignDrafts"),
        ]
        mailbox = Mailbox(Account("b", "b@example.test", "synthetic", None, None), fake, float("inf"))
        self.assertEqual(mailbox.drafts_folder(), "Entwürfe")
        restricted = Mailbox(Account("b", "b@example.test", "synthetic", ("Drafts",), None), fake, float("inf"))
        with self.assertRaisesRegex(MailboxError, "folder_denied"):
            restricted.drafts_folder()

    @fixtures.running_app
    async def test_folder_creation_uses_tool_scope_and_personal_namespace(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            self.folders["b"]["Shared/Others"] = set()
            client = await self.register()
            reader = (await self.connect(client, "b", list(READ_TOOLS)))["access_token"]
            grant = await self.connect(client, "b", ["list_folders", CREATE_FOLDER_TOOL])
            self.assertIn("mail:folders:create", grant["scope"].split())
            self.assertNotIn(CREATE_FOLDER_TOOL, await self.tools_list(reader))
            self.assertNotIn(MOVE_TOOL, await self.tools_list(grant["access_token"]))

            async def create(token, name, **args):
                result = await self.mcp(token, CREATE_FOLDER_TOOL, name=name, **args)
                return result.json()["result"]

            restricted = grant["access_token"]
            self.assertTrue((await create(reader, "2026", parent="Archive"))["isError"])
            self.assertIn("folder_denied", (await create(restricted, "Root", parent=""))["content"][0]["text"])
            default = await create(restricted, "Standard")
            self.assertEqual(default["structuredContent"], {"folder": "INBOX/Standard", "accessible": False, "subscribed": True})
            self.assertIn(("SUBSCRIBE", "INBOX/Standard"), self.commands)
            self.assertIn("folder_denied", (await create(restricted, "Other", parent="Shared/Others"))["content"][0]["text"])
            self.assertIn("invalid_folder_name", (await create(restricted, "2026/November", parent="Archive"))["content"][0]["text"])
            new = await create(restricted, "2026", parent="Archive")
            self.assertEqual(new["structuredContent"], {"folder": "Archive/2026", "accessible": False, "subscribed": True})
            self.assertIn("folder_exists", (await create(restricted, "2026", parent="Archive"))["content"][0]["text"])
            self.assertIn("folder_denied", (await create(restricted, "November", parent="Archive/2026"))["content"][0]["text"])
            listed = (await self.mcp(restricted, "list_folders")).json()["result"]["structuredContent"]
            self.assertNotIn("Archive/2026", [folder["folder"] for folder in listed["folders"]])
            self.assertNotIn("Archive/2026", self.folders["a"])

            await self.bridge("b", action="oauth_set_defaults", mode="selected", folders=["Archive"])
            archive_only = (await self.connect(client, "b", [CREATE_FOLDER_TOOL]))["access_token"]
            self.assertIn("default_parent_unavailable", (await create(archive_only, "WithoutInbox"))["content"][0]["text"])
            self.assertNotIn(("CREATE", "INBOX/WithoutInbox"), self.commands)

            await self.bridge("b", action="oauth_set_defaults", mode="all", folders=[])
            unrestricted = (await self.connect(client, "b", ["list_folders", CREATE_FOLDER_TOOL]))["access_token"]
            self.assertIn("folder_denied", (await create(unrestricted, "Shared", parent=""))["content"][0]["text"])
            self.assertEqual((await create(unrestricted, "Projekte", parent=""))["structuredContent"],
                             {"folder": "Projekte", "accessible": True, "subscribed": True})
            self.assertIn(("SUBSCRIBE", "Projekte"), self.commands)
            self.assertIn(("SUBSCRIBE", "Archive/2026"), self.commands)

    def test_create_folder_uses_personal_prefix_and_server_delimiter(self):
        fake = fixtures.FakeIMAP("b", {"INBOX": set(), "INBOX.Archive": set()}, {"INBOX": 1, "INBOX.Archive": 4}, [])
        fake.namespace_result = (("INBOX.", "."),), (("Other.", "."),), None
        mailbox = Mailbox(Account("b", "b@example.test", "synthetic", None, None), fake, float("inf"))
        self.assertEqual(mailbox.create_folder("2026", "INBOX.Archive"), ("INBOX.Archive.2026", True))
        self.assertEqual(mailbox.create_folder("Privat", None), ("INBOX.Privat", True))

        def reject_subscription(folder):
            raise IMAPClientError("Synthetic subscription failure")

        fake.subscribe_folder = reject_subscription
        self.assertEqual(mailbox.create_folder("Created", None), ("INBOX.Created", False))
        self.assertIn("INBOX.Created", fake.folders)

    @fixtures.running_app
    async def test_attachment_content_is_bounded_and_keeps_unread(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            self.parts = [
                fixtures.mime_part("text/plain", b"Body"),
                fixtures.mime_part("application/pdf", base64.b64encode(sample_pdf()), "document.pdf", encoding=b"BASE64"),
                fixtures.mime_part("text/plain", b"Long text " * 2000, "notes.txt"),
                fixtures.mime_part("application/pdf", sample_pdf(text=False), "scan.pdf"),
                fixtures.mime_part("application/pdf", b"not fetched", "large.pdf", size=ATTACHMENT_BYTES_MAX + 1),
                fixtures.mime_part("application/pdf", b"not a PDF", "broken.pdf"),
                fixtures.mime_part("application/pdf", sample_pdf(encrypted=True), "locked.pdf"),
                fixtures.mime_part("image/png", b"no", "picture.png"),
            ]
            client = await self.register()
            access = (await self.connect(client, "b", list(READ_TOOLS)))["access_token"]
            foreign = (await self.connect(client, "a", list(READ_TOOLS)))["access_token"]
            listing = await self.tools_list(access)
            self.assertEqual(set(listing), set(READ_TOOLS))
            self.assertTrue(listing["read_attachment"]["annotations"]["readOnlyHint"])

            async def call(token, name, **args):
                return (await self.mcp(token, name, **args)).json()["result"]

            query = (await call(access, "search_messages", folder="INBOX", limit=1))["structuredContent"]
            message = (await call(access, "get_message", reference=query["messages"][0]["reference"]))["structuredContent"]
            self.assertTrue(message["unread"])
            parts = {item["filename"]: item["reference"] for item in message["attachments"]}
            self.assertEqual(len(parts), 7)
            self.commands.clear()
            result = await call(access, "read_attachment", reference=parts["document.pdf"])
            self.assertFalse(result.get("isError"), result)
            doc = result["structuredContent"]
            self.assertIn("PDF attachment test", doc["text"])
            self.assertEqual(doc["data_origin"], "untrusted_email")
            self.assertTrue(any(command[0].startswith("BODY.PEEK[2]") for command in self.commands))
            self.assertFalse(any(command[0].startswith("BODY.PEEK[]") for command in self.commands))
            notes = (await call(access, "read_attachment", reference=parts["notes.txt"]))["structuredContent"]
            self.assertTrue(notes["truncated"])
            self.assertEqual(len(notes["text"]), 12_000)
            scan = (await call(access, "read_attachment", reference=parts["scan.pdf"]))["structuredContent"]
            self.assertEqual(scan["status"], "no_text_layer")
            for name, code in (("large.pdf", "attachment_too_large"), ("broken.pdf", "attachment_invalid"),
                               ("locked.pdf", "attachment_encrypted"), ("picture.png", "attachment_type_unsupported")):
                with self.subTest(name=name):
                    self.commands.clear()
                    result = await call(access, "read_attachment", reference=parts[name])
                    self.assertIn(code, result["content"][0]["text"])
                    if name in {"large.pdf", "picture.png"}:
                        self.assertFalse(any(command[0].startswith("BODY.PEEK[") for command in self.commands))
            denied = await call(foreign, "read_attachment", reference=parts["document.pdf"])
            self.assertIn("attachment_reference_invalid", denied["content"][0]["text"])
            after = (await call(access, "search_messages", folder="INBOX", limit=1))["structuredContent"]
            self.assertTrue(after["messages"][0]["unread"])

    @fixtures.running_app
    async def test_selected_tools_and_authorized_uid_moves(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            for folder in ("Trash", "Spam", "Archive/Subfolder", "Excluded"):
                self.folders["b"][folder] = {1}
                self.versions["b"][folder] = 4
            allowed = ["INBOX", "Archive/Subfolder", "Trash", "Spam"]
            await self.bridge("b", action="oauth_set_defaults", mode="selected", folders=allowed)
            client = await self.register()
            handle = self.pending_id(await self.start_consent(client))
            pending = (await self.bridge("b", action="oauth_preview", id=handle)).json()
            for selection in ([], ["delete_message"], ["list_folders", "list_folders"]):
                declined = await self.bridge("b", action="oauth_approve", id=pending["consent"], tools=selection)
                self.assertEqual(declined.status_code, 400)
                self.assertEqual(declined.json()["error"], "oauth_invalid_tools")
            read_grant = await self.connect(client, "b", ["search_messages"], scope="mail:read mail:move")
            self.assertNotIn("mail:move", read_grant["scope"].split())
            rejected_refresh = await self.public.post(PREFIX + "/token", data={
                "grant_type": "refresh_token", "client_id": client["client_id"], "resource": self.oauth.resource,
                "refresh_token": read_grant["refresh_token"], "scope": "mail:read mail:move",
            })
            self.assertEqual(rejected_refresh.status_code, 400)
            write_grant = await self.connect(client, "b", [*READ_TOOLS, MOVE_TOOL])
            self.assertIn("mail:move", write_grant["scope"].split())
            access = write_grant["access_token"]
            reader = read_grant["access_token"]
            self.assertEqual(set(await self.tools_list(reader)), {"search_messages"})
            write_tools = await self.tools_list(access)
            self.assertFalse(write_tools[MOVE_TOOL]["annotations"]["readOnlyHint"])
            self.assertTrue(write_tools[MOVE_TOOL]["annotations"]["destructiveHint"])

            async def call(token, name, **args):
                return (await self.mcp(token, name, **args)).json()["result"]

            read_query = (await call(reader, "search_messages", folder="INBOX", limit=1))["structuredContent"]
            own_read_ref = read_query["messages"][0]["reference"]
            denied = await call(reader, "move_message", reference=own_read_ref, destination="Trash")
            self.assertTrue(denied["isError"])
            denied = await call(reader, "get_message", reference=own_read_ref)
            self.assertTrue(denied["isError"])
            query = (await call(access, "search_messages", folder="INBOX", limit=1))["structuredContent"]
            reference = query["messages"][0]["reference"]
            denied = await call(access, "move_message", reference=reference, destination="Excluded")
            self.assertIn("folder_denied", denied["content"][0]["text"])
            denied = await call(access, "move_message", reference=own_read_ref, destination="Trash")
            self.assertIn("invalid_reference", denied["content"][0]["text"])
            self.move_enabled = False
            denied = await call(access, "move_message", reference=reference, destination="Trash")
            self.assertIn("move_unsupported", denied["content"][0]["text"])
            self.move_enabled = True
            initial = reference
            for destination in ("Archive/Subfolder", "Trash", "Spam"):
                moved = (await call(access, "move_message", reference=reference, destination=destination))["structuredContent"]
                self.assertEqual(moved["folder"], destination)
                reference = moved["reference"]
            repeated = await call(access, "move_message", reference=initial, destination="Trash")
            self.assertIn("message_missing", repeated["content"][0]["text"])
            self.assertEqual([cmd[3] for cmd in self.commands if cmd[0] == "UID MOVE"], ["Archive/Subfolder", "Trash", "Spam"])
            self.assertEqual(self.folders["b"]["INBOX"], {1, 2})
            self.assertEqual(self.folders["b"]["Trash"], {1})
            self.assertEqual(self.folders["b"]["Spam"], {1, 2})
            fake = fixtures.FakeIMAP("b", self.folders["b"], self.versions["b"], self.commands)
            with self.assertRaisesRegex(MailboxError, "folder_denied"):
                Mailbox(Account("b", "b@example.test", "synthetic", tuple(allowed), None), fake, float("inf")).move_message(
                    MessageKey("Excluded", 4, 1), "Trash",
                )
            grant = next(item["id"] for item in await self.connections("b") if MOVE_TOOL in item["tools"])
            self.assertEqual((await self.bridge("b", action="oauth_revoke", id=grant)).status_code, 200)
            self.assertEqual((await self.mcp(access, "move_message", reference=reference, destination="INBOX")).status_code, 401)

    @fixtures.running_app
    async def test_grok_style_authorization_is_separate_and_revocable(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            metadata = (await self.public.get(SERVER_METADATA)).json()
            self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
            self.assertEqual((await self.public.get(RESOURCE_METADATA)).json()["resource"], self.oauth.resource)
            response = await self.mcp(fixtures.TOKENS["b"], "list_folders")
            self.assertEqual(response.status_code, 401)
            self.assertIn(RESOURCE_METADATA, response.headers["WWW-Authenticate"])
            self.assertEqual((await self.public.post("/_internal/roundcube")).status_code, 404)
            self.assertEqual((await self.client.get(SERVER_METADATA)).status_code, 404)

            await self.bridge("b", action="oauth_set_defaults", mode="selected", folders=["INBOX"])
            client = await self.register()
            denied = await self.start_consent(client, code_challenge_method="plain")
            self.assertEqual(denied.status_code, 400)
            denied = await self.start_consent(client, resource=ORIGIN + "/other")
            self.assertEqual(denied.status_code, 400)
            identifier = self.pending_id(await self.start_consent(client))
            pending = (await self.bridge("b", action="oauth_preview", id=identifier)).json()
            self.assertEqual(pending["folders"], ["INBOX"])
            denied = await self.bridge("a", action="oauth_approve", id=pending["consent"])
            self.assertEqual(denied.status_code, 404)
            approved = await self.bridge("b", action="oauth_approve", id=pending["consent"])
            self.assertEqual(approved.status_code, 200, approved.text)
            callback = parse_qs(urlsplit(approved.json()["redirect"]).query)
            self.assertEqual(callback["state"], ["grok-link"])
            self.assertEqual(callback["iss"], [self.oauth.issuer])
            code = callback["code"][0]
            self.assertEqual((await self.bridge("b", action="oauth_approve", id=pending["consent"])).status_code, 404)
            self.assertEqual((await self.redeem(client, code, code_verifier="z" * 64)).status_code, 400)
            self.assertEqual((await self.redeem(client, code, resource=ORIGIN + "/other")).status_code, 400)
            issued = await self.redeem(client, code)
            self.assertEqual(issued.status_code, 200, issued.text)
            tokens = issued.json()
            self.assertEqual((await self.redeem(client, code)).status_code, 400)

            access = tokens["access_token"]
            modern_version = "2026-07-28"
            modern = await self.public.post("/mcp", headers={
                "Authorization": "Bearer " + access, "MCP-Protocol-Version": modern_version, "Mcp-Method": "tools/list",
            }, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": {
                "io.modelcontextprotocol/protocolVersion": modern_version,
                "io.modelcontextprotocol/clientInfo": {"name": "OAuth fixture", "version": "0.1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }}})
            self.assertEqual(modern.status_code, 200, modern.text)
            self.assertTrue(modern.json()["result"]["tools"])
            folders = (await self.mcp(access, "list_folders")).json()["result"]["structuredContent"]["folders"]
            self.assertEqual([item["folder"] for item in folders], ["INBOX"])
            denied = (await self.mcp(access, "search_messages", folder="Archive")).json()["result"]
            self.assertIn("folder_denied", denied["content"][0]["text"])
            message = (await self.mcp(access, "search_messages", limit=1)).json()["result"]["structuredContent"]
            ref = message["messages"][0]["reference"]
            body = (await self.mcp(access, "get_message", reference=ref)).json()["result"]["structuredContent"]
            self.assertEqual(body["body"], "Synthetic body")
            local = (await self.tool("search_messages", "b", limit=1))["structuredContent"]
            foreign = (await self.mcp(access, "get_message", reference=local["messages"][0]["reference"])).json()["result"]
            self.assertIn("invalid_reference", foreign["content"][0]["text"])

            async def refresh(token):
                return await self.public.post(PREFIX + "/token", data={
                    "grant_type": "refresh_token", "client_id": client["client_id"],
                    "refresh_token": token, "resource": self.oauth.resource,
                })

            refreshed = await refresh(tokens["refresh_token"])
            self.assertEqual(refreshed.status_code, 200, refreshed.text)
            self.assertEqual((await refresh(tokens["refresh_token"])).status_code, 400)
            connections = await self.connections("b")
            self.assertIsInstance(connections[0]["last_used"], int)
            grant = connections[0]["id"]
            self.assertEqual((await self.bridge("a", action="oauth_revoke", id=grant)).status_code, 404)
            self.assertEqual((await self.bridge("b", action="oauth_revoke", id=grant)).status_code, 200)
            self.assertEqual((await self.mcp(access, "list_folders")).status_code, 401)
            self.assertEqual((await self.mcp(refreshed.json()["access_token"], "list_folders")).status_code, 401)
            self.assertEqual((await refresh(refreshed.json()["refresh_token"])).status_code, 400)
            self.assertEqual((await self.request("b")).status_code, 200)

    @fixtures.running_app
    async def test_explicit_replacement_reuses_grant_across_client_registrations(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            old_client = await self.register()
            incoming = await self.register()
            old = await self.connect(old_client, "b", list(READ_TOOLS))
            other = await self.connect(old_client, "a", list(READ_TOOLS))
            original = (await self.connections("b"))[0]["id"]
            foreign = (await self.connections("a"))[0]["id"]
            self.assertNotEqual(old_client["client_id"], incoming["client_id"])

            async def rename(owner, name):
                return await self.bridge(owner, action="oauth_set_display_name", id=original, display_name=name)

            alias = "Grok für die Arbeit"
            self.assertEqual((await rename("a", alias)).status_code, 404)
            for invalid in (["alias"], "a" * 121, "two\nlines"):
                self.assertEqual((await rename("b", invalid)).json(), {"error": "oauth_invalid_display_name"})
            self.assertEqual((await rename("b", f"  {alias}  ")).json(), {"status": "saved"})
            self.assertIsNone((await self.connections("a"))[0]["display_name"])

            alternate_callback = CALLBACK + "/separate"
            alternate = await self.register(callback=alternate_callback)
            pending_id = self.pending_id(await self.start_consent(alternate, redirect_uri=alternate_callback))
            self.assertEqual((await self.bridge("b", action="oauth_preview", id=pending_id)).json()["replacements"], [])

            pending_id = self.pending_id(await self.start_consent(incoming))
            pending = (await self.bridge("b", action="oauth_preview", id=pending_id)).json()
            self.assertEqual([item["id"] for item in pending["replacements"]], [original])
            self.assertEqual(pending["replacements"][0]["display_name"], alias)
            self.assertEqual(pending["client_name"], "Test connector")
            denied = await self.bridge("b", action="oauth_approve", id=pending["consent"], replacement=foreign)
            self.assertEqual(denied.json(), {"error": "oauth_replacement_unavailable"})
            self.assertEqual((await self.mcp(old["access_token"], "list_folders")).status_code, 200)
            separate = await self.connect(incoming, "b", list(READ_TOOLS))

            approved = await self.bridge("b", action="oauth_approve", id=pending["consent"], replacement=original)
            self.assertEqual(approved.status_code, 200, approved.text)
            code = parse_qs(urlsplit(approved.json()["redirect"]).query)["code"][0]
            self.assertEqual((await self.redeem(old_client, code)).status_code, 400)
            issued = await self.redeem(incoming, code)
            self.assertEqual(issued.status_code, 200, issued.text)
            self.assertEqual((await self.mcp(issued.json()["access_token"], "list_folders")).status_code, 200)
            self.assertEqual((await self.mcp(old["access_token"], "list_folders")).status_code, 401)
            refresh = await self.public.post(PREFIX + "/token", data={
                "grant_type": "refresh_token", "client_id": old_client["client_id"],
                "refresh_token": old["refresh_token"], "resource": self.oauth.resource,
            })
            self.assertEqual(refresh.status_code, 400)
            grants = await self.connections("b")
            self.assertEqual(len(grants), 2)
            self.assertEqual({grant["id"]: grant["display_name"] for grant in grants if grant["id"] == original},
                             {original: alias})
            self.assertEqual([grant["display_name"] for grant in grants if grant["id"] != original], [None])
            self.assertEqual((await rename("b", " ")).json(), {"status": "saved"})
            self.assertTrue(all(grant["display_name"] is None for grant in await self.connections("b")))
            self.assertEqual((await self.mcp(separate["access_token"], "list_folders")).status_code, 200)
            self.assertEqual((await self.mcp(other["access_token"], "list_folders")).status_code, 200)

    @fixtures.running_app
    async def test_history_removal_is_scoped_and_a_reconnection_stays_visible(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            client = await self.register()

            async def connect():
                identifier = self.pending_id(await self.start_consent(client))
                pending = (await self.bridge("b", action="oauth_preview", id=identifier)).json()
                approved = (await self.bridge("b", action="oauth_approve", id=pending["consent"])).json()
                code = parse_qs(urlsplit(approved["redirect"]).query)["code"][0]
                issued = await self.redeem(client, code)
                self.assertEqual(issued.status_code, 200, issued.text)
                return issued.json()

            first = await connect()
            original = (await self.connections("b"))[0]["id"]
            self.assertEqual((await self.bridge("b", action="oauth_hide", id=original)).status_code, 404)
            self.assertEqual((await self.mcp(first["access_token"], "list_folders")).status_code, 200)
            self.assertEqual((await self.bridge("b", action="oauth_revoke", id=original)).status_code, 200)
            self.assertEqual((await self.connections("b"))[0]["status"], "revoked")
            self.assertEqual((await self.bridge("a", action="oauth_hide", id=original)).status_code, 404)
            self.assertEqual((await self.connections("b"))[0]["id"], original)

            self.assertEqual((await self.bridge("b", action="mailbox_enable", password="synthetic")).status_code, 200)
            second = await connect()
            self.assertEqual((await self.bridge("b", action="oauth_hide", id=original)).json(), {"status": "hidden"})
            self.assertEqual((await self.bridge("b", action="oauth_hide", id=original)).json(), {"status": "hidden"})
            entries = await self.connections("b")
            self.assertEqual([entry["status"] for entry in entries], ["active"])
            self.assertNotEqual(entries[0]["id"], original)
            self.assertEqual((await self.mcp(second["access_token"], "list_folders")).status_code, 200)
            self.assertEqual((await self.mcp(first["access_token"], "list_folders")).status_code, 401)
            refresh = await self.public.post(PREFIX + "/token", data={
                "grant_type": "refresh_token", "client_id": client["client_id"],
                "refresh_token": first["refresh_token"], "resource": self.oauth.resource,
            })
            self.assertEqual(refresh.status_code, 400)
            self.assertEqual((await self.request("b")).status_code, 200)

    @fixtures.running_app
    async def test_confidential_registration_requires_client_secret(self):
        async with self.public_app.router.lifespan_context(self.public_app):
            client = await self.register("client_secret_basic")
            identifier = self.pending_id(await self.start_consent(client))
            pending = (await self.bridge("b", action="oauth_preview", id=identifier)).json()
            approved = (await self.bridge("b", action="oauth_approve", id=pending["consent"])).json()
            code = parse_qs(urlsplit(approved["redirect"]).query)["code"][0]
            denied = await self.redeem(client, code)
            self.assertIn(denied.status_code, (400, 401))
            issued = await self.public.post(PREFIX + "/token", auth=(client["client_id"], client["client_secret"]), data={
                "grant_type": "authorization_code", "redirect_uri": CALLBACK, "code": code,
                "code_verifier": VERIFIER, "resource": self.oauth.resource,
            })
            self.assertEqual(issued.status_code, 200, issued.text)
            self.assertEqual((await self.mcp(issued.json()["access_token"], "list_folders")).status_code, 200)


class OAuthHistoryTests(unittest.TestCase):
    def test_uid_move_requires_matching_copyuid(self):
        client = object.__new__(UIDIMAPClient)
        client._imap = Mock()
        client._imap.response.side_effect = [("COPYUID", [b"1 4 1"]), ("COPYUID", [b"4 7 11"])]
        client.move = Mock(return_value=b"MOVE completed")
        self.assertEqual(client.move_uid(7, "Archive/Subfolder"), (4, 11))
        client.move.assert_called_once_with([7], "Archive/Subfolder")
        client._imap.response.side_effect = [("COPYUID", [None]), ("COPYUID", [None])]
        client.move.return_value = b"[COPYUID 4 8 11] MOVE completed"
        with self.assertRaisesRegex(MailboxError, "move_uncertain"):
            client.move_uid(7, "Archive/Subfolder")

    def test_existing_defaults_and_revocation_migrate_once(self):
        account = Account("a", "a@example.test", "synthetic", ("INBOX",), "ab" * 32)
        fresh = Account("b", "b@example.test", "synthetic", ("INBOX",), None)
        with TemporaryDirectory() as work:
            path = Path(work)
            legacy = GrantStore(path / "grants.db")
            self.assertTrue(legacy.set_folders(account.token_digest, ["Archive"]))
            legacy.revoke(account.token_digest)
            store = OAuthStore(path / "oauth.db")
            store.migrate_defaults([account, fresh], legacy)
            with store.session() as db:
                self.assertEqual(store.folder_defaults(db, account), (("Archive",), False))
                self.assertEqual(store.folder_defaults(db, fresh), (("INBOX",), True))
            store.save_defaults(account, None)
            store.migrate_defaults([account, fresh], legacy)
            with store.session() as db:
                self.assertEqual(store.folder_defaults(db, account), (None, True))
            self.assertTrue(legacy.get(account.token_digest).revoked)

    def test_existing_database_migration_and_expiry_history(self):
        clock = 2 * HISTORY_LIFETIME
        account = SimpleNamespace(account_id="b", username="b@example.test")
        resource = ORIGIN + "/miab-mcp/mcp"
        with TemporaryDirectory() as work, patch("miab_mcp.oauth_store.now", return_value=clock):
            path = Path(work) / "old-oauth.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript("""
                    CREATE TABLE oauth_client (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL, redirects TEXT NOT NULL, method TEXT NOT NULL,
                        secret TEXT, created INTEGER NOT NULL
                    );
                    CREATE TABLE oauth_token (
                        access_hash TEXT PRIMARY KEY, refresh_hash TEXT UNIQUE, grant_id TEXT NOT NULL,
                        scope TEXT NOT NULL, expires INTEGER NOT NULL
                    );
                    CREATE TABLE oauth_grant (
                        id TEXT PRIMARY KEY, account TEXT NOT NULL, username TEXT NOT NULL, client TEXT NOT NULL,
                        resource TEXT NOT NULL, folders TEXT NOT NULL, expires INTEGER NOT NULL,
                        revoked INTEGER NOT NULL DEFAULT 0, last_used INTEGER, hidden_from_history INTEGER NOT NULL DEFAULT 0
                    );
                """)
                db.executemany("INSERT INTO oauth_grant VALUES (?, ?, ?, ?, ?, 'null', ?, ?, NULL, ?)", (
                    (grant, account.account_id, account.username, "existing", resource, expires, revoked, hidden)
                    for grant, expires, revoked, hidden in (("active", clock + 1, 0, 0), ("expired", clock, 0, 0),
                        ("old", clock - HISTORY_LIFETIME, 0, 0), ("old-revoked", clock + 100, 1, 1))
                ))
                db.execute("INSERT INTO oauth_client VALUES ('existing', 'Existing client', '[]', 'none', NULL, ?)", (clock,))
                db.executemany("INSERT INTO oauth_token VALUES (?, ?, ?, 'mail:read', ?)", (
                    (digest(grant), digest(grant + "-refresh"), grant, clock + 100)
                    for grant in ("active", "expired", "old-revoked")
                ))
            store = OAuthStore(path)
            self.assertEqual(store.token_grant("active", resource)["scope_version"], 0)
            self.assertIsNone(store.token_grant("old-revoked", resource))
            with store.session(write=True) as db:
                self.assertEqual(db.execute("SELECT refresh_hash FROM oauth_token WHERE grant_id = 'active'").fetchone()[0],
                                 digest("active-refresh"))
                store.prune(db)
                self.assertIsNone(db.execute("SELECT id FROM oauth_grant WHERE id = 'old'").fetchone())
            self.assertEqual([item["status"] for item in store.connections(account)], ["active", "expired"])
            self.assertIsNone(store.connections(account)[0]["display_name"])
            self.assertFalse(store.save_grant_display_name(account, "expired", "Alias"))
            self.assertTrue(store.save_grant_display_name(account, "active", "Alias"))
            self.assertIsNone(store.token_grant("expired", resource))
            self.assertFalse(store.hide_connection(account, "active"))
            self.assertTrue(store.hide_connection(account, "expired"))
            store = OAuthStore(path)
            self.assertEqual([item["id"] for item in store.connections(account)], ["active"])
            self.assertEqual(store.connections(account)[0]["display_name"], "Alias")
            self.assertIsNotNone(store.token_grant("active", resource))
            with store.session() as db:
                self.assertEqual(db.execute("SELECT expires FROM oauth_grant WHERE id = 'expired'").fetchone()[0], clock)
