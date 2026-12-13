"""Manage the add-on's reversible block in MIAB's Roundcube configuration."""

import argparse
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path


BLOCK = b"""
// BEGIN MIAB-MCP plugin activation
if (!in_array('miab_mcp', $config['plugins'] ?? [], true)) {
    $config['plugins'][] = 'miab_mcp';
}
// END MIAB-MCP plugin activation
"""
BEGIN = b"// BEGIN MIAB-MCP plugin activation"
END = b"// END MIAB-MCP plugin activation"


def edit_config(contents: bytes, enable: bool) -> bytes:
    if contents.count(BEGIN) != contents.count(BLOCK) or contents.count(END) != contents.count(BLOCK):
        raise ValueError("The MIAB-MCP configuration marker was changed. Review the file before continuing.")
    if contents.count(BLOCK) > 1:
        raise ValueError("Multiple MIAB-MCP markers exist.")
    if not enable:
        return contents.replace(BLOCK, b"", 1)
    if BLOCK in contents:
        return contents
    if not contents.lstrip().startswith(b"<?php"):
        raise ValueError("The Roundcube configuration does not start with PHP.")
    closing = re.search(rb"\?>[ \t\r\n]*\Z", contents)
    position = closing.start() if closing else len(contents)
    return contents[:position] + BLOCK + contents[position:]


def update(path: Path, enable: bool, php: str) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("The Roundcube configuration must be a regular file.")
    current = path.read_bytes()
    result = edit_config(current, enable)
    if result == current:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(result)
    try:
        # Validate before affecting Webmail. Ignore PHP configuration overrides in the linter.
        subprocess.run([php, "-n", "-l", os.fspath(temp)], check=True)
        if path.is_symlink() or path.read_bytes() != current:
            raise ValueError("The Roundcube configuration changed during activation. Retry the command.")
        os.chown(temp, info.st_uid, info.st_gid)
        temp.chmod(stat.S_IMODE(info.st_mode))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--php", default="php")
    args = parser.parse_args()
    try:
        update(args.path, args.action == "enable", args.php)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not update Roundcube configuration: {error}\n")


if __name__ == "__main__":
    main()
