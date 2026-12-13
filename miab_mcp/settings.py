"""Service configuration and compatibility with file-based accounts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CONFIG = Path("/etc/miab-mcp/config.json")
HEX_KEY = re.compile(r"[0-9a-f]{64}")
HOSTNAME = re.compile(r"(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?")


@dataclass(frozen=True)
class Account:
    account_id: str
    username: str
    password: str
    folders: tuple[str, ...] | None
    token_digest: str | None
    roundcube_drafts_folder: str | None = None
    roundcube_sent_folder: str | None = None


@dataclass(frozen=True)
class Settings:
    imap_host: str
    signing_key: bytes
    accounts: tuple[Account, ...]
    has_legacy_accounts: bool = False


def load_config(path: Path) -> Settings:
    return parse_config(json.loads(path.read_text(encoding="utf-8")))


def parse_config(raw: dict) -> Settings:
    if not isinstance(raw, dict) or not isinstance(raw.get("accounts", {}), dict):
        raise ValueError("Invalid configuration object.")
    host = raw["imap_host"]
    key = raw["signing_key"]
    if not isinstance(host, str) or not HOSTNAME.fullmatch(host):
        raise ValueError("Invalid IMAP hostname.")
    if not isinstance(key, str) or not HEX_KEY.fullmatch(key):
        raise ValueError("Invalid signing key.")
    accounts = []
    usernames, digests = set(), set()
    for account_id, item in raw.get("accounts", {}).items():
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", account_id):
            raise ValueError("Invalid mailbox account ID.")
        username, password = item["username"], item["password"]
        digest = item.get("token_digest")
        folders = item["folders"]
        if not isinstance(username, str) or not username or username.casefold() in usernames:
            raise ValueError("Mailbox addresses must be distinct.")
        if not isinstance(password, str) or not password:
            raise ValueError("Each file-based account requires an IMAP password.")
        if folders is not None and (
            not isinstance(folders, list)
            or not folders
            or any(not isinstance(folder, str) or not folder or len(folder) > 200 for folder in folders)
            or any(any(ord(character) < 32 or ord(character) == 127 for character in folder) for folder in folders)
            or len(set(folders)) != len(folders)
        ):
            raise ValueError("Provide distinct IMAP folder names, or use all personal folders.")
        if digest is not None and (not isinstance(digest, str) or not HEX_KEY.fullmatch(digest) or digest in digests):
            raise ValueError("Invalid or duplicate token digest.")
        folder_allowlist = tuple(folders) if folders is not None else None
        accounts.append(Account(account_id, username, password, folder_allowlist, digest))
        usernames.add(username.casefold())
        if digest is not None:
            digests.add(digest)
    return Settings(host, bytes.fromhex(key), tuple(accounts), "accounts" in raw)
