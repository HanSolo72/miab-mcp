"""Check the status, discovery headers and metadata expected from nginx."""

import json
import subprocess
import unittest
from unittest.mock import patch

from tools import check_oauth_https as probe


HOST = "mail.example.test"
ORIGIN = "https://" + HOST


def reply(status, *, headers="", body=None):
    wire = f"HTTP/1.1 {status} Test\r\n{headers}\r\n".encode() + json.dumps(body).encode()
    return subprocess.CompletedProcess([], 0, stdout=wire, stderr=b"")


def responses():
    return [
        reply(401, headers=f'WWW-Authenticate: Bearer resource_metadata="{ORIGIN}{probe.RESOURCE_METADATA}"\r\n'),
        reply(200, body={"resource": ORIGIN + probe.RESOURCE, "authorization_servers": [ORIGIN + probe.ISSUER]}),
        reply(200, body={"issuer": ORIGIN + probe.ISSUER}),
    ]


class OAuthHTTPSProbeTests(unittest.TestCase):
    def test_exact_routes_with_hostname_and_certificate_verification(self):
        with patch.object(probe.subprocess, "run", side_effect=responses()) as run:
            probe.verify(HOST)
        for request, path in zip(run.call_args_list, (probe.RESOURCE, probe.RESOURCE_METADATA, probe.SERVER_METADATA)):
            args = request.args[0]
            self.assertEqual(args[args.index("--resolve") + 1], f"{HOST}:443:127.0.0.1")
            self.assertNotIn("--insecure", args)
            self.assertEqual(args[-1], ORIGIN + path)
        self.assertEqual(run.call_count, 3)

    def test_only_404_requests_a_reload(self):
        cases = ((reply(404), probe.ROUTE_NOT_FOUND), (reply(502), 1), (reply(401), 1))
        for response, code in cases:
            with self.subTest(code=code, response=response.stdout), \
                    patch.object(probe.subprocess, "run", return_value=response), \
                    patch("sys.argv", ["check_oauth_https.py", HOST]), patch("sys.stderr"):
                self.assertEqual(probe.main(), code)

    def test_wrong_issuer_and_transport_failure_are_reported(self):
        different_issuer = responses()[:2] + [reply(200, body={"issuer": "https://elsewhere.test"})]
        with patch.object(probe.subprocess, "run", side_effect=different_issuer):
            with self.assertRaisesRegex(probe.ProbeError, f"{probe.SERVER_METADATA}.*unexpected metadata.*issuer"):
                probe.verify(HOST)
        failure = subprocess.CompletedProcess([], 60, stdout=b"", stderr=b"certificate verification failed")
        with patch.object(probe.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(probe.ProbeError, "certificate verification failed"):
                probe.verify(HOST)
