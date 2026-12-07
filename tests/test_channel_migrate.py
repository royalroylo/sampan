"""0.33: version 2 becomes version 3 under `hub serve`; until then only revoking may write to it."""
import contextlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from sampan.hub import schema
from sampan.hub.core import HubCore
from tests.hub_helpers import Clock
from tests.hub_person import Device, enroll, person_hub
from tests.test_hub032_migrate import v1_database

NEW_COLUMNS = ("channel", "sender_person", "sender_public", "to_person", "to_public", "sender_owner")


def to_v2(folder):
    """A version 2 database as 0.32 left it: version 1 taken up the one step."""
    path = v1_database(folder)
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("BEGIN")
        schema._to_v2(db)
        db.execute("COMMIT")
    return path


def columns(path, table):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)


class UpgradeTest(Case):
    def test_version_2_to_3_with_a_backup_that_restores(self):
        path = to_v2(self.dir)
        backup = schema.upgrade(path)
        self.assertIn("hub.db.bak-v2-", backup)
        self.assertEqual((schema.version(path), schema.version(backup)), (3, 2))
        for name in NEW_COLUMNS:
            self.assertIn(name, columns(path, "envelopes"))
        with contextlib.closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT owner, sender_owner, channel FROM envelopes").fetchall(), [("self", "self", None)])
        shutil.copy(backup, path)  # the way back: stop the hub, put the backup in place
        for extra in ("-wal", "-shm"):
            Path(f"{path}{extra}").unlink(missing_ok=True)
        self.assertEqual(schema.version(path), 2)
        self.assertNotIn("channel", columns(path, "envelopes"))

    def test_version_1_goes_straight_to_3_and_a_new_database_is_3(self):
        path = v1_database(self.dir)
        self.assertIn("hub.db.bak-v1-", schema.upgrade(path))
        self.assertEqual(schema.version(path), 3)
        fresh = HubCore(self.dir / "new.db", clock=Clock())
        self.addCleanup(fresh.close)
        self.assertEqual(schema.version(self.dir / "new.db"), 3)
        self.assertEqual(columns(self.dir / "new.db", "envelopes"), columns(path, "envelopes"))


class WindowTest(Case):
    def setUp(self):
        super().setUp()
        self.path = to_v2(self.dir)

    def test_opening_does_not_migrate(self):
        with self.assertRaises(schema.OldSchema):
            HubCore(self.path)
        reader = HubCore(self.path, readonly=True)
        self.addCleanup(reader.close)
        self.assertEqual((reader.version, len(reader.machines()), reader.people()), (2, 3, []))

    def test_revoking_a_machine_does_not_wait_for_the_restart(self):
        hub = HubCore(self.path, clock=Clock(), compat=True)
        self.addCleanup(hub.close)
        self.assertEqual(hub.revoke("laptop")["state"], "revoked")
        self.assertEqual(schema.version(self.path), 2)
        self.assertEqual([r["kind"] for r in hub.db.execute("SELECT kind FROM envelopes ORDER BY seq")], ["message", "receipt"])

    def test_revoking_a_person_does_not_wait_either(self):
        path = self.dir / "p.db"
        hub, clock, _ = person_hub(path=path)
        enroll(hub, Device("alice"), "alice")
        hub.close()
        with contextlib.closing(sqlite3.connect(path)) as db:  # back to what 0.32 had
            for table in ("channels", "channel_members", "channel_bindings"):
                db.execute(f"DROP TABLE {table}")
            db.execute("DROP INDEX envelopes_channel")
            for name in NEW_COLUMNS:
                db.execute(f"ALTER TABLE envelopes DROP COLUMN {name}")
            db.execute("PRAGMA user_version=2")
            db.commit()
        hub = HubCore(path, clock=clock, compat=True)
        self.addCleanup(hub.close)
        self.assertEqual(hub.revoke_person("alice")["state"], "revoked")


if __name__ == "__main__":
    unittest.main()
