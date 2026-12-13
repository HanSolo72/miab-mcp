"""Regression tests for MCP mailbox access and IMAP boundaries."""

import base64
import hashlib
import json
import logging
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from unittest.mock import patch

import httpx2
from imapclient.response_parser import parse_fetch_response

from miab_mcp.grants import GrantStore
from miab_mcp.roundcube import PATH as ROUNDCUBE_PATH
from miab_mcp.mailbox import Mailbox
from miab_mcp.oauth import PublicOAuth
from miab_mcp.oauth_store import OAuthStore, digest, now
from miab_mcp.server import create_app, create_management_app
from miab_mcp.settings import load_config


TOKENS = {"a": "A" * 43, "b": "B" * 43}
OAUTH_TOKENS = {"a": "C" * 43, "b": "D" * 43}
OAUTH_GRANTS = {"a": "a" * 43, "b": "b" * 43}
ORIGIN = "https://mail.example.test"
ARRIVAL = datetime(2026, 12, 10, tzinfo=timezone.utc)
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
RAW = (
    b"From: sender@example.test\r\nTo: a@example.test\r\nSubject: Sample attachment\r\n"
    b"Reply-To: reply@example.test\r\nMessage-ID: <attachment@example.test>\r\nReferences: <thread@example.test>\r\n"
    b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=sample\r\n\r\n"
    b"--sample\r\nContent-Type: text/plain; charset=unknown-test-charset\r\n\r\nSynthetic body\r\n"
    b"--sample\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=test.pdf\r\n\r\n"
    b"PDF data\r\n--sample--\r\n"
)


def mime_part(content_type, payload, filename=None, *, encoding=b"8BIT", size=None):
    major, minor = content_type.upper().encode("ascii").split(b"/")
    structure = (major, minor, (b"CHARSET", b"UTF-8"), None, None, encoding, len(payload) if size is None else size)
    if major == b"TEXT":
        structure += (1,)
    disposition = None if filename is None else (b"ATTACHMENT", (b"FILENAME", filename.encode("utf-8")))
    return structure + (None, disposition), payload


class FakeIMAP:
    def __init__(self, account_id, folders, versions, commands, flags=None):
        self.account_id = account_id
        self.folders = folders
        self.versions = versions
        self.commands = commands
        self.message_flags = {} if flags is None else flags
        self.selected = None
        self.use_uid = True
        self.move_enabled = True
        self.namespace_result = (("", "/"),), (("Other/", "/"),), (("Shared/", "/"),)
        self.bodies = {}
        self.parts = [mime_part("text/plain", b"Synthetic body"), mime_part("application/pdf", b"PDF data", "test.pdf")]

    def namespace(self):
        return self.namespace_result

    def list_folders(self):
        return [((), "/", name) for name in self.folders] + [((b"\\Noselect",), "/", "Container")]

    def select_folder(self, folder, readonly):
        self.selected = folder
        self.readonly = readonly
        return {b"UIDNEXT": max(self.folders[folder], default=0) + 1, b"UIDVALIDITY": self.versions[folder]}

    def folder_status(self, folder, criteria):
        return {b"MESSAGES": len(self.folders[folder]), b"UNSEEN": sum(
            b"\\Seen" not in self.message_flags.get((folder, uid), ()) for uid in self.folders[folder]
        )}

    def create_folder(self, folder):
        self.commands.append(("CREATE", folder))
        assert folder not in self.folders
        self.folders[folder] = set()
        self.versions[folder] = 4

    def subscribe_folder(self, folder):
        assert folder in self.folders
        self.commands.append(("SUBSCRIBE", folder))

    def append(self, folder, message, flags):
        assert folder in self.folders
        self.commands.append(("APPEND", self.account_id, folder, message, flags))

    def add_flags(self, uids, flags):
        return self.store_flag_changes(uids, flags, True)

    def remove_flags(self, uids, flags):
        return self.store_flag_changes(uids, flags, False)

    def store_flag_changes(self, uids, flags, add):
        assert not self.readonly and self.use_uid
        self.commands.append(("UID STORE", self.selected, tuple(uids), tuple(flags)))
        result = {}
        for uid in uids:
            if uid in self.folders[self.selected]:
                key = self.selected, uid
                current = set(self.message_flags.get(key, ()))
                self.message_flags[key] = current | set(flags) if add else current - set(flags)
                result[uid] = tuple(self.message_flags[key])
        return result

    def has_capability(self, name):
        return name == "MOVE" and self.move_enabled

    def move_uid(self, uid, folder):
        assert not self.readonly and self.use_uid
        self.commands.append(("UID MOVE", self.selected, uid, folder))
        self.folders[self.selected].remove(uid)
        next_uid = max(self.folders[folder], default=0) + 1
        self.folders[folder].add(next_uid)
        return self.versions[folder], next_uid

    def search(self, criteria, charset):
        assert charset == "UTF-8"
        assert criteria[0] == "UID"
        self.commands.append(("UID SEARCH", self.selected, tuple(criteria)))
        ceiling = int(criteria[1].split(":")[1])
        matches = [uid for uid in self.folders[self.selected] if uid <= ceiling]
        if "BODY" in criteria:
            term = criteria[criteria.index("BODY") + 1].casefold()
            matches = [uid for uid in matches if term in self.bodies.get((self.selected, uid), "").casefold()]
        if "SUBJECT" in criteria:
            term = criteria[criteria.index("SUBJECT") + 1].casefold()
            matches = [uid for uid in matches if term in f"{self.account_id}-{self.selected}-{uid}".casefold()]
        return matches

    def fetch(self, uids, fields):
        self.commands.append(tuple(fields))
        assert not any(field.startswith("BODY[") for field in fields)
        rows = {}
        for uid in uids:
            if uid not in self.folders[self.selected]:
                continue
            row = {
                b"FLAGS": tuple(self.message_flags.get((self.selected, uid), ())),
                b"INTERNALDATE": ARRIVAL,
                b"RFC822.SIZE": len(RAW),
                b"BODY[]<0": RAW,
            }
            if any(field.startswith("BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)") for field in fields):
                row[b"BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)]<0"] = (
                    f"Subject: {self.account_id}-{self.selected}-{uid}\r\n\r\n".encode()
                )
            if any(field.startswith("BODY.PEEK[HEADER.FIELDS (FROM REPLY-TO") for field in fields):
                row[b"BODY[HEADER.FIELDS (FROM REPLY-TO SUBJECT MESSAGE-ID REFERENCES IN-REPLY-TO)]<0"] = (
                    RAW.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                )
            if "BODYSTRUCTURE" in fields:
                row[b"BODYSTRUCTURE"] = ([part[0] for part in self.parts], b"MIXED")
            for index, (_, payload) in enumerate(self.parts, 1):
                if any(field.startswith(f"BODY.PEEK[{index}]<0.") for field in fields):
                    literal = f"1 (UID {uid} BODY[{index}]<0> {{{len(payload)}}}".encode("ascii")
                    row.update(parse_fetch_response([(literal, payload), b")"])[uid])
            rows[uid] = row
        return rows


