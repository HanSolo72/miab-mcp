"""Public OAuth routes and the server-side Roundcube consent hand-off."""

from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit

import anyio
from oauthlib.common import add_params_to_uri
from oauthlib.oauth2.rfc6749.errors import OAuth2Error
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .i18n import select_locale, translate
from .oauth_protocol import AUTH_METHODS, protocol, valid_redirect
from .oauth_store import valid_tools
from .oauth_store import (
    GRANT_LIFETIME, ISSUER_PATH, MANAGED_TOOLS_SCOPE, MOVE_TOOL, PREFIX, READ_TOOLS, RESOURCE_METADATA, RESOURCE_PATH, RESOURCE_SCOPES, SCOPE,
    SERVER_METADATA, TOOLS, WRITE_SCOPES,
    OAuthStore, digest, now, random_token,
)


LOG = logging.getLogger("miab_mcp")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
LIMIT = 16_384
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


class ConsentError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code = code
        self.status = status


def json_reply(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=NO_STORE)


def parameters(raw: str) -> dict:
    if len(raw) > LIMIT:
        raise ValueError
    pairs = parse_qsl(raw, keep_blank_values=True, max_num_fields=32, errors="strict")
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError
    return result


async def bounded_body(request: Request) -> str:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > LIMIT:
            raise ValueError
        body.extend(chunk)
    return body.decode("utf-8")


