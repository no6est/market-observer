"""Keep the SQLite database as append-only generations in a private R2 bucket.

Every save adds a new object; nothing is overwritten. A run stops when the
database cannot be restored, is corrupt, or lost rows, so an empty or damaged
file never becomes the newest generation.

Uses only the standard library and the AWS CLI, so it can run outside the
environment that holds third-party packages. Credentials and the endpoint come
from AWS_* environment variables.

Commands:
    restore --db PATH [--key KEY]   fetch the newest (or given) generation
    save --db PATH                  verify and add a new generation
    seed --db PATH                  add the first generation to an empty bucket
    check                           try the bucket with small test files only
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DAILY = "daily/"
MONTHLY = "monthly/"
CHECK_KEY = "check/write-test.txt"
LOCK_CHECK_KEY = "daily/lock-test.txt"
_KEY_PATTERN = re.compile(r"(daily/\d{4}-\d{2}-\d{2}T\d{6}Z|monthly/\d{4}-\d{2})\.db\.gz")

# Collected data that cannot be fetched again. It only ever grows.
_COUNT_QUERIES = {
    "price_data": "SELECT COUNT(*) FROM price_data WHERE close IS NOT NULL",
    "articles": "SELECT COUNT(*) FROM articles",
    "community_posts": "SELECT COUNT(*) FROM community_posts",
}


class SnapshotError(Exception):
    """The database must not be used or saved."""


def _aws(*args: str) -> dict[str, Any]:
    """Run an ``aws s3api`` command on the bucket and return its JSON output."""
    command = ["aws", "s3api", args[0], "--bucket", os.environ["R2_BUCKET"], *args[1:],
               "--output", "json"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise SnapshotError(f"aws {args[0]} failed: {result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def _list_keys(prefix: str) -> list[str]:
    """Return the snapshot keys under a prefix, oldest first."""
    objects = _aws("list-objects-v2", "--prefix", prefix).get("Contents") or []
    return sorted(o["Key"] for o in objects if _KEY_PATTERN.fullmatch(o["Key"]))


def _newest() -> str | None:
    keys = _list_keys(DAILY)
    return keys[-1] if keys else None


def inspect(db: Path) -> dict[str, int]:
    """Check integrity and return row counts of the collected tables.

    Raises:
        SnapshotError: The file is missing, corrupt, or has an empty table.
    """
    if not db.is_file():
        raise SnapshotError(f"database not found: {db}")
    try:
        with closing(sqlite3.connect(db)) as conn:
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise SnapshotError(f"integrity check failed: {check}")
            counts = {t: conn.execute(q).fetchone()[0] for t, q in _COUNT_QUERIES.items()}
    except sqlite3.DatabaseError as exc:
        raise SnapshotError(f"database is not readable: {exc}") from exc
    empty = [table for table, count in counts.items() if count == 0]
    if empty:
        raise SnapshotError(f"empty tables: {', '.join(empty)}")
    return counts


def _state_path(db: Path) -> Path:
    return db.with_name(db.name + ".snapshot.json")


def restore(db: Path, key: str | None = None) -> str:
    """Fetch a generation, verify it, and place it at ``db``."""
    if key and not _KEY_PATTERN.fullmatch(key):
        raise SnapshotError(f"not a snapshot key: {key}")
    newest = _newest()
    source = key or newest
    if source is None:
        raise SnapshotError("no snapshot in the bucket; run seed first")

    db.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        packed, unpacked = Path(tmp, "db.gz"), Path(tmp, "db")
        metadata = _aws("get-object", "--key", source, str(packed)).get("Metadata") or {}
        try:
            with gzip.open(packed, "rb") as src, open(unpacked, "wb") as dst:
                shutil.copyfileobj(src, dst)
        except (OSError, EOFError) as exc:
            raise SnapshotError(f"cannot unpack {source}: {exc}") from exc
        counts = inspect(unpacked)
        recorded = json.loads(metadata.get("counts", "null"))
        if recorded != counts:
            raise SnapshotError(f"{source}: recorded {recorded}, found {counts}")
        shutil.move(unpacked, db)

    _state_path(db).write_text(
        json.dumps({"newest": newest, "counts": counts}), encoding="utf-8"
    )
    print(f"restored {source} {counts}")
    return source


def _put(key: str, packed: Path, counts: dict[str, int]) -> None:
    """Upload a new object; fails if the key already exists."""
    _aws("put-object", "--key", key, "--body", str(packed), "--if-none-match", "*",
         "--metadata", json.dumps({"counts": json.dumps(counts)}))


def _upload(db: Path, previous: dict[str, int] | None, now: datetime) -> str:
    """Verify a consistent copy of ``db`` and add it as a new generation."""
    with tempfile.TemporaryDirectory() as tmp:
        copy, packed = Path(tmp, "db"), Path(tmp, "db.gz")
        inspect(db)
        # The backup API also picks up pages that are still in the WAL file.
        with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
        counts = inspect(copy)
        lost = [f"{t} {previous[t]} -> {counts[t]}" for t in counts
                if previous and counts[t] < previous[t]]
        if lost:
            raise SnapshotError(f"rows were lost: {', '.join(lost)}")
        with open(copy, "rb") as src, gzip.open(packed, "wb") as dst:
            shutil.copyfileobj(src, dst)

        key = f"{DAILY}{now:%Y-%m-%dT%H%M%SZ}.db.gz"
        _put(key, packed, counts)
        print(f"saved {key} {counts}")
        monthly = f"{MONTHLY}{now:%Y-%m}.db.gz"
        if monthly not in _list_keys(MONTHLY):
            _put(monthly, packed, counts)
            print(f"saved {monthly}")
    return key


def save(db: Path, now: datetime | None = None) -> str:
    """Add the database as a new generation after a pipeline run."""
    try:
        state = json.loads(_state_path(db).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SnapshotError("the database was not restored by this tool") from exc
    if _newest() != state["newest"]:
        raise SnapshotError("another run saved a newer snapshot; not saving")
    return _upload(db, state["counts"], now or datetime.now(timezone.utc))


def seed(db: Path, now: datetime | None = None) -> str:
    """Add the first generation. Refuses if the bucket already has one."""
    if _newest() is not None:
        raise SnapshotError("the bucket already has snapshots")
    return _upload(db, None, now or datetime.now(timezone.utc))


def check() -> None:
    """Try write, read, no-overwrite, delete and the lock without the database.

    The lock test leaves one small file under ``daily/`` until its lock ends.
    Its name is not a snapshot key, so restore and save ignore it.
    """
    with tempfile.TemporaryDirectory() as tmp:
        sent, received = Path(tmp, "sent"), Path(tmp, "received")
        sent.write_text("market-observer write test", encoding="utf-8")

        _aws("delete-object", "--key", CHECK_KEY)  # left over from a failed check
        _put(CHECK_KEY, sent, {"test": 1})
        print("ok: write")
        metadata = _aws("get-object", "--key", CHECK_KEY, str(received)).get("Metadata") or {}
        if received.read_bytes() != sent.read_bytes() or metadata.get("counts") != '{"test": 1}':
            raise SnapshotError("the file read back differs from the one written")
        print("ok: read back, content and record match")
        try:
            _put(CHECK_KEY, sent, {"test": 2})
        except SnapshotError as exc:
            if "PreconditionFailed" not in str(exc):
                raise
        else:
            raise SnapshotError("an existing file was overwritten")
        print("ok: overwrite refused")
        _aws("delete-object", "--key", CHECK_KEY)
        print("ok: test file deleted")

        if not _aws("list-objects-v2", "--prefix", LOCK_CHECK_KEY).get("Contents"):
            _put(LOCK_CHECK_KEY, sent, {"test": 1})
        try:
            _aws("delete-object", "--key", LOCK_CHECK_KEY)
        except SnapshotError as exc:
            print(f"ok: delete under {DAILY} refused ({exc})")
        else:
            raise SnapshotError(f"no lock: a file under {DAILY} could be deleted")
    print(f"snapshots in the bucket: {len(_list_keys(DAILY))}")


def main(argv: list[str] | None = None) -> int:
    """Run a command; return 1 when the database must not be used."""
    parser = argparse.ArgumentParser(description="SQLite generations in R2")
    parser.add_argument("command", choices=["restore", "save", "seed", "check"])
    parser.add_argument("--db", type=Path, default=Path("data/market_obs.db"))
    parser.add_argument("--key", default=None, help="generation to restore (default: newest)")
    args = parser.parse_args(argv)
    try:
        if args.command == "restore":
            restore(args.db, args.key or None)
        elif args.command == "save":
            save(args.db)
        elif args.command == "seed":
            seed(args.db)
        else:
            check()
    except SnapshotError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
