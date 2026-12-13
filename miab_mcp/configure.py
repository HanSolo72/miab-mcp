"""Configure the MIAB host and service key for Roundcube enrollment."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

from imapclient.exceptions import IMAPClientError

from .accounts import MailboxRegistry
from .grants import LEGACY_GRANTS, GrantStore
from .i18n import DEFAULT_LOCALE, MESSAGES, translate
from .mailbox import Mailbox, MailboxError
from .oauth_store import DATABASE, OAuthStore
from .settings import DEFAULT_CONFIG, HOSTNAME, load_config, parse_config


MIAB_CONFIG = Path("/etc/mailinabox.conf")


def primary_hostname(path: Path) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    for line in lines:
        key, separator, value = line.partition("=")
        if separator and key.strip() == "PRIMARY_HOSTNAME":
            host = value.strip()
            return host if HOSTNAME.fullmatch(host) else None
    return None


def save(path: Path, data: dict) -> None:
    import grp

    group_id = grp.getgrnam("miab-mcp").gr_gid
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chown(temp, 0, group_id)
        temp.chmod(0o640)
        load_config(temp)
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def setup(path: Path, locale: str, host: str | None = None) -> None:
    if path.exists():
        raise ValueError(translate("config_exists", locale))
    if host is None:
        host = primary_hostname(MIAB_CONFIG)
        if host is None:
            if not sys.stdin.isatty():
                raise ValueError(translate("interactive_required", locale))
            host = input(translate("imap_host_prompt", locale)).strip()
    data = {"imap_host": host, "signing_key": secrets.token_hex(32)}
    save(path, data)


def scrub_legacy_accounts(
    path: Path, database: Path = DATABASE, legacy_grants: Path = LEGACY_GRANTS, connect=Mailbox.connect,
) -> None:
    path = path.resolve(strict=True)
    with path.open(encoding="utf-8") as source:
        raw = json.load(source)
        original = os.fstat(source.fileno())
    settings = parse_config(raw)
    if not settings.has_legacy_accounts:
        return

    if settings.accounts:
        if not database.is_file():
            raise ValueError("The installed OAuth database does not exist.")
        store = OAuthStore(database)
        registry = MailboxRegistry(store, settings.signing_key)
        missing = tuple(account for account in settings.accounts if registry.find(account.username) is None)
        for account in missing:
            try:
                with connect(settings, account):
                    pass
            except (IMAPClientError, OSError, MailboxError, ValueError):
                raise ValueError("Could not verify a legacy mailbox login.") from None
        registry.import_legacy(missing)
        for account in settings.accounts:
            record = registry.find(account.username)
            if record is None:
                raise ValueError("Could not import a legacy mailbox account.")
            if record.credential is not None:
                registry.unlock(record)
        legacy = GrantStore(legacy_grants) if legacy_grants.is_file() else None
        store.migrate_defaults(settings.accounts, legacy)

    del raw["accounts"]
    # Only the sanitized configuration is written to the replacement file.
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(raw, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            os.fchown(handle.fileno(), original.st_uid, original.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(original.st_mode))
            handle.flush()
            os.fsync(handle.fileno())
        current = path.stat()
        if not os.path.samestat(original, current) or current.st_mtime_ns != original.st_mtime_ns:
            raise ValueError("The configuration changed during cleanup.")
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--language", choices=tuple(MESSAGES), default=DEFAULT_LOCALE)
    commands = parser.add_subparsers(dest="command", required=True)
    setup_command = commands.add_parser("setup")
    setup_command.add_argument("--imap-host", help="Override the hostname from /etc/mailinabox.conf.")
    commands.add_parser("scrub-legacy-accounts")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, translate("sudo_required", args.language) + "\n")
    try:
        with args.config.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.command == "scrub-legacy-accounts":
                scrub_legacy_accounts(args.config)
            else:
                setup(args.config, args.language, args.imap_host)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        message = translate("config_error", args.language)
        if args.command == "setup":
            message += f": {error}"
        parser.exit(1, message + "\n")


if __name__ == "__main__":
    main()