logging.disable(logging.INFO)


def running_app(test):
    @wraps(test)
    async def run(self):
        async with self.app.router.lifespan_context(self.app):
            await test(self)
    return run


class MailboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "config.json"
        self.data = {
            "imap_host": "mail.example.test",
            "signing_key": "ab" * 32,
            "accounts": {
                key: {
                    "username": f"{key}@example.test",
                    "password": "synthetic",
                    "token_digest": hashlib.sha256(token.encode()).hexdigest(),
                    "folders": ["INBOX", "Archive"],
                } for key, token in TOKENS.items()
            },
        }
        self.config.write_text(json.dumps(self.data), encoding="utf-8")
        self.folders = {
            "a": {"INBOX": set(range(1, 5502)), "Archive": set(range(1, 5503))},
            "b": {"INBOX": {1, 2, 3}, "Archive": {1, 2}},
        }
        self.versions = {"a": {"INBOX": 1, "Archive": 1}, "b": {"INBOX": 1, "Archive": 1}}
        self.commands = []
        self.bodies = {"a": {}, "b": {}}

        @contextmanager
        def fake_connection(settings, account):
            fake = FakeIMAP(account.account_id, self.folders[account.account_id],
                            self.versions[account.account_id], self.commands)
            fake.bodies = self.bodies[account.account_id]
            yield Mailbox(account, fake, time.monotonic() + 30)

        self.grants = GrantStore(self.config.with_name("grants.db"))
        bridge_key = self.config.with_name("bridge.key")
        bridge_key.write_text("12" * 32, encoding="ascii")
        self.seeded_store = OAuthStore(self.config.with_name("seeded-oauth.db"))
        self.seeded_store.migrate_defaults(load_config(self.config).accounts, self.grants)
        oauth = PublicOAuth(ORIGIN, self.seeded_store)
        expires = now() + 3600
        with self.seeded_store.session(write=True) as db:
            db.execute("INSERT INTO oauth_client VALUES ('fixture', 'Test connector', '[]', 'none', NULL, ?)", (now(),))
            for key, grant in OAUTH_GRANTS.items():
                db.execute("""
                    INSERT INTO oauth_grant (id, account, username, client, resource, folders, expires)
                    VALUES (?, ?, ?, 'fixture', ?, ?, ?)
                """, (grant, key, self.data["accounts"][key]["username"], oauth.resource,
                      json.dumps(self.data["accounts"][key]["folders"]), expires))
                db.execute("INSERT INTO oauth_token VALUES (?, NULL, ?, 'mail:read', ?)",
                           (digest(OAUTH_TOKENS[key]), grant, expires))
        self.app = create_app(self.config, fake_connection, public_oauth=oauth)
        self.client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url=ORIGIN, headers=HEADERS,
        )
        self.seeded_client = self.client
        self.addAsyncCleanup(self.client.aclose)
        self.management = httpx2.AsyncClient(transport=httpx2.ASGITransport(
            app=create_management_app(self.config, bridge_key, fake_connection, oauth=oauth)), base_url="http://127.0.0.1:18765")
        self.addAsyncCleanup(self.management.aclose)

    async def request(self, account="a", method="tools/list", params=None, locale="en"):
        headers = {"Accept-Language": locale}
        if account:
            headers["Authorization"] = "Bearer " + OAUTH_TOKENS[account]
        return await self.seeded_client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
        })

    async def tool(self, name, account="a", **arguments):
        response = await self.request(account, "tools/call", {"name": name, "arguments": arguments})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        if not result.get("isError"):
            self.assertIn("structuredContent", result, result)
        return result

    @running_app
    async def test_initialize_reports_the_package_version(self):
        response = await self.request(method="initialize", params={
            "protocolVersion": HEADERS["MCP-Protocol-Version"],
            "capabilities": {},
            "clientInfo": {"name": "Version check", "version": "1"},
        })
        self.assertEqual(response.status_code, 200, response.text)
        info = response.json()["result"]["serverInfo"]
        version_file = Path(__file__).resolve().parents[1] / "roundcube/miab_mcp/VERSION"
        self.assertEqual(info["name"], "MIAB-MCP")
        self.assertEqual(info["version"], version_file.read_text(encoding="ascii").strip())

    @running_app
    async def test_isolation_and_revocation(self):
        response = await self.request(account=None, locale="de-DE")
        self.assertEqual(response.status_code, 401)
        self.assertIn("OAuth", response.json()["message"])
        listing = (await self.request()).json()["result"]["tools"]
        self.assertEqual({tool["name"] for tool in listing}, {"get_message", "list_folders", "search_messages", "read_attachment"})
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in listing))
        a = (await self.tool("search_messages", limit=1))["structuredContent"]
        b = (await self.tool("search_messages", "b", limit=1))["structuredContent"]
        for owner, own, other in (("a", a, b), ("b", b, a)):
            message = (await self.tool("get_message", owner, reference=own["messages"][0]["reference"]))["structuredContent"]
            self.assertEqual(message["body"], "Synthetic body")
            self.assertEqual(message["attachments"][0]["filename"], "test.pdf")
            self.assertEqual(message["data_origin"], "untrusted_email")
            cross = await self.tool("get_message", owner, reference=other["messages"][0]["reference"])
            self.assertIn("invalid_reference", cross["content"][0]["text"])
            foreign = await self.tool("search_messages", owner, cursor=other["next_cursor"])
            self.assertIn("stale_cursor", foreign["content"][0]["text"])

        revoked = await self.management.post(ROUNDCUBE_PATH, headers={
            "Authorization": "Bearer " + "12" * 32,
            "X-Miab-Mcp-Account": base64.b64encode(b"a@example.test").decode(),
        }, json={"action": "mailbox_disable"})
        self.assertEqual(revoked.json(), {"status": "disabled"})
        self.assertEqual((await self.request("a")).status_code, 401)
        self.assertEqual((await self.request("b")).status_code, 200)

    @running_app
    async def test_paging_more_than_eleven_thousand(self):
        first = (await self.tool("search_messages", since_days=0, limit=40))["structuredContent"]
        self.folders["a"]["INBOX"].add(9900)
        self.folders["a"]["Archive"].remove(1)
        self.folders["a"]["INBOX"].remove(1)
        self.folders["a"]["Archive"].add(5503)
        subjects = [message["subject"] for message in first["messages"]]
        skipped, cursor = first["skipped"], first["next_cursor"]
        while cursor:
            page = (await self.tool("search_messages", limit=40, cursor=cursor))["structuredContent"]
            self.assertLessEqual(len(page["messages"]), 40)
            subjects.extend(message["subject"] for message in page["messages"])
            skipped += page["skipped"]
            cursor = page["next_cursor"]
        expected = [f"a-INBOX-{uid}" for uid in range(5501, 1, -1)]
        expected += [f"a-Archive-{uid}" for uid in range(5502, 1, -1)]
        self.assertEqual(subjects, expected)
        self.assertEqual((len(subjects), skipped), (11001, 2))

    @running_app
    async def test_paging_rejects_malformed_and_expired_cursors(self):
        malformed = await self.tool("search_messages", "b", cursor="invalid")
        self.assertIn("stale_cursor", malformed["content"][0]["text"])
        with patch("miab_mcp.server.CURSOR_LIFETIME", 0):
            first = (await self.tool("search_messages", "b", limit=1))["structuredContent"]
        self.assertIsNotNone(first["next_cursor"])
        expired = await self.tool("search_messages", "b", cursor=first["next_cursor"])
        self.assertIn("stale_cursor", expired["content"][0]["text"])

    @running_app
    async def test_invalid_folders_and_uidvalidity(self):
        denied = await self.tool("search_messages", folder="Secret")
        self.assertIn("folder_denied", denied["content"][0]["text"])
        first = (await self.tool("search_messages", folder="INBOX", limit=2))["structuredContent"]
        self.versions["a"]["INBOX"] += 1
        stale = await self.tool("search_messages", cursor=first["next_cursor"])
        self.assertIn("mailbox_changed", stale["content"][0]["text"])
        stale = await self.tool("get_message", reference=first["messages"][0]["reference"])
        self.assertIn("mailbox_changed", stale["content"][0]["text"])

    @running_app
    async def test_body_filter_respects_folders_combines_filters_and_pages(self):
        self.bodies["b"] = {("INBOX", 2): "Überweisung im Text", ("Archive", 1): "Überweisung aus HTML",
                            ("Shared/Excluded", 1): "Überweisung außerhalb der Freigabe"}
        self.folders["b"]["Shared/Excluded"] = {1}
        self.versions["b"]["Shared/Excluded"] = 1
        first = (await self.tool("search_messages", "b", body="Überweisung", since_days=0, limit=1))["structuredContent"]
        self.assertEqual([(row["folder"], row["unread"]) for row in first["messages"]], [("INBOX", True)])
        second = (await self.tool("search_messages", "b", cursor=first["next_cursor"]))["structuredContent"]
        self.assertEqual([(row["folder"], row["unread"]) for row in second["messages"]], [("Archive", True)])
        self.assertIsNone(second["next_cursor"])
        combined = (await self.tool("search_messages", "b", body="Überweisung", subject="Archive"))["structuredContent"]
        self.assertEqual([row["folder"] for row in combined["messages"]], ["Archive"])
        foreign = await self.tool("search_messages", "a", body="Überweisung")
        self.assertFalse(foreign["structuredContent"]["messages"])
        mixed = await self.tool("search_messages", "b", body="Überweisung", cursor=first["next_cursor"])
        self.assertIn("invalid_filter", mixed["content"][0]["text"])
        self.assertFalse(any(command[0].startswith("BODY.PEEK[]") for command in self.commands))
        searched = [command for command in self.commands if command[0] == "UID SEARCH"]
        self.assertTrue(all("Überweisung" in command[2] for command in searched))
        self.assertTrue(all(command[1] in ("INBOX", "Archive") for command in searched))


    @running_app
    async def test_empty_selection_follows_all_personal_folders(self):
        self.assertTrue(self.seeded_store.save_grant_folders(load_config(self.config).accounts[0], OAUTH_GRANTS["a"], None))
        extra = {f"Personal/{index}" for index in range(12)}
        for name in extra | {"Shared/Other mailbox", "Other/Another user"}:
            self.folders["a"][name] = {1}
            self.versions["a"][name] = 1

        async def names(account="a"):
            result = await self.tool("list_folders", account)
            return {folder["folder"] for folder in result["structuredContent"]["folders"]}

        self.assertEqual(await names(), extra | {"INBOX", "Archive"})
        self.assertEqual(await names("b"), {"INBOX", "Archive"})

        added = "Zubehör"
        self.folders["a"][added] = {1}
        self.versions["a"][added] = 1
        self.assertIn(added, await names())
        result = await self.tool("search_messages", folder=added, limit=1)
        message = result["structuredContent"]["messages"][0]
        self.assertEqual(message["folder"], added)
        response = await self.tool("get_message", reference=message["reference"])
        self.assertEqual(response["structuredContent"]["folder"], added)
        found = await self.tool("search_messages", limit=1)
        self.assertEqual(found["structuredContent"]["messages"][0]["folder"], added)
        denied = await self.tool("search_messages", folder="Shared/Other mailbox")
        self.assertIn("folder_denied", denied["content"][0]["text"])


    @running_app
    async def test_roundcube_grants_update_live_without_replacing_tokens(self):
        def headers(identity="a@example.test", token="12" * 32):
            return {
                "Authorization": "Bearer " + token,
                "X-Miab-Mcp-Account": base64.b64encode(identity.encode()).decode(),
            }

        self.assertEqual((await self.management.get(ROUNDCUBE_PATH)).status_code, 401)
        self.assertEqual(
            (await self.management.get(ROUNDCUBE_PATH, headers=headers(token=TOKENS["a"]))).status_code, 401,
        )
        self.assertEqual(
            (await self.management.get(ROUNDCUBE_PATH + "?account=b@example.test", headers=headers())).status_code, 400,
        )
        self.assertEqual(
            (await self.management.get(ROUNDCUBE_PATH, headers=headers(identity="unknown@example.test"))).json()["status"],
            "not_configured",
        )
        self.assertEqual((await self.management.post("/mcp", headers=headers(token=TOKENS["a"]))).status_code, 404)
        self.assertEqual((await self.client.post("/mcp", headers=headers(token=TOKENS["a"]))).status_code, 401)

        a_grant = (await self.management.get(ROUNDCUBE_PATH, headers=headers())).json()
        self.assertEqual(a_grant["folders"], ["INBOX", "Archive"])
        self.assertIsNone(a_grant["connections"][0]["last_used"])
        await self.tool("list_folders")
        a_grant = (await self.management.get(ROUNDCUBE_PATH, headers=headers())).json()
        self.assertIsInstance(a_grant["connections"][0]["last_used"], int)

        async def change(payload, identity="a@example.test"):
            return await self.management.post(ROUNDCUBE_PATH, headers=headers(identity), json=payload)

        self.assertEqual(
            (await change({"action": "revoke", "account": "b@example.test"})).status_code, 400,
        )
        self.assertEqual(
            (await change({"action": "oauth_set_defaults", "mode": "selected", "folders": ["Secret"]})).status_code, 400,
        )
        scoped = {"action": "oauth_set_folders", "mode": "selected", "folders": ["INBOX"], "id": OAUTH_GRANTS["a"]}
        original = (await self.tool("search_messages", folder="Archive", limit=1))["structuredContent"]
        self.assertEqual(
            (await change({"action": "oauth_set_defaults", "mode": "selected", "folders": ["INBOX"]})).status_code, 200,
        )
        self.assertFalse((await self.tool("get_message", reference=original["messages"][0]["reference"])).get("isError"))
        self.assertEqual((await change(scoped, "b@example.test")).status_code, 404)
        self.assertEqual((await change(scoped)).status_code, 200)
        self.assertEqual((await change(scoped)).status_code, 200)
        with self.seeded_store.session() as db:
            self.assertEqual(db.execute("SELECT scope_version FROM oauth_grant WHERE id = ?", (scoped["id"],)).fetchone()[0], 1)
        denied = await self.tool("get_message", reference=original["messages"][0]["reference"])
        self.assertIn("invalid_reference", denied["content"][0]["text"])
        denied_page = await self.tool("search_messages", cursor=original["next_cursor"])
        self.assertIn("stale_cursor", denied_page["content"][0]["text"])
        self.assertEqual(
            (await self.tool("list_folders"))["structuredContent"]["folders"][0]["folder"], "INBOX",
        )
        self.assertEqual(
            (await self.management.get(ROUNDCUBE_PATH, headers=headers("b@example.test"))).json()["folders"],
            ["INBOX", "Archive"],
        )

        self.assertEqual((await change({**scoped, "mode": "all", "folders": []})).status_code, 200)
        self.folders["a"]["Later"] = {1}
        self.versions["a"]["Later"] = 1
        folders = (await self.tool("list_folders"))["structuredContent"]["folders"]
        self.assertIn("Later", [folder["folder"] for folder in folders])

        self.assertEqual((await change({"action": "oauth_revoke", "id": scoped["id"]})).json(), {"status": "revoked"})
        self.assertEqual((await self.request("a")).status_code, 401)
        b = await self.tool("search_messages", "b", limit=1)
        message = b["structuredContent"]["messages"][0]
        self.assertEqual(message["subject"], "b-INBOX-3")
        self.assertEqual((await self.tool("get_message", "b", reference=message["reference"]))["structuredContent"]["body"], "Synthetic body")

        self.assertEqual((await change(scoped)).status_code, 404)


if __name__ == "__main__":
    unittest.main()
