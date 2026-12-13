"""Verify the MIAB proxy block is exact, reversible and independent."""

import unittest
from tools.configure_oauth_proxy import BLOCK, LOCATIONS, edit_config


class OAuthProxyTests(unittest.TestCase):
    def test_exact_routes_and_reversible_block(self):
        previous = b"location /mcp { proxy_pass http://127.0.0.1:19876; }\n"
        configured = edit_config(previous, True)
        self.assertIn(b"location = /miab-mcp/mcp {", configured)
        self.assertIn(b"proxy_pass http://127.0.0.1:18766/mcp;", configured)
        self.assertNotIn(b"/_internal", BLOCK)
        self.assertEqual(BLOCK.count(b"location = "), len(LOCATIONS))
        self.assertEqual(edit_config(configured, True), configured)
        self.assertEqual(edit_config(configured, False), previous)
