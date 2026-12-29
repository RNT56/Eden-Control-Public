"""Transactional local state storage. Preserve the v1 JSON view and exact event hashes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable

Record = dict[str, Any]

SECTIONS = ("lessons", "missions")


def encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _header(state: Record) -> Record:
    return {key: value for key, value in state.items() if key not in SECTIONS}


def _version(db: sqlite3.Connection) -> int:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 2):
        raise ValueError("unsupported local mission storage")
    return int(version)


def _header_record(raw: str) -> Record:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid local mission state")
    return value


def _body(db: sqlite3.Connection) -> Record:
    return _header_record(db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])


def read(db: sqlite3.Connection) -> Record:
    state = _body(db)
    if _version(db) == 2:
        for section in SECTIONS:
            state[section] = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT body FROM records WHERE section=? ORDER BY ordinal", (section,)
                )
            ]
    return state


def summary(db: sqlite3.Connection) -> tuple[Record, int]:
    if _version(db) == 2:
        body, count = db.execute(
            """SELECT body, (SELECT count(*) FROM records WHERE section='missions')
               FROM state WHERE id=1"""
        ).fetchone()
        return _header_record(body)["controls"], count
    state = _body(db)
    return state["controls"], len(state["missions"])


def _save_header(db: sqlite3.Connection, state: Record) -> None:
    db.execute("UPDATE state SET body=? WHERE id=1", (encode(_header(state)),))


def save(db: sqlite3.Connection, state: Record) -> None:
    _save_header(db, state)
    for section in SECTIONS:
        values = state[section]
        db.execute("DELETE FROM records WHERE section=? AND ordinal>=?", (section, len(values)))
        db.executemany(
            """INSERT INTO records(section,ordinal,item_id,repository,body) VALUES(?,?,?,?,?)
            ON CONFLICT(section,ordinal) DO UPDATE SET body=excluded.body,
              item_id=excluded.item_id,repository=excluded.repository
            WHERE records.body!=excluded.body""",
            ((section, i, item["id"], item["repository"], encode(item)) for i, item in enumerate(values)),
        )


def migrate(db: sqlite3.Connection, *, legacy: bool = False) -> None:
    """Caller owns BEGIN IMMEDIATE. No decision or event may change during conversion."""
    if not db.in_transaction:
        raise ValueError("migration needs an exclusive writer")
    if _version(db) == (0 if legacy else 2):
        return
    state = read(db)
    original = encode(state)
    if legacy:
        db.execute("UPDATE state SET body=? WHERE id=1", (original,))
        db.execute("DROP TABLE records")
        db.execute("DROP TABLE IF EXISTS history_token")
        db.execute("PRAGMA user_version=0")
    else:
        db.execute("""CREATE TABLE records(section TEXT NOT NULL,ordinal INTEGER NOT NULL,
                   item_id TEXT NOT NULL,repository TEXT NOT NULL,body TEXT NOT NULL,
                   PRIMARY KEY(section,ordinal), UNIQUE(section,item_id)) WITHOUT ROWID""")
        db.execute("CREATE INDEX record_repository ON records(section,repository,ordinal)")
        save(db, state)
        db.execute("PRAGMA user_version=2")
    if encode(read(db)) != original:
        raise ValueError("migration changed local mission records")


@dataclass(frozen=True)
class _History:
    token: bytes
    arrays: tuple[bytes, ...]
    header: str = ""
    digest: str = ""


# One immutable snapshot, bounded across all projects. Never hold the lock over SQL or hashing.
_cache: _History | None = None
_cache_lock = Lock()
_CACHE_BYTES = 8 * 1024 * 1024


def _history_token(db: sqlite3.Connection) -> bytes:
    """A fresh identity after any record edit, including another process or a rolled-back edit."""
    if not db.in_transaction:
        raise ValueError("control change needs a writer transaction")
    # Install lazily on existing v2 databases. Older binaries may drop and rebuild records
    # during a downgrade, which also drops its triggers. Discard any orphaned token.
    installed = db.execute(
        """SELECT count(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='records'
           AND name IN ('history_insert','history_update','history_delete')"""
    ).fetchone()[0]
    if installed != 3:
        db.execute(
            "CREATE TABLE IF NOT EXISTS history_token(id INTEGER PRIMARY KEY CHECK(id=1), token BLOB NOT NULL)"
        )
        db.execute("DELETE FROM history_token")
        for op in ("insert", "update", "delete"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS history_{op} AFTER {op} ON records
                           BEGIN DELETE FROM history_token; END""")
    row = db.execute("SELECT token FROM history_token WHERE id=1").fetchone()
    if row is None:
        db.execute("INSERT INTO history_token VALUES(1, randomblob(16))")
        row = db.execute("SELECT token FROM history_token WHERE id=1").fetchone()
    return bytes(row[0])


def _history(db: sqlite3.Connection) -> _History:
    token = _history_token(db)
    with _cache_lock:
        if _cache is not None and _cache.token == token:
            return _cache
    arrays = tuple(
        db.execute(
            """SELECT CAST(group_concat(body,',') AS BLOB) FROM
               (SELECT body FROM records WHERE section=? ORDER BY ordinal)""",
            (section,),
        ).fetchone()[0]
        or b""
        for section in SECTIONS
    )
    return _History(token, arrays)


def control_change(db: sqlite3.Connection, mutate: Callable[[Record], Record]) -> tuple[Record, str, str]:
    """Reuse only unchanged canonical bytes. The event still covers the entire logical state."""
    global _cache
    state = _body(db)
    history = _history(db)
    arrays = dict(zip(SECTIONS, history.arrays))

    def fingerprint() -> str:
        value = hashlib.sha256(b"{")
        for i, k in enumerate(sorted(set(state) | set(SECTIONS))):
            value.update((("," if i else "") + encode(k) + ":").encode())
            if k in arrays:
                value.update(b"[")
                value.update(arrays[k])
                value.update(b"]")
            else:
                value.update(encode(state[k]).encode())
        value.update(b"}")
        return value.hexdigest()

    before = history.digest if history.header == encode(state) else fingerprint()
    result = mutate(state)
    state["version"] += 1
    after = fingerprint()
    header = encode(state)
    db.execute("UPDATE state SET body=? WHERE id=1", (header,))
    if len(header) + sum(map(len, history.arrays)) <= _CACHE_BYTES:
        with _cache_lock:
            _cache = _History(history.token, history.arrays, header, after)
    return result, before, after
