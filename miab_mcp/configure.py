"""Configure the MIAB host and service key for Roundcube enrollment."""

from __future__ import annotations

import argparse
import fcntl
import grp
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from .i18n import DEFAULT_LOCALE, MESSAGES, translate
from .settings import DEFAULT_CONFIG, HOSTNAME, load_config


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--language", choices=tuple(MESSAGES), default=DEFAULT_LOCALE)
    commands = parser.add_subparsers(dest="command", required=True)
    setup_command = commands.add_parser("setup")
    setup_command.add_argument("--imap-host", help="Override the hostname from /etc/mailinabox.conf.")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, translate("sudo_required", args.language) + "\n")
    try:
        with args.config.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            setup(args.config, args.language, args.imap_host)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, translate("config_error", args.language) + f": {error}\n")


if __name__ == "__main__":
    main()
