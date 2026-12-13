"""Check marker activation and removal without a live Roundcube install."""

import unittest
from tools.configure_roundcube import BLOCK, edit_config


class ConfigureRoundcubeTests(unittest.TestCase):
    def test_enable_is_idempotent_and_disable_restores_original(self):
        for config in (b"<?php\n$config = [];\n", b"<?php\n$config = [];\n?>\n"):
            enabled = edit_config(config, True)
            self.assertEqual(enabled.count(BLOCK), 1)
            self.assertEqual(edit_config(enabled, True), enabled)
            self.assertEqual(edit_config(enabled, False), config)

    def test_damaged_marker_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "marker was changed"):
            edit_config(b"<?php\n// BEGIN MIAB-MCP plugin activation\n", True)


if __name__ == "__main__":
    unittest.main()
