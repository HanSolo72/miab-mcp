"""Verify the configured public OAuth routes through the local nginx listener."""

import argparse
import io
import json
import re
import subprocess
import sys
from http.client import parse_headers


RESOURCE = "/miab-mcp/mcp"
ISSUER = "/miab-mcp"
RESOURCE_METADATA = "/.well-known/oauth-protected-resource" + RESOURCE
SERVER_METADATA = "/.well-known/oauth-authorization-server" + ISSUER
ROUTE_NOT_FOUND = 44


class ProbeError(Exception):
    def __init__(self, path, detail, *, status=None):
        super().__init__(f"HTTPS check at {path}: {detail}")
        self.status = status


def get(host, path, expected):
    result = subprocess.run([
        "curl", "--disable", "--silent", "--show-error", "--noproxy", "*", "--http1.1",
        "--resolve", f"{host}:443:127.0.0.1", "--connect-timeout", "3", "--max-time", "8",
        "--include", "--header", "Accept: application/json, text/event-stream", f"https://{host}{path}",
    ], capture_output=True, check=False)
    if result.returncode:
        raise ProbeError(path, result.stderr.decode(errors="replace").strip() or f"curl exited {result.returncode}.")
    head, separator, body = result.stdout.partition(b"\r\n\r\n")
    status_line, _, fields = head.partition(b"\r\n")
    match = re.match(rb"HTTP/1\.[01] (\d{3})(?: |$)", status_line)
    if not separator or match is None:
        raise ProbeError(path, "invalid HTTP response.")
    status = int(match[1])
    if status != expected:
        raise ProbeError(path, f"HTTP {status}, expected HTTP {expected}.", status=status)
    return parse_headers(io.BytesIO(fields + b"\r\n\r\n")), body


def verify_metadata(host, path, **expected):
    _, body = get(host, path, 200)
    try:
        metadata = json.loads(body)
    except ValueError as error:
        raise ProbeError(path, "HTTP 200 without valid JSON metadata.") from error
    if not isinstance(metadata, dict) or any(metadata.get(key) != value for key, value in expected.items()):
        fields = ", ".join(expected)
        raise ProbeError(path, f"HTTP 200 with unexpected metadata ({fields}).")


def verify(host):
    origin = f"https://{host}"
    headers, _ = get(host, RESOURCE, 401)
    challenge = f'resource_metadata="{origin}{RESOURCE_METADATA}"'
    if not any(
        value.lower().startswith("bearer ") and challenge in (part.strip() for part in value[7:].split(","))
        for value in headers.get_all("WWW-Authenticate", [])
    ):
        raise ProbeError(RESOURCE, "HTTP 401 without the expected Bearer OAuth discovery header.")
    verify_metadata(host, RESOURCE_METADATA, resource=origin + RESOURCE, authorization_servers=[origin + ISSUER])
    verify_metadata(host, SERVER_METADATA, issuer=origin + ISSUER)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hostname")
    args = parser.parse_args()
    try:
        verify(args.hostname)
    except ProbeError as error:
        print(error, file=sys.stderr)
        return ROUTE_NOT_FOUND if error.status == 404 else 1
    print("HTTPS check passed for MCP and both OAuth metadata routes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
