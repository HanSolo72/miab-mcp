"""Check catalog completeness, language negotiation and CLI selection."""

import contextlib
import io
import os
import runpy
import sys
import unittest
from string import Formatter
from types import ModuleType
from unittest.mock import patch

from miab_mcp.i18n import DEFAULT_LOCALE, MESSAGES, select_locale, translate


class I18nTests(unittest.TestCase):
    def test_catalogs_match_english_keys_and_placeholders(self):
        def fields(message):
            return [field for _, field, _, _ in Formatter().parse(message) if field is not None]

        baseline = MESSAGES[DEFAULT_LOCALE]
        for locale, messages in MESSAGES.items():
            with self.subTest(locale=locale):
                self.assertEqual(messages.keys(), baseline.keys())
                for key, message in messages.items():
                    self.assertTrue(message.strip(), key)
                    self.assertCountEqual(fields(message), fields(baseline[key]), key)

    def test_english_fallback(self):
        self.assertEqual(translate("sudo_required", "unknown"), MESSAGES["en"]["sudo_required"])
        with patch.dict(MESSAGES, {"fr": {}}):
            self.assertEqual(translate("sudo_required", "fr"), MESSAGES["en"]["sudo_required"])

    def test_language_selection_edge_cases(self):
        for header, expected in {
            "": "en",
            "ja-JP, *": "en",
            "es-MX, *": "es",
            "FR-ca;Q=0.800, de-CH; q=0.8": "fr",
            "de-CH;q=0.8, fr;q=0.8": "de",
            "fr;q=0, de": "de",
            "fr;q=0.000, de;q=0": "en",
            "fr;q=1.1, de;q=0.7": "de",
            "fr;q=oops, de;q=0.7": "de",
            "fr;q=0.1234, de;q=0.7": "de",
            "fr;q=1;q=0, de": "de",
            "fr-?, de": "de",
            "fr-CA, de;q=0.8, en;q=0.5": "fr",
            "es-419, en;q=0.2": "es",
            "it-CH, en;q=0.2": "it",
            "ru-RU, en;q=0.2": "ru",
            "ka-GE, en;q=0.2": "ka",
            "pt": "pt-PT",
            "pt-AO": "pt-PT",
            "PT-br, pt-PT;q=0.9": "pt-BR",
            "pt-BR;q=0, pt-PT;q=0.5": "pt-PT",
            "pt-PT;q=0.8, pt-BR;q=0.8": "pt-PT",
            "pt-BR;q=0.8, pt-PT;q=0.8": "pt-BR",
            "pt;q=0.7, nl-BE;q=0.8": "nl",
            "no-NO": "nb",
            "nb-NO": "nb",
        }.items():
            with self.subTest(header=header):
                self.assertEqual(select_locale(header), expected)

    def test_supported_european_locales_and_distinct_portuguese_catalogs(self):
        for tag in (
            "bg-BG", "cs-CZ", "da-DK", "el-GR", "et-EE", "fi-FI", "hr-HR", "hu-HU",
            "lt-LT", "lv-LV", "nb-NO", "nl-NL", "pl-PL", "ro-RO", "sk-SK", "sv-SE", "tr-TR",
        ):
            with self.subTest(tag=tag):
                locale = select_locale(tag + ", en;q=0.5")
                self.assertEqual(locale, tag.split("-")[0])
                self.assertNotEqual(translate("oauth_connect_title", locale), translate("oauth_connect_title", "en"))
        self.assertNotEqual(translate("oauth_connect_title", "pt-BR"), translate("oauth_connect_title", "pt-PT"))

    def test_setup_cli_language_and_default(self):
        # The command exits before file locking or group lookup in this test.
        unix_modules = {name: ModuleType(name) for name in ("fcntl", "grp")} if os.name == "nt" else {}
        for flags, expected in (
            (["--language", "fr"], "Exécutez cette commande avec sudo."),
            (["--language", "es"], "Ejecuta este comando con sudo."),
            (["--language", "it"], "Esegui questo comando con sudo."),
            (["--language", "ru"], "Запустите эту команду с sudo."),
            (["--language", "ka"], "გაუშვით ეს ბრძანება sudo-თი."),
            (["--language", "de"], "Führe diesen Befehl mit sudo aus."),
            (["--language", "en"], "Run this command with sudo."),
            ([], "Run this command with sudo."),
        ):
            with self.subTest(flags=flags), patch.dict(sys.modules, unix_modules), patch.object(
                os, "geteuid", return_value=1000, create=True
            ), patch.object(sys, "argv", ["configure", *flags, "setup"]):
                output = io.StringIO()
                with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as stopped:
                    runpy.run_module("miab_mcp.configure", run_name="__main__")
                self.assertEqual(stopped.exception.code, 1)
                self.assertEqual(output.getvalue().strip(), expected)
