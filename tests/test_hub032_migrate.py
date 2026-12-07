"""0.32: a version 1 database becomes version 2 only under `hub serve`; until then it is read as it is, and only
`revoke` may write to it."""
import contextlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from sampan import hubproto as hp
from sampan.hub import schema
from sampan.hub.core import HubCore
from tests.hub_helpers import Clock, principal

NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=timezone.utc)
V1 = """
CREATE TABLE machines (
    client_id TEXT PRIMARY KEY, machine_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL UNIQUE, owner TEXT NOT NULL DEFAULT 'self',
    sub TEXT, state TEXT NOT NULL, proto_min INT, proto_max INT, version TEXT, first_seen TEXT, last_seen TEXT,
    approved_at TEXT, approved_by TEXT, revoked_at TEXT, note TEXT
);
CREATE TABLE published (machine_id TEXT, session TEXT, alias TEXT, status TEXT, updated TEXT, PRIMARY KEY (machine_id, session));
CREATE TABLE envelopes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
    from_machine TEXT, from_name TEXT, from_sub TEXT, from_session TEXT, owner TEXT,
    to_machine TEXT NOT NULL, to_session TEXT, thread_id TEXT, in_reply_to TEXT, created TEXT NOT NULL, expires TEXT NOT NULL,
    state TEXT NOT NULL, reason TEXT, attempts INT DEFAULT 0, last_attempt TEXT, taken_at TEXT,
    body TEXT, body_len INT, size INT DEFAULT 0, body_purge_at TEXT, status TEXT, phase TEXT, ref TEXT, sig TEXT, digest TEXT, stamped_at TEXT, hub INT DEFAULT 0
);
CREATE INDEX envelopes_to ON envelopes(to_machine, state, seq);
CREATE INDEX envelopes_from ON envelopes(from_machine, created);
CREATE TABLE quota (client_id TEXT, day TEXT, count INT, bytes INT, PRIMARY KEY (client_id, day));
CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, action TEXT, subject TEXT, detail TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
OLD_INSERT = ("INSERT INTO machines(client_id,machine_id,name,sub,state,proto_min,proto_max,version,first_seen,last_seen)"
              " VALUES(?,?,?,?,?,?,?,?,?,?)")


def v1_database(folder):
    path = Path(folder) / "hub.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(V1)
    at = hp.iso(NOW)
    for i, (name, state) in enumerate((("laptop", "active"), ("desktop", "pending"), ("old", "active"))):
        db.execute(OLD_INSERT, (f"client-{name}", f"id-{name}", name, f"sub-{name}", state, 1, 1, "0.31.0", hp.iso(NOW.replace(hour=i)), at))
    db.execute("UPDATE machines SET state='revoked', revoked_at=?, name='old~revoked~aa', machine_id='id-old~revoked~aa', note=?"
               " WHERE client_id='client-old'", (at, json.dumps({"was": {"name": "old", "machine_id": "id-old"}, "reason": ""})))
    db.execute("INSERT INTO published VALUES('id-laptop','proj-a','','idle',?)", (at,))
    db.execute("INSERT INTO envelopes(id,kind,from_machine,from_session,owner,to_machine,to_session,created,expires,state,body,body_len,size)"
               " VALUES('e1','message','id-desktop','proj-b','self','id-laptop','proj-a',?,?,'queued','hi',2,2)", (at, at))
    db.execute("INSERT INTO quota VALUES('client-laptop','2026-11-21',3,30)")
    db.execute("INSERT INTO audit(at,actor,action,subject,detail) VALUES(?,?,?,?,?)", (at, "admin", "machine-approved", "laptop", ""))
    db.execute("INSERT INTO meta VALUES('min_client_proto','1')")
    db.execute("PRAGMA user_version=1")
    db.commit()
    db.close()
    os.chmod(path, 0o600)
    return path


def dump(path, tables=("machines", "published", "envelopes", "quota", "audit", "meta")):
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return {t: sorted((dict(r) for r in db.execute(f"SELECT * FROM {t}")), key=str) for t in tables}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = v1_database(self.dir)

    def backups(self):
        return sorted(self.dir.glob("hub.db.bak-v1-*"))


class UpgradeTest(Case):
    def test_every_row_survives_and_the_backup_is_the_old_database(self):
        before = dump(self.path)
        backup = schema.upgrade(self.path)
        after = dump(self.path)
        for table in ("published", "quota", "audit"):
            self.assertEqual(after[table], before[table], table)
        self.assertEqual([{k: e[k] for k in before["envelopes"][0]} for e in after["envelopes"]], before["envelopes"])
        old = {m["client_id"]: m for m in before["machines"]}
        for m in after["machines"]:
            self.assertEqual({k: m[k] for k in old[m["client_id"]]}, old[m["client_id"]])
            self.assertEqual((m["kind"], m["commit_hash"], m["person_sub_key"]), ("client", None, None))
        self.assertEqual([m["client_id"] for m in sorted(after["machines"], key=lambda m: m["ref"])],
                         ["client-laptop", "client-desktop", "client-old"])
        self.assertEqual([str(b) for b in self.backups()], [backup])
        self.assertEqual(os.stat(backup).st_mode & 0o777, 0o600)
        self.assertEqual(dump(backup), before)
        self.assertIsNone(schema.upgrade(self.path))
        hub = HubCore(self.path, clock=Clock())
        self.addCleanup(hub.close)
        self.assertEqual(hub.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(hub.peers(principal("laptop")), [])

    def test_the_old_insert_still_works_and_gets_a_ref_that_is_never_reused(self):
        schema.upgrade(self.path)
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute(OLD_INSERT, ("client-new", "id-new", "new", "s", "pending", 1, 1, "", "", ""))
            self.assertEqual(db.execute("SELECT ref, owner FROM machines WHERE client_id='client-new'").fetchone(), (4, "self"))
            db.execute("DELETE FROM machines WHERE client_id='client-new'")
            db.commit()
            db.execute("VACUUM")
            db.execute(OLD_INSERT, ("client-new2", "id-new2", "new2", "s", "pending", 1, 1, "", "", ""))
            self.assertEqual(db.execute("SELECT ref FROM machines ORDER BY ref").fetchall(), [(1,), (2,), (3,), (5,)])

    def test_an_older_hub_that_holds_the_database_stops_the_upgrade(self):
        before = dump(self.path)
        other = sqlite3.connect(self.path)
        other.execute("SELECT * FROM machines").fetchall()
        try:
            with self.assertRaises(schema.UpgradeError):
                schema.upgrade(self.path, retries=2, pause=0)
        finally:
            other.close()
        self.assertEqual(dump(self.path), before)
        self.assertEqual((schema.version(self.path), self.backups()), (1, []))

    def test_a_failed_backup_changes_nothing(self):
        before = dump(self.path)
        with mock.patch.object(schema, "_backup", side_effect=OSError("full")), self.assertRaises(schema.UpgradeError):
            schema.upgrade(self.path)
        self.assertEqual((dump(self.path), schema.version(self.path)), (before, 1))

    def test_a_failure_halfway_rolls_back(self):
        before = dump(self.path)
        with mock.patch.object(schema, "_new_parts", side_effect=sqlite3.OperationalError("boom")), self.assertRaises(schema.UpgradeError):
            schema.upgrade(self.path)
        self.assertEqual((dump(self.path), schema.version(self.path)), (before, 1))

    def test_two_at_once_migrate_once(self):
        errors = []

        def go():
            try:
                schema.upgrade(self.path, retries=20, pause=0.05)
            except schema.UpgradeError as e:
                errors.append(e)
        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual((schema.version(self.path), len(self.backups())), (3, 1))

    def test_a_newer_database_is_refused(self):
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=4")
        for fn in (schema.upgrade, HubCore):
            with self.assertRaises(schema.UpgradeError):
                fn(self.path)


class WindowTest(Case):
    """The package is upgraded, the hub not yet restarted."""

    def test_opening_does_not_migrate(self):
        before = dump(self.path)
        with self.assertRaises(schema.OldSchema):
            HubCore(self.path)
        reader = HubCore(self.path, readonly=True)
        self.addCleanup(reader.close)
        self.assertEqual(reader.version, 1)
        self.assertEqual([(m["name"], m["kind"]) for m in reader.machines()],
                         [("laptop", "client"), ("desktop", "client"), ("old", "client")])
        self.assertEqual(reader.skews(), {})
        self.assertEqual(len(reader.audit_log()), 1)
        reader.status(), reader.stuck(hp.iso(NOW)), reader.event_counts("2000")
        self.assertEqual((dump(self.path), schema.version(self.path)), (before, 1))

    def test_revoke_writes_what_the_old_hub_wrote(self):
        result = schema.revoke_v1(self.path, "laptop", reason="lost", now=NOW)
        self.assertEqual(result, {"name": "laptop", "state": "revoked"})
        after = dump(self.path)
        row = next(m for m in after["machines"] if m["client_id"] == "client-laptop")
        self.assertEqual((row["state"], row["revoked_at"]), ("revoked", hp.iso(NOW)))
        self.assertRegex(row["name"], r"^laptop~revoked~[0-9a-f]{10}$")
        self.assertEqual(after["published"], [])
        self.assertEqual([(e["kind"], e["state"], e["reason"]) for e in sorted(after["envelopes"], key=lambda e: e["seq"])],
                         [("message", "rejected", "machine-revoked"), ("receipt", "queued", "machine-revoked")])
        self.assertIn("machine-revoked", [a["action"] for a in after["audit"]])
        self.assertEqual(schema.version(self.path), 1)
        self.assertTrue(schema.revoke_v1(self.path, "laptop", now=NOW)["already"])
        with self.assertRaises(hp.ProtoError):
            schema.revoke_v1(self.path, "ghost")

    def test_revoke_looks_at_the_version_inside_its_transaction(self):
        schema.upgrade(self.path)
        before = dump(self.path)
        self.assertIsNone(schema.revoke_v1(self.path, "laptop"))
        self.assertEqual(dump(self.path), before)


if __name__ == "__main__":
    unittest.main()
