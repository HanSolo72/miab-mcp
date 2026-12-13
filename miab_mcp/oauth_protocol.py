"""OAuthLib integration for one audience and mailbox grants."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
from types import SimpleNamespace
from urllib.parse import unquote_plus, urlsplit

from oauthlib.oauth2 import RequestValidator, WebApplicationServer

from .oauth_store import ACCESS_LIFETIME, RESOURCE_SCOPES, SCOPE, OAuthStore, digest, now, random_token


AUTH_METHODS = ("none", "client_secret_basic", "client_secret_post")


def valid_redirect(value: str) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 1024:
        return False
    if not value.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in value) or "\\" in value or "#" in value:
        return False
    try:
        uri = urlsplit(value)
        port = uri.port
    except ValueError:
        return False
    return bool(uri.hostname and not uri.username and not uri.password and "@" not in uri.netloc and (
        uri.scheme == "https"
        or (uri.scheme == "http" and uri.hostname in ("127.0.0.1", "::1", "localhost") and port)
    ))


class OAuthValidator(RequestValidator):
    def __init__(self, db, resource: str):
        self.db = db
        self.resource = resource

    def client_row(self, client_id):
        return self.db.execute("SELECT * FROM oauth_client WHERE id = ?", (client_id,)).fetchone()

    def validate_client_id(self, client_id, request, *args, **kwargs):
        return self.client_row(client_id) is not None

    def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
        client = self.client_row(client_id)
        return bool(client and redirect_uri in json.loads(client["redirects"]))

    def get_default_redirect_uri(self, client_id, request, *args, **kwargs):
        return None

    def validate_response_type(self, client_id, response_type, client, request, *args, **kwargs):
        return response_type == "code"

    def get_default_scopes(self, client_id, request, *args, **kwargs):
        return [SCOPE]

    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        return SCOPE in scopes and set(scopes) <= {*RESOURCE_SCOPES, "offline_access"}

    def is_pkce_required(self, client_id, request):
        return True

    def client_authentication_required(self, request, *args, **kwargs):
        if request.headers.get("Authorization"):
            return True
        client = self.client_row(request.client_id)
        return client is None or client["method"] != "none"

    def authenticate_client_id(self, client_id, request, *args, **kwargs):
        client = self.client_row(client_id)
        if not client or client["method"] != "none" or request.client_secret is not None:
            return False
        request.client = SimpleNamespace(client_id=client_id)
        return True

    def authenticate_client(self, request, *args, **kwargs):
        client_id, secret = request.client_id, request.client_secret
        header = request.headers.get("Authorization")
        method = "client_secret_post"
        if header:
            try:
                scheme, data = header.split(None, 1)
                if scheme.lower() != "basic" or secret is not None:
                    return False
                credentials = base64.b64decode(data, validate=True).decode("utf-8")
                user, separator, password = credentials.partition(":")
                if not separator or (client_id and client_id != unquote_plus(user)):
                    return False
                client_id, secret = unquote_plus(user), unquote_plus(password)
            except (ValueError, binascii.Error):
                return False
            method = "client_secret_basic"
        client = self.client_row(client_id)
        if not client or client["method"] != method or not secret or not hmac.compare_digest(client["secret"], digest(secret)):
            return False
        request.client = SimpleNamespace(client_id=client_id)
        request.client_id = client_id
        return True

    def validate_grant_type(self, client_id, grant_type, client, request, *args, **kwargs):
        return grant_type in ("authorization_code", "refresh_token")

    def save_authorization_code(self, client_id, code, request, *args, **kwargs):
        self.db.execute("""
            INSERT INTO oauth_code(hash, grant_id, client, redirect, challenge, scope, expires)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            digest(code["code"]), request.user, client_id, request.redirect_uri,
            request.code_challenge, " ".join(request.scopes), now() + 120,
        ))

    def code_row(self, code):
        return self.db.execute("""
            SELECT a.* FROM oauth_code a JOIN oauth_grant g ON g.id = a.grant_id
            WHERE a.hash = ? AND a.expires > ? AND g.expires > ? AND g.revoked = 0 AND g.resource = ?
        """, (digest(code), now(), now(), self.resource)).fetchone()

    def validate_code(self, client_id, code, client, request, *args, **kwargs):
        row = self.code_row(code)
        if not row or row["client"] != client_id:
            return False
        request.user = row["grant_id"]
        request.scopes = row["scope"].split()
        return True

    def get_code_challenge(self, code, request):
        row = self.code_row(code)
        return row["challenge"] if row else None

    def get_code_challenge_method(self, code, request):
        return "S256"

    def confirm_redirect_uri(self, client_id, code, redirect_uri, client, request, *args, **kwargs):
        row = self.code_row(code)
        return bool(row and row["client"] == client_id and row["redirect"] == redirect_uri)

    def invalidate_authorization_code(self, client_id, code, request, *args, **kwargs):
        self.db.execute("DELETE FROM oauth_code WHERE hash = ? AND client = ?", (digest(code), client_id))

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        row = self.db.execute("""
            SELECT t.scope, g.id FROM oauth_token t JOIN oauth_grant g ON g.id = t.grant_id
            WHERE t.refresh_hash = ? AND g.client = ? AND g.expires > ? AND g.revoked = 0 AND g.resource = ?
        """, (digest(refresh_token), client.client_id, now(), self.resource)).fetchone()
        if not row:
            return False
        request.user = row["id"]
        request.saved_scope = row["scope"]
        return True

    def get_original_scopes(self, refresh_token, request, *args, **kwargs):
        return request.saved_scope.split()

    def is_within_original_scope(self, request_scopes, refresh_token, request, *args, **kwargs):
        return False

    def rotate_refresh_token(self, request):
        return True

    def save_bearer_token(self, token, request, *args, **kwargs):
        # The token handler and its validators share the same write transaction.
        if request.grant_type == "refresh_token":
            self.db.execute("UPDATE oauth_token SET refresh_hash = NULL WHERE refresh_hash = ?", (digest(request.refresh_token),))
        self.db.execute("""
            INSERT INTO oauth_token(access_hash, refresh_hash, grant_id, scope, expires) VALUES (?, ?, ?, ?, ?)
        """, (
            digest(token["access_token"]), digest(token["refresh_token"]) if token.get("refresh_token") else None,
            request.user, token["scope"], now() + token["expires_in"],
        ))

    def revoke_token(self, token, token_type_hint, request, *args, **kwargs):
        secret_hash = digest(token)
        revoked = self.db.execute("""
            UPDATE oauth_grant SET revoked = 1 WHERE client = ? AND resource = ? AND id IN (
                SELECT grant_id FROM oauth_token WHERE access_hash = ? OR refresh_hash = ?
            )
            RETURNING account
        """, (request.client.client_id, self.resource, secret_hash, secret_hash)).fetchall()
        for row in revoked:
            OAuthStore.clear_inactive_credentials(self.db, row["account"])


def protocol(db, resource: str) -> WebApplicationServer:
    return WebApplicationServer(
        OAuthValidator(db, resource),
        token_generator=lambda request: random_token(),
        refresh_token_generator=lambda request: random_token(),
        token_expires_in=ACCESS_LIFETIME,
    )
