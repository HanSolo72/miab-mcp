"""Manage the add-on's exact-match locations in the MIAB per-host include."""

import argparse
import os
import stat
import tempfile
from pathlib import Path


LOCATIONS = (
    ("/miab-mcp/mcp", "/mcp"),
    ("/.well-known/oauth-protected-resource/miab-mcp/mcp", ""),
    ("/.well-known/oauth-authorization-server/miab-mcp", ""),
    ("/miab-mcp/oauth/authorize", ""),
    ("/miab-mcp/oauth/token", ""),
    ("/miab-mcp/oauth/register", ""),
    ("/miab-mcp/oauth/revoke", ""),
)
BEGIN = b"# BEGIN MIAB-MCP OAuth proxy"
END = b"# END MIAB-MCP OAuth proxy"
BLOCK = b"\n" + BEGIN + b"\n" + "".join(
    f"""location = {external} {{
    access_log off;
    client_max_body_size 32k;
    proxy_pass http://127.0.0.1:18766{internal};
    proxy_set_header Host $host;
    proxy_set_header Connection "";
    proxy_http_version 1.1;
    proxy_buffering off;
    proxy_redirect off;
}}
""" for external, internal in LOCATIONS
).encode("ascii") + END + b"\n"


def edit_config(contents: bytes, enable: bool) -> bytes:
    if contents.count(BEGIN) != contents.count(BLOCK) or contents.count(END) != contents.count(BLOCK):
        raise ValueError("The MIAB-MCP proxy marker was changed.")
    if contents.count(BLOCK) > 1:
        raise ValueError("Multiple MIAB-MCP proxy blocks exist.")
    if not enable:
        return contents.replace(BLOCK, b"", 1)
    return contents if BLOCK in contents else contents + BLOCK


def update(path: Path, enable: bool) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError("MIAB's per-host include must be a regular file.")
    current = path.read_bytes() if info is not None else b""
    output = edit_config(current, enable)
    if output == current:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(output)
    try:
        if path.is_symlink() or (info is not None and path.read_bytes() != current) or (info is None and path.exists()):
            raise ValueError("MIAB's per-host include changed during the operation.")
        if info is not None:
            os.chown(temp, info.st_uid, info.st_gid)
            temp.chmod(stat.S_IMODE(info.st_mode))
        else:
            temp.chmod(0o644)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        raise SystemExit(0 if args.path.is_file() and BLOCK in args.path.read_bytes() else 1)
    try:
        update(args.path, args.action == "enable")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not update MIAB host include: {error}\n")


if __name__ == "__main__":
    main()
