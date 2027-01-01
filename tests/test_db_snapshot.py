"""Tests for the R2 database generations (R2 is replaced by a dict)."""

from __future__ import annotations

import gzip
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.database import Database
from scripts import db_snapshot
from scripts.db_snapshot import SnapshotError, inspect, main, restore, save, seed

T1 = datetime(2027, 1, 2, 2, 15, tzinfo=timezone.utc)
T2 = datetime(2027, 1, 3, 2, 15, tzinfo=timezone.utc)
KEY1 = "daily/2027-01-02T021500Z.db.gz"
KEY2 = "daily/2027-01-03T021500Z.db.gz"


class FakeBucket(dict):
    """Stored objects, plus the prefixes protected by a bucket lock."""

    locked: tuple[str, ...] = ("daily/", "monthly/")


@pytest.fixture
def bucket(monkeypatch) -> dict[str, tuple[bytes, dict]]:
    """Fake bucket with the same no-overwrite rule as If-None-Match."""
    objects = FakeBucket()

    def fake_aws(command: str, *args: str) -> dict:
        if command == "get-object":
            key, target = args[1], args[2]
            if key not in objects:
                raise SnapshotError("NoSuchKey")
            Path(target).write_bytes(objects[key][0])
            return {"Metadata": objects[key][1]}
        options = dict(zip(args[::2], args[1::2]))
        if command == "list-objects-v2":
            keys = [k for k in objects if k.startswith(options["--prefix"])]
            return {"Contents": [{"Key": k} for k in keys]} if keys else {}
        if command == "delete-object":
            if options["--key"].startswith(objects.locked):
                raise SnapshotError("locked")
            objects.pop(options["--key"], None)
            return {}
        assert command == "put-object" and options["--if-none-match"] == "*"
        if options["--key"] in objects:
            raise SnapshotError("PreconditionFailed")
        objects[options["--key"]] = (
            Path(options["--body"]).read_bytes(), json.loads(options["--metadata"]))
        return {}

    monkeypatch.setattr(db_snapshot, "_aws", fake_aws)
    return objects


def _add(path: Path, n: int) -> None:
    """Add n rows to each collected table through the real schema."""
    Database(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        start = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        for i in range(start, start + n):
            conn.execute("INSERT INTO articles (source, url, title) VALUES ('s', ?, 't')", (f"u{i}",))
            conn.execute("INSERT INTO community_posts (source, url, title) VALUES ('s', ?, 't')", (f"u{i}",))
            conn.execute("INSERT INTO price_data (ticker, timestamp, close) VALUES ('A', ?, 1)", (f"t{i}",))


@pytest.fixture
def seeded(bucket, tmp_path) -> dict:
    """Bucket holding one generation with 3 rows per table."""
    source = tmp_path / "source.db"
    _add(source, 3)
    seed(source, now=T1)
    return bucket


def test_round_trip_adds_a_generation(seeded, tmp_path) -> None:
    db = tmp_path / "data" / "market_obs.db"
    assert restore(db) == KEY1
    _add(db, 2)
    assert save(db, now=T2) == KEY2
    assert set(seeded) == {KEY1, KEY2, "monthly/2027-01.db.gz"}

    other = tmp_path / "other.db"
    assert restore(other) == KEY2
    assert inspect(other)["articles"] == 5
    assert restore(other, key=KEY1) == KEY1
    assert inspect(other)["articles"] == 3


def test_save_includes_rows_still_in_wal(seeded, tmp_path) -> None:
    db = tmp_path / "market_obs.db"
    restore(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO articles (source, url, title) VALUES ('s', 'wal', 't')")
        conn.commit()
        save(db, now=T2)
    other = tmp_path / "other.db"
    restore(other)
    assert inspect(other)["articles"] == 4


class TestRestoreStops:
    def test_empty_bucket(self, bucket, tmp_path) -> None:
        db = tmp_path / "market_obs.db"
        assert main(["restore", "--db", str(db)]) == 1
        assert not db.exists()

    def test_missing_or_malformed_key(self, seeded, tmp_path) -> None:
        db = tmp_path / "market_obs.db"
        assert main(["restore", "--db", str(db), "--key", "daily/1999-01-01T000000Z.db.gz"]) == 1
        assert main(["restore", "--db", str(db), "--key", "latest"]) == 1
        assert not db.exists()

    @pytest.mark.parametrize("damage", [
        lambda data: data[: len(data) // 2],
        lambda data: gzip.compress(b"not a database" * 100),
    ])
    def test_damaged_object(self, seeded, tmp_path, damage) -> None:
        data, metadata = seeded[KEY1]
        seeded[KEY1] = (damage(data), metadata)
        db = tmp_path / "market_obs.db"
        assert main(["restore", "--db", str(db)]) == 1
        assert not db.exists()

    def test_counts_differ_from_record(self, seeded, tmp_path) -> None:
        data, _ = seeded[KEY1]
        seeded[KEY1] = (data, {"counts": '{"articles": 99}'})
        with pytest.raises(SnapshotError, match="recorded"):
            restore(tmp_path / "market_obs.db")


class TestSaveStops:
    """Nothing is uploaded when the database looks wrong."""

    @pytest.fixture
    def db(self, seeded, tmp_path) -> Path:
        path = tmp_path / "market_obs.db"
        restore(path)
        return path

    def _assert_refused(self, db: Path, bucket: dict, reason: str) -> None:
        before = dict(bucket)
        with pytest.raises(SnapshotError, match=reason):
            save(db, now=T2)
        assert bucket == before

    def test_empty_database(self, db, seeded) -> None:
        db.unlink()
        Database(db)
        self._assert_refused(db, seeded, "empty tables")

    def test_lost_rows(self, db, seeded) -> None:
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM articles WHERE url = 'u0'")
        self._assert_refused(db, seeded, "articles 3 -> 2")

    def test_corrupt_file(self, db, seeded) -> None:
        db.write_bytes(b"garbage" * 1000)
        self._assert_refused(db, seeded, "not readable")

    def test_newer_generation_exists(self, db, seeded) -> None:
        seeded["daily/2027-01-02T120000Z.db.gz"] = seeded[KEY1]
        self._assert_refused(db, seeded, "another run")

    def test_not_restored_first(self, seeded, tmp_path) -> None:
        other = tmp_path / "other.db"
        _add(other, 5)
        self._assert_refused(other, seeded, "not restored")


def test_seed_refuses_when_not_empty(seeded, tmp_path) -> None:
    with pytest.raises(SnapshotError, match="already"):
        seed(tmp_path / "source.db", now=T2)


class TestCheck:
    def test_passes_and_keeps_snapshots(self, seeded, tmp_path) -> None:
        before = dict(seeded)
        for _ in range(2):  # the locked file from the first check must not break the next
            assert main(["check"]) == 0
        assert {k: v for k, v in seeded.items() if k != db_snapshot.LOCK_CHECK_KEY} == before
        assert restore(tmp_path / "market_obs.db") == KEY1

    def test_reports_missing_lock(self, bucket, capsys) -> None:
        bucket.locked = ()
        assert main(["check"]) == 1
        assert "no lock" in capsys.readouterr().err
        assert bucket == {}
