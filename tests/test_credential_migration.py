"""Exercise the additive credential migration with the released SQLite schema."""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from miab_mcp.accounts import MailboxRegistry
from miab_mcp.oauth_store import OAuthStore, UNAPPROVED_CREDENTIAL_LIFETIME


class CredentialMigrationTests(unittest.TestCase):
    def test_existing_database_and_legacy_queries(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "oauth.db"
            schema = Path(__file__).with_name("fixtures") / "oauth-v1.0.0.sql"
            with closing(sqlite3.connect(path)) as old_db, old_db:
                old_db.executescript(schema.read_text(encoding="utf-8"))
                for owner in ("pending", "active", "expired"):
                    old_db.execute("""
                        INSERT INTO mailbox_account(identity, account_id, username, credential) VALUES (?, ?, ?, ?)
                    """, (f"{owner}@example.test", owner, f"{owner}@example.test", b"old credential"))
                for owner, expires in (("active", 200_000), ("expired", 100)):
                    old_db.execute("""
                        INSERT INTO oauth_grant(id, account, username, client, resource, folders, expires)
                        VALUES (?, ?, ?, 'test-client', 'test-resource', '["INBOX"]', ?)
                    """, (owner, owner, f"{owner}@example.test", expires))

            with patch("miab_mcp.oauth_store.now", return_value=100):
                store = OAuthStore(path)
                store.expire_credentials()
            registry = MailboxRegistry(store, b"a" * 32)
            self.assertIsNone(registry.find("expired@example.test").credential)
            self.assertEqual(registry.find("active@example.test").credential, b"old credential")
            self.assertEqual(registry.find("pending@example.test").credential, b"old credential")

            with closing(sqlite3.connect(path)) as old_db, old_db:
                self.assertEqual(old_db.execute("""
                    SELECT username, credential, revision, roundcube_drafts_folder, roundcube_sent_folder
                    FROM mailbox_account WHERE account_id = 'active'
                """).fetchone(), ("active@example.test", b"old credential", 0, None, None))
                old_db.execute("""
                    UPDATE mailbox_account SET credential = ?, revision = revision + 1
                    WHERE identity = ? AND account_id = ? AND revision = ?
                """, (b"updated old credential", "active@example.test", "active", 0))

            with patch("miab_mcp.oauth_store.now", return_value=100 + UNAPPROVED_CREDENTIAL_LIFETIME - 1):
                OAuthStore(path).expire_credentials()
            self.assertEqual(registry.find("pending@example.test").credential, b"old credential")
            with patch("miab_mcp.oauth_store.now", return_value=100 + UNAPPROVED_CREDENTIAL_LIFETIME):
                store.expire_credentials()
            self.assertTrue(registry.find("pending@example.test").credential_expired)
            self.assertEqual(registry.find("active@example.test").credential, b"updated old credential")
