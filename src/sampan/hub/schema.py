"""The hub database's layout (version 3) and how a version 1 or 2 database gets there.

Only `hub serve` migrates (`upgrade`), after it holds its listen address. Administration commands that meet an older
database read it as it is, and revoking is the one write they may still do (an emergency must not wait for a restart):
`revoke_v1` for version 1, `HubCore(compat=True)` for version 2.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import quote

from .. import hubproto as hp
from .auditlog import AuditFile, clean

SCHEMA_VERSION = 3

MACHINES = """
CREATE TABLE {name} (
    client_id TEXT PRIMARY KEY, machine_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, owner TEXT NOT NULL DEFAULT 'self',
    sub TEXT, state TEXT NOT NULL, proto_min INT, proto_max INT, version TEXT, first_seen TEXT, last_seen TEXT,
    approved_at TEXT, approved_by TEXT, revoked_at TEXT, note TEXT,
    ref INTEGER UNIQUE, kind TEXT NOT NULL DEFAULT 'client', person_sub_key TEXT, commit_hash TEXT, notice_id TEXT,
    UNIQUE (owner, name), CHECK (kind <> 'person' OR commit_hash IS NOT NULL)
)"""
PEOPLE = """
CREATE TABLE people (
    ref INTEGER UNIQUE, sub_key TEXT PRIMARY KEY, sub TEXT NOT NULL UNIQUE, handle TEXT UNIQUE, owner TEXT, state TEXT NOT NULL,
    label TEXT, first_seen TEXT, last_seen TEXT, approved_at TEXT, approved_by TEXT, revoked_at TEXT, note TEXT,
    notice_id TEXT, notice_label TEXT, notice_at TEXT
)"""
NOTICES = "CREATE TABLE notices (notice_id TEXT PRIMARY KEY, label TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)"
# `ref` stays nullable and is filled by a trigger, so an insert that does not know the column (an older hub) still works
REF_TRIGGER = """
CREATE TRIGGER {table}_ref AFTER INSERT ON {table} WHEN NEW.ref IS NULL BEGIN
    UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'next_ref';
    UPDATE {table} SET ref = (SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'next_ref') WHERE rowid = NEW.rowid;