class PublicOAuth:
    def __init__(self, origin: str, store: OAuthStore):
        self.origin = origin
        self.issuer = origin + ISSUER_PATH
        self.resource = origin + RESOURCE_PATH
        self.store = store
        self.capacity = anyio.CapacityLimiter(4)

    @property
    def challenge(self) -> str:
        return f'Bearer resource_metadata="{self.origin}{RESOURCE_METADATA}", scope="{SCOPE}"'

    def server_metadata(self) -> dict:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": self.origin + PREFIX + "/authorize",
            "token_endpoint": self.origin + PREFIX + "/token",
            "registration_endpoint": self.origin + PREFIX + "/register",
            "revocation_endpoint": self.origin + PREFIX + "/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "scopes_supported": [*RESOURCE_SCOPES, "offline_access"],
        }

    async def handle(self, request: Request) -> Response:
        path, method = request.url.path, request.method
        if path not in {SERVER_METADATA, RESOURCE_METADATA, *(PREFIX + x for x in ("/authorize", "/token", "/register", "/revoke"))}:
            return json_reply({"error": "not_found"}, 404)
        required = "GET" if path in (SERVER_METADATA, RESOURCE_METADATA, PREFIX + "/authorize") else "POST"
        if method != required:
            return json_reply({"error": "method_not_allowed"}, 405)

        try:
            if path == SERVER_METADATA:
                return json_reply(self.server_metadata())
            if path == RESOURCE_METADATA:
                return json_reply({
                    "resource": self.resource, "authorization_servers": [self.issuer],
                    "bearer_methods_supported": ["header"], "scopes_supported": list(RESOURCE_SCOPES),
                })
            if path == PREFIX + "/authorize":
                locale = select_locale(request.headers.get("Accept-Language", ""))
                query = request.scope.get("query_string", b"").decode("ascii")
                return await anyio.to_thread.run_sync(self.authorize, query, locale, limiter=self.capacity)
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if path == PREFIX + "/register":
                if content_type != "application/json":
                    raise ValueError
                data = json.loads(await bounded_body(request))
                return await anyio.to_thread.run_sync(self.register, data, limiter=self.capacity)
            if content_type != "application/x-www-form-urlencoded" or request.url.query:
                raise ValueError
            body = await bounded_body(request)
            args = parameters(body)
            if path == PREFIX + "/token":
                if args.get("resource", self.resource) != self.resource:
                    return json_reply({"error": "invalid_target"}, 400)
                if args.get("grant_type") not in ("authorization_code", "refresh_token"):
                    return json_reply({"error": "unsupported_grant_type"}, 400)
                if args["grant_type"] == "authorization_code" and not VERIFIER.fullmatch(args.get("code_verifier", "")):
                    return json_reply({"error": "invalid_grant"}, 400)
            auth = request.headers.getlist("authorization")
            if len(auth) > 1:
                raise ValueError
            headers = {"Content-Type": content_type}
            if auth:
                headers["Authorization"] = auth[0]
            return await anyio.to_thread.run_sync(self.exchange, path, body, headers, limiter=self.capacity)
        except (ValueError, UnicodeError):
            return json_reply({"error": "invalid_request"}, 400)
        except OAuth2Error as error:
            return json_reply({"error": error.error}, error.status_code)
        except sqlite3.Error:
            return json_reply({"error": "temporarily_unavailable"}, 503)

    def register(self, data: dict) -> JSONResponse:
        if not isinstance(data, dict):
            raise ValueError
        name = data.get("client_name", "MCP client")
        redirects = data.get("redirect_uris")
        method = data.get("token_endpoint_auth_method", "client_secret_basic")
        grants = data.get("grant_types", ["authorization_code"])
        responses = data.get("response_types", ["code"])
        if (
            not isinstance(name, str) or not name.strip() or len(name) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or not isinstance(redirects, list) or not 1 <= len(redirects) <= 8 or not all(valid_redirect(uri) for uri in redirects)
            or method not in AUTH_METHODS
            or not isinstance(grants, list) or "authorization_code" not in grants
            or any(item not in ("authorization_code", "refresh_token") for item in grants)
            or responses != ["code"]
        ):
            return json_reply({"error": "invalid_client_metadata"}, 400)
        client_id = random_token()
        secret = None if method == "none" else random_token()
        created = now()
        with self.store.session(write=True) as db:
            self.store.prune(db)
            count = db.execute("SELECT COUNT(*) FROM oauth_client").fetchone()[0]
            recent = db.execute("SELECT COUNT(*) FROM oauth_client WHERE created > ?", (created - 60,)).fetchone()[0]
            if count >= 256 or recent >= 30:
                return json_reply({"error": "temporarily_unavailable"}, 429)
            db.execute("INSERT INTO oauth_client VALUES (?, ?, ?, ?, ?, ?)", (
                client_id, name.strip(), json.dumps(redirects), method, digest(secret) if secret else None, created,
            ))
        result = {
            "client_id": client_id, "client_id_issued_at": created, "client_name": name.strip(),
            "redirect_uris": redirects, "token_endpoint_auth_method": method,
            "response_types": ["code"], "grant_types": ["authorization_code", "refresh_token"],
        }
        if secret:
            result.update(client_secret=secret, client_secret_expires_at=0)
        LOG.info("oauth_registration=dynamic client=%s auth_method=%s", client_id, method)
        return json_reply(result, 201)

    def authorize(self, query: str, locale: str) -> Response:
        args = parameters(query)
        if args.get("resource", self.resource) != self.resource:
            return json_reply({"error": "invalid_target"}, 400)
        if (
            args.get("response_type") != "code" or not args.get("redirect_uri")
            or args.get("code_challenge_method") != "S256"
            or not CHALLENGE.fullmatch(args.get("code_challenge", ""))
        ):
            return json_reply({"error": "invalid_request"}, 400)
        uri = self.origin + PREFIX + "/authorize?" + urlencode(args)
        with self.store.session(write=True) as db:
            self.store.prune(db)
            protocol(db, self.resource).validate_authorization_request(uri)
            if db.execute("SELECT COUNT(*) FROM oauth_request").fetchone()[0] >= 128:
                return json_reply({"error": "temporarily_unavailable"}, 429)
            request_id = random_token()
            db.execute("INSERT INTO oauth_request VALUES (?, ?, ?, ?)", (request_id, uri, args["client_id"], now() + 600))
        title = html.escape(translate("oauth_connect_title", locale))
        instructions = html.escape(translate("oauth_connect_instructions", locale))
        label = html.escape(translate("oauth_connect_link", locale))
        language = html.escape(locale, quote=True)
        link = "/mail/?" + urlencode({"_task": "settings", "_action": "plugin.miab-mcp-consent", "_miab_oauth": request_id})
        # A same-site navigation established by a browser click preserves Roundcube's Strict cookie.
        return HTMLResponse(
            f'<!doctype html><html lang="{language}"><meta charset="utf-8"><title>{title}</title>'
            f'<h1>{title}</h1><p>{instructions}</p><p><a href="{html.escape(link, quote=True)}">{label}</a></p>',
            headers={**NO_STORE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"},
        )

    def exchange(self, path: str, body: str, headers: dict) -> Response:
        with self.store.session(write=True) as db:
            self.store.prune(db)
            server = protocol(db, self.resource)
            handler = server.create_token_response if path == PREFIX + "/token" else server.create_revocation_response
            result_headers, data, status = handler(self.origin + path, http_method="POST", body=body, headers=headers)
        return Response(data, status_code=status, headers={**result_headers, **NO_STORE})

    def preview(self, request_id: str, account, choices: tuple[str, ...]) -> dict:
        with self.store.session(write=True) as db:
            selection, enabled = self.store.folder_defaults(db, account)
            if not enabled or not self.store.mailbox_enabled(db, account):
                raise ConsentError("oauth_unavailable", 409)
            row = db.execute("""
                SELECT r.id, r.expires, r.uri, r.client, c.name FROM oauth_request r JOIN oauth_client c ON c.id = r.client
                WHERE r.id = ? AND r.expires > ?
            """, (request_id, now())).fetchone()
            if row is None:
                raise ConsentError("oauth_expired", 404)
            folders = choices if selection is None else tuple(folder for folder in selection if folder in choices)
            if not folders:
                raise ConsentError("invalid_selection")
            # Reloading the consent page replaces only this account's pending confirmation.
            db.execute("DELETE FROM oauth_consent WHERE request_id = ? AND account = ?", (request_id, account.account_id))
            consent_id = random_token()
            db.execute("INSERT INTO oauth_consent VALUES (?, ?, ?, ?, ?, ?)", (
                consent_id, request_id, account.account_id, account.username,
                json.dumps(None if selection is None else folders), row["expires"],
            ))
            redirect = parameters(urlsplit(row["uri"]).query)["redirect_uri"]
            return {
                "consent": consent_id, "client_name": row["name"], "callback_host": urlsplit(redirect).netloc,
                "folders": folders, "mode": "all" if selection is None else "selected",
                "tools": {tool: tool in READ_TOOLS for tool in TOOLS},
                "replacements": self.store.replacement_candidates(db, account, row["client"], self.resource, redirect),
            }

    def decide(
        self, consent_id: str, account, approved: bool, tools: list[str] | None = None,
        replacement: str | None = None,
    ) -> str:
        with self.store.session(write=True) as db:
            row = db.execute("""
                SELECT c.folders, r.id, r.uri, r.client FROM oauth_consent c JOIN oauth_request r ON r.id = c.request_id
                WHERE c.id = ? AND c.account = ? AND c.username = ? AND c.expires > ? AND r.expires > ?
            """, (consent_id, account.account_id, account.username, now(), now())).fetchone()
            if row is None:
                raise ConsentError("oauth_expired", 404)
            params = parameters(urlsplit(row["uri"]).query)
            if approved:
                if not tools or not valid_tools(tools):
                    raise ConsentError("oauth_invalid_tools")
                current_scope, enabled = self.store.folder_defaults(db, account)
                if not enabled or not self.store.mailbox_enabled(db, account):
                    raise ConsentError("oauth_unavailable", 409)
                folders = json.loads(row["folders"])
                if current_scope is not None and (folders is None or not set(folders).issubset(current_scope)):
                    raise ConsentError("oauth_changed", 409)
                expires = now() + GRANT_LIFETIME
                approval = (row["client"], row["folders"], expires, int(MOVE_TOOL in tools), json.dumps(tools))
                if replacement is not None:
                    candidates = self.store.replacement_candidates(
                        db, account, row["client"], self.resource, params["redirect_uri"],
                    )
                    if replacement not in {candidate["id"] for candidate in candidates}:
                        raise ConsentError("oauth_replacement_unavailable", 409)
                    grant = replacement
                    db.execute("""
                        UPDATE oauth_grant SET client = ?, folders = ?, expires = ?, allow_move = ?, tools = ?,
                            managed_tools = 1, scope_version = scope_version + 1
                        WHERE id = ?
                    """, (*approval, grant))
                    db.execute("DELETE FROM oauth_token WHERE grant_id = ?", (grant,))
                    db.execute("DELETE FROM oauth_code WHERE grant_id = ?", (grant,))
                else:
                    count = db.execute("""
                        SELECT COUNT(*) FROM oauth_grant WHERE account = ? AND revoked = 0 AND expires > ?
                    """, (account.account_id, now())).fetchone()[0]
                    if count >= 16:
                        raise ConsentError("oauth_limit", 409)
                    grant = random_token()
                    db.execute("""
                        INSERT INTO oauth_grant(id, account, username, resource, client, folders, expires,
                            allow_move, tools, managed_tools)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """, (grant, account.account_id, account.username, self.resource, *approval))
                server = protocol(db, self.resource)
                requested_scopes, _ = server.validate_authorization_request(row["uri"])
                scopes = [scope for scope in requested_scopes if scope not in WRITE_SCOPES.values() and scope != MANAGED_TOOLS_SCOPE]
                scopes.append(MANAGED_TOOLS_SCOPE)
                scopes.extend(scope for tool, scope in WRITE_SCOPES.items() if tool in tools)
                headers, _, status = server.create_authorization_response(
                    row["uri"], scopes=scopes, credentials={"user": grant},
                )
                redirect = headers.get("Location")
                if status != 302 or not redirect:
                    raise ConsentError("oauth_expired", 400)
                db.execute("""
                    UPDATE mailbox_account SET credential_setup_expires = NULL
                    WHERE account_id = ? AND username = ? AND credential_setup_expires IS NOT NULL
                """, (account.account_id, account.username))
            else:
                redirect = add_params_to_uri(params["redirect_uri"], {"error": "access_denied"})
                if "state" in params:
                    redirect = add_params_to_uri(redirect, {"state": params["state"]})
            db.execute("DELETE FROM oauth_request WHERE id = ?", (row["id"],))
            db.execute("DELETE FROM oauth_consent WHERE request_id = ?", (row["id"],))
        return add_params_to_uri(redirect, {"iss": self.issuer})
