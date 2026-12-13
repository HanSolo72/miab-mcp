"""Exercise the Linux operator command using synthetic mailbox credentials."""

import json
import logging
import os
import stat
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from imapclient.exceptions import IMAPClientError

from miab_mcp.accounts import MailboxRegistry
from miab_mcp.configure import scrub_legacy_accounts
from miab_mcp.grants import GrantStore
from miab_mcp.oauth_store import OAuthStore
from miab_mcp.server import warn_legacy_accounts
from miab_mcp.settings import load_config


@unittest.skipUnless(os.name == "posix", "The root configuration command targets Linux")
class LegacyScrubTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "config.json"
        self.database = self.root / "oauth.db"
        self.legacy = self.root / "grants.db"
        self.password = "synthetic-legacy-secret"
        self.digest = "01" * 32
        self.base = {"imap_host": "mail.example.test", "signing_key": "02" * 32, "extra": {"enabled": True}}
        self.config.write_text(json.dumps({**self.base, "accounts": {"a": {
            "username": "a@example.test", "password": self.password, "folders": ["INBOX"], "token_digest": self.digest,
        }}}), encoding="utf-8")
        self.config.chmod(0o640)
        self.settings = load_config(self.config)
        self.store = OAuthStore(self.database)
        self.registry = MailboxRegistry(self.store, self.settings.signing_key)

    def test_import_verify_and_replace_without_plaintext_files(self):
        legacy = GrantStore(self.legacy)
        legacy.set_folders(self.digest, ["Archive"])
        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.NOTSET)
        with self.assertLogs("miab_mcp", level="WARNING") as journal:
            warn_legacy_accounts(self.settings)
        self.assertIn("a@example.test", journal.output[0])
        self.assertNotIn(self.password, journal.output[0])
        self.assertNotIn(self.digest, journal.output[0])

        original = self.config.stat()
        replace = os.replace

        def verify_temporary(source, destination):
            self.assertEqual(source.parent, self.root)
            self.assertEqual(json.loads(source.read_text(encoding="utf-8")), self.base)
            replace(source, destination)

        connect = Mock(return_value=nullcontext())
        with patch("miab_mcp.configure.os.replace", side_effect=verify_temporary):
            scrub_legacy_accounts(self.config, self.database, self.legacy, connect)
        connect.assert_called_once_with(self.settings, self.settings.accounts[0])
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), self.base)
        updated = self.config.stat()
        self.assertEqual(stat.S_IMODE(updated.st_mode), stat.S_IMODE(original.st_mode))
        self.assertEqual((updated.st_uid, updated.st_gid), (original.st_uid, original.st_gid))
        account = self.registry.unlock(self.registry.find("a@example.test"))
        self.assertEqual(account.password, self.password)
        with self.store.session() as db:
            self.assertEqual(self.store.folder_defaults(db, account), (("Archive",), True))
        self.assertEqual({path.name for path in self.root.iterdir()}, {"config.json", "oauth.db", "grants.db"})
        for path in self.root.iterdir():
            self.assertNotIn(self.password.encode(), path.read_bytes())

        scrub_legacy_accounts(self.config, self.database, self.legacy, connect)
        self.assertTrue(os.path.samestat(self.config.stat(), updated))
        connect.assert_called_once()

    def test_failed_imap_verification_preserves_config_and_redacts_error(self):
        original = self.config.read_bytes()
        connect = Mock(side_effect=IMAPClientError(f"Synthetic failure contains {self.password}"))
        with self.assertRaisesRegex(ValueError, "Could not verify a legacy mailbox login") as failure:
            scrub_legacy_accounts(self.config, self.database, self.legacy, connect)
        self.assertNotIn(self.password, str(failure.exception))
        self.assertEqual(self.config.read_bytes(), original)
        self.assertIsNone(self.registry.find("a@example.test"))
        self.assertEqual({path.name for path in self.root.iterdir()}, {"config.json", "oauth.db"})

    def test_an_existing_disabled_account_stays_disabled(self):
        record = self.registry.new("a@example.test")
        self.assertTrue(self.registry.save(record, "synthetic-unrelated-password", initial=True))
        self.assertTrue(self.registry.disable(self.registry.find(record.username)))
        connect = Mock()
        scrub_legacy_accounts(self.config, self.database, self.legacy, connect)
        self.assertIsNone(self.registry.find(record.username).credential)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), self.base)
        connect.assert_not_called()