END"""
OTHERS = (
    "CREATE TABLE published (machine_id TEXT, session TEXT, alias TEXT, status TEXT, updated TEXT, PRIMARY KEY (machine_id, session))",
    """CREATE TABLE envelopes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
    from_machine TEXT, from_name TEXT, from_sub TEXT, from_session TEXT, owner TEXT,
    to_machine TEXT NOT NULL, to_session TEXT, thread_id TEXT, in_reply_to TEXT, created TEXT NOT NULL, expires TEXT NOT NULL,
    state TEXT NOT NULL, reason TEXT, attempts INT DEFAULT 0, last_attempt TEXT, taken_at TEXT,
    body TEXT, body_len INT, size INT DEFAULT 0, body_purge_at TEXT, status TEXT, phase TEXT, ref TEXT, sig TEXT, digest TEXT, stamped_at TEXT, hub INT DEFAULT 0
)""",
    "CREATE INDEX envelopes_to ON envelopes(to_machine, state, seq)",
    "CREATE INDEX envelopes_from ON envelopes(from_machine, created)",
    "CREATE TABLE quota (client_id TEXT, day TEXT, count INT, bytes INT, PRIMARY KEY (client_id, day))",
    "CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, action TEXT, subject TEXT, detail TEXT)",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)",
)


# version 3: channels (messages between people). Added the same way to a new database and an old one.
CHANNELS = (
    "CREATE TABLE channels (name TEXT PRIMARY KEY, charter TEXT NOT NULL, paused INT NOT NULL DEFAULT 0, created_at TEXT NOT NULL)",
    # seat: new at every `channel add`, so a join made before a removal never counts for the membership after it
    "CREATE TABLE channel_members (channel TEXT NOT NULL, sub_key TEXT NOT NULL, added_at TEXT NOT NULL, seat TEXT NOT NULL,"
    " PRIMARY KEY (channel, sub_key))",
    """CREATE TABLE channel_bindings (
    channel TEXT NOT NULL, sub_key TEXT NOT NULL, machine_id TEXT NOT NULL, session_id TEXT NOT NULL, public TEXT NOT NULL,
    primary_at TEXT NOT NULL DEFAULT '', first_seen TEXT NOT NULL, status TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL,
    PRIMARY KEY (channel, machine_id, session_id), UNIQUE (channel, sub_key, public)
)""",
    # `owner` of an envelope is the receiving side's; `sender_owner` the sending side's (the same without a channel)
    "ALTER TABLE envelopes ADD COLUMN channel TEXT",
    "ALTER TABLE envelopes ADD COLUMN sender_person TEXT",
    "ALTER TABLE envelopes ADD COLUMN sender_public TEXT",
    "ALTER TABLE envelopes ADD COLUMN to_person TEXT",
    "ALTER TABLE envelopes ADD COLUMN to_public TEXT",
    "ALTER TABLE envelopes ADD COLUMN sender_owner TEXT",
    "CREATE INDEX envelopes_channel ON envelopes(channel, sender_person, stamped_at)",
)


class OldSchema(RuntimeError):
    """An older database where version 3 is needed: restart `hub serve` to migrate it."""


class UpgradeError(RuntimeError):
    """The migration was refused or failed; the database is as it was."""


def _new_parts(db):
    db.execute(PEOPLE)
    db.execute(NOTICES)
    for table in ("machines", "people"):
        db.execute(REF_TRIGGER.format(table=table))


def _to_v3(db):
    for sql in CHANNELS:
        db.execute(sql)
    db.execute("UPDATE envelopes SET sender_owner=owner")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _to_v2(db):
    columns = [r[1] for r in db.execute("PRAGMA table_info(machines)")]
    db.execute(MACHINES.format(name="machines_new"))
    names = ",".join(columns)
    order = "ORDER BY first_seen, client_id"
    db.execute(f"INSERT INTO machines_new({names},ref) SELECT {names}, ROW_NUMBER() OVER ({order}) FROM machines")
    count = db.execute("SELECT COUNT(*) FROM machines_new").fetchone()[0]
    db.execute("DROP TABLE machines")
    db.execute("ALTER TABLE machines_new RENAME TO machines")
    db.execute("INSERT OR REPLACE INTO meta VALUES('next_ref',?)", (str(count),))
    db.execute("INSERT OR REPLACE INTO meta VALUES('hub_secret',?)", (secrets.token_hex(32),))
    _new_parts(db)
    db.execute("PRAGMA user_version=2")


def create(db):
    """A fresh database."""
    for sql in OTHERS:
        db.execute(sql)
    db.execute(MACHINES.format(name="machines"))
    db.execute("INSERT INTO meta VALUES('next_ref','0')")
    db.execute("INSERT INTO meta VALUES('hub_secret',?)", (secrets.token_hex(32),))
    _new_parts(db)
    _to_v3(db)
    db.commit()


def version(path):
    """The database's layout version, looked at without writing (read-write only if read-only cannot open it)."""
    for target in (f"file:{quote(str(path))}?mode=ro", f"file:{quote(str(path))}"):
        db = sqlite3.connect(target, uri=True, timeout=5.0)
        try:
            return db.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.OperationalError:
            if "mode=ro" not in target:
                raise
        finally:
            db.close()


def _nobody_else_has_it_open(path, retries, pause):
    """An older hub keeps its connection for as long as it runs, and the listen address alone does not show it (another
    spelling of the address binds fine). Leaving WAL needs the database to itself, so it answers `locked` while one does."""
    for attempt in range(retries):
        db = sqlite3.connect(path, timeout=0.2, isolation_level=None)
        try:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() == "delete":
                db.execute("PRAGMA journal_mode=WAL")
                return
        except sqlite3.OperationalError:
            pass
        finally:
            db.close()
        if attempt + 1 < retries:
            time.sleep(pause)
    raise UpgradeError("資料庫被別的連線開著，可能是舊 hub 還在跑；請先停掉它再啟動")


def _backup(path, found):
    target = f"{path}.bak-v{found}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    source, copy = sqlite3.connect(path, timeout=5.0), sqlite3.connect(target)
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    return target


def upgrade(path, *, retries=3, pause=1.0):
    """Take a version 1 or 2 database to version 3, after a backup next to it. The backup's path, or None when there was
    nothing to do. UpgradeError leaves the database as it was."""
    path = str(path)
    if not os.path.exists(path):
        return None
    found = version(path)
    if found > SCHEMA_VERSION:
        raise UpgradeError(f"資料庫是版本 {found}，比這個 sampan 新；請升級 sampan")
    if found not in (1, 2):
        return None
    _nobody_else_has_it_open(path, retries, pause)
    db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")  # from here no one else writes: the backup is the state the migration starts from
        try:
            found = db.execute("PRAGMA user_version").fetchone()[0]
            if found not in (1, 2):
                db.execute("COMMIT")
                return None
            backup = _backup(path, found)
            if found == 1:
                _to_v2(db)
            _to_v3(db)
            db.execute("COMMIT")
            return backup
        except BaseException as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            if isinstance(e, (OSError, sqlite3.Error)):
                raise UpgradeError(f"遷移失敗（{type(e).__name__}: {e}），資料庫沒有改動") from e
            raise
    except sqlite3.Error as e:
        raise UpgradeError(f"遷移不了（{type(e).__name__}: {e}），資料庫沒有改動") from e
    finally:
        db.close()


