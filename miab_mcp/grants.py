"""Read and update the token state used when migrating file-based accounts."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

from .settings import Account


LEGACY_GRANTS = Path("/var/lib/miab-mcp/grants.db")


@dataclass(frozen=True)
class Grant:
    revoked: bool = False
    last_used: int | None = None
    folders_overridden: bool = False
    folders: tuple[str, ...] | None = None

    def apply(self, account: Account) -> Account:
        return replace(account, folders=self.folders) if self.folders_overridden else account


class GrantStore:
    def __init__(self, path: Path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS grant_state (
                    digest TEXT PRIMARY KEY,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    last_used INTEGER,
                    folders TEXT
                )
            """)

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=2)

    def get(self, digest: str) -> Grant:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT revoked, last_used, folders FROM grant_state WHERE digest = ?", (digest,),
            ).fetchone()
        if row is None:
            return Grant()
        revoked, last_used, serialized = row
        folders = json.loads(serialized) if serialized is not None else None
        return Grant(bool(revoked), last_used, serialized is not None, tuple(folders) if folders is not None else None)

    def set_folders(self, digest: str, folders: list[str] | None) -> bool:
        with closing(self.connect()) as db, db:
            result = db.execute("""
                INSERT INTO grant_state (digest, folders) VALUES (?, ?)
                ON CONFLICT(digest) DO UPDATE SET folders = excluded.folders
                WHERE grant_state.revoked = 0
            """, (digest, json.dumps(folders)))
            return result.rowcount == 1

    def revoke(self, digest: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO grant_state (digest, revoked) VALUES (?, 1)
                ON CONFLICT(digest) DO UPDATE SET revoked = 1
            """, (digest,))

    def record_use(self, digest: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO grant_state (digest, last_used) VALUES (?, ?)
                ON CONFLICT(digest) DO UPDATE
                SET last_used = MAX(COALESCE(grant_state.last_used, 0), excluded.last_used)
                WHERE grant_state.revoked = 0
            """, (digest, int(time.time())))