def _tombstone_v1(db, row, reason):
    note = json.dumps({"was": {"name": row["name"], "machine_id": row["machine_id"]}, "reason": clean(reason)}, ensure_ascii=False)
    tag = f"~revoked~{hashlib.sha256(row['client_id'].encode('utf-8')).hexdigest()[:10]}"
    for _ in range(5):
        try:
            db.execute("UPDATE machines SET name=?, machine_id=?, note=? WHERE client_id=?",
                       (row["name"] + tag, row["machine_id"] + tag, note, row["client_id"]))
            return
        except sqlite3.IntegrityError:
            tag = f"~revoked~{os.urandom(5).hex()}"
    raise hp.ProtoError("bad-request", "墓碑名稱一直撞名")


def revoke_v1(path, name, *, actor="admin", reason="", now=None):
    """`hub revoke` while the database is still version 1 (the package is upgraded, the hub not yet restarted): writes
    exactly what the 0.31 hub writes. None when the database turns out not to be version 1 any more (the caller takes the new way)."""
    path = str(path)
    now = now or datetime.now(timezone.utc)
    at = hp.iso(now)
    db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    db.row_factory = sqlite3.Row
    lines = []

    def audit(action, subject, detail=""):
        row = tuple(clean(x) for x in (actor, action, subject, detail))
        db.execute("INSERT INTO audit(at,actor,action,subject,detail) VALUES(?,?,?,?,?)", (at, *row))
        lines.append((at, *row))

    def receipt(orig):
        if orig["from_machine"]:
            db.execute(
                "INSERT INTO envelopes(id,kind,from_machine,from_name,from_sub,from_session,owner,to_machine,to_session,created,expires,"
                "state,body,body_len,phase,ref,reason,stamped_at,hub) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                (hp.new_id(), "receipt", None, "hub", None, "", orig["owner"], orig["from_machine"], orig["from_session"], at,
                 hp.iso(now + hp.EXPIRY_SELF), "queued", "", 0, "rejected", orig["id"], "machine-revoked", at))
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:  # looked at inside the transaction
                db.execute("ROLLBACK")
                return None
            owner, slash, bare = name.rpartition("/")
            wanted, owner = bare, owner if slash else None
            r = db.execute("SELECT * FROM machines WHERE name=? AND (? IS NULL OR owner=?)", (wanted, owner, owner)).fetchone()
            if r is None:
                old = []
                for row in db.execute("SELECT * FROM machines WHERE state='revoked' ORDER BY first_seen").fetchall():
                    try:
                        was = json.loads(row["note"] or "").get("was") or {}
                    except (ValueError, AttributeError):
                        was = {}
                    if was.get("name") == wanted and owner in (None, row["owner"]):
                        old.append(row)
                if not old:
                    raise hp.ProtoError("not-found", f"沒有機器 {name}")
                if len(old) > 1:  # never guessed between; version 1 has no #ref to name one by
                    which = "、".join(f"{row['name']}（撤銷於 {row['revoked_at']}）" for row in old)
                    raise hp.ProtoError("bad-request", f"{name} 有不只一台撤銷過的：{which}。升級資料庫後用 #ref 指定")
                r = old[0]
            if r["state"] == "revoked":
                if not (r["note"] or "").startswith('{"was"'):
                    _tombstone_v1(db, r, reason)
                    audit("machine-tombstoned", name, f"client {hashlib.sha256(r['client_id'].encode('utf-8')).hexdigest()[:10]}")
                result = {"name": name, "state": "revoked", "already": True}
            else:
                db.execute("UPDATE machines SET state='revoked', revoked_at=? WHERE client_id=?", (at, r["client_id"]))
                db.execute("DELETE FROM published WHERE machine_id=?", (r["machine_id"],))
                for e in db.execute("SELECT * FROM envelopes WHERE to_machine=? AND state IN ('queued','delivered')",
                                    (r["machine_id"],)).fetchall():
                    db.execute("UPDATE envelopes SET state='rejected', reason='machine-revoked', body=NULL WHERE id=?", (e["id"],))
                    if e["kind"] == "message":
                        receipt(e)
                db.execute("UPDATE envelopes SET state='rejected', reason='sender-revoked', body=NULL WHERE from_machine=? AND state IN ('queued','delivered')",
                           (r["machine_id"],))
                _tombstone_v1(db, r, reason)
                audit("machine-revoked", name, reason)
                result = {"name": name, "state": "revoked"}
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    trail = AuditFile(os.path.join(os.path.dirname(os.path.abspath(path)), "audit.log"))
    for line in lines:
        trail.append(*line)
    return result
