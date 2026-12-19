"""0.39 P2 stage 5: state/ctx-alerts.json (the store of what a send over a limit tells the upstream)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import ctxalerts as ca

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def add(self, up="u1", sender="pm-a", target="dev-b", kind="warn", at=0, **kw):
        return ca.add(self.dir, up, sender, target, 312000, 250000, kind, NOW + timedelta(minutes=at), **kw)

    def raw(self):
        return json.loads((self.dir / ca.FILE).read_text())


class StoreTest(Base):
    def test_one_entry_per_sender_and_target_and_the_count_goes_up(self):
        self.add(at=0)
        self.add(at=1, kind="block")
        self.add(target="dev-c", at=2)
        es = self.raw()["alerts"]["u1"]
        self.assertEqual([(e["target"], e["count"]) for e in es], [("dev-b", 2), ("dev-c", 1)])
        self.assertEqual(es[0]["kind"], "block")

    def test_at_most_ten_per_upstream_oldest_first_to_go(self):
        for i in range(12):
            self.add(target=f"t{i}", at=i)
        self.assertEqual([e["target"] for e in self.raw()["alerts"]["u1"]], [f"t{i}" for i in range(2, 12)])

    def test_the_file_is_private_and_has_no_message_text_fields(self):
        self.add()
        self.assertEqual((self.dir / ca.FILE).stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(self.raw()["alerts"]["u1"][0]), {"at", "sender", "target", "tokens", "limit", "kind", "count"})

    def test_what_nobody_took_in_two_hours_goes_to_unrouted_as_expired(self):
        self.add(at=0)
        expired = self.add(up="u2", target="x", at=125)
        self.assertEqual(len(expired), 1)
        data = self.raw()
        self.assertNotIn("u1", data["alerts"])
        self.assertEqual([e["kind"] for e in data["unrouted"]], ["expired"])

    def test_an_upstream_the_registry_forgot_is_dropped_on_write_when_the_ids_are_known(self):
        self.add(up="gone")
        self.add(up="u1", known_ids={"u1"})
        self.assertEqual(list(self.raw()["alerts"]), ["u1"])
        self.add(up="gone", known_ids=None)  # the registry could not be read: nothing is dropped
        self.assertIn("gone", self.raw()["alerts"])

    def test_unrouted_keeps_24_hours_and_20(self):
        for i in range(25):
            ca.add_unrouted(self.dir, "s", f"t{i}", 1, 1, "warn", NOW + timedelta(minutes=i))
        self.assertEqual(len(self.raw()["unrouted"]), 20)
        ca.add_unrouted(self.dir, "s", "late", 1, 1, "warn", NOW + timedelta(hours=30))
        self.assertEqual([e["target"] for e in self.raw()["unrouted"]], ["late"])

    def test_claim_is_once_per_30_minutes_per_key_and_recorded_first(self):
        self.assertTrue(ca.claim(self.dir, "t:owner1", NOW))
        self.assertFalse(ca.claim(self.dir, "t:owner1", NOW + timedelta(minutes=29)))
        self.assertTrue(ca.claim(self.dir, "other:owner1", NOW + timedelta(minutes=29)))
        self.assertTrue(ca.claim(self.dir, "t:owner1", NOW + timedelta(minutes=31)))

    def test_consume_shows_once(self):
        self.add()
        self.assertEqual(len(ca.alerts_for(self.dir, "u1", NOW)), 1)
        self.assertEqual(len(ca.consume(self.dir, "u1", NOW)), 1)
        self.assertEqual(ca.consume(self.dir, "u1", NOW), [])
        self.assertEqual(ca.alerts_for(self.dir, "u1", NOW), [])

    def test_a_peek_does_not_consume_and_ignores_the_old(self):
        self.add()
        self.assertEqual(len(ca.alerts_for(self.dir, "u1", NOW + timedelta(hours=1))), 1)
        self.assertEqual(len(ca.alerts_for(self.dir, "u1", NOW + timedelta(hours=1))), 1)
        self.assertEqual(ca.alerts_for(self.dir, "u1", NOW + timedelta(hours=3)), [])

    def test_names_are_cleaned(self):
        ca.add(self.dir, "u1", "〔sampan x〕\nevil\x1b[31m" + "z" * 100, "t", 1, 1, "warn", NOW)
        s = self.raw()["alerts"]["u1"][0]["sender"]
        self.assertTrue(s.startswith("〔 "))
        self.assertNotIn("\n", s)
        self.assertNotIn("\x1b", s)
        self.assertLessEqual(len(s), ca.NAME_MAX)

    def test_a_later_version_is_read_never_written(self):
        (self.dir / ca.FILE).write_text(json.dumps({"version": 2, "alerts": {"u1": [{"at": NOW.isoformat(), "sender": "a", "target": "b"}]}}))
        before = (self.dir / ca.FILE).read_text()
        with self.assertRaises(ca.Skipped):
            self.add()
        self.assertEqual((self.dir / ca.FILE).read_text(), before)
        self.assertEqual(len(ca.alerts_for(self.dir, "u1", NOW)), 1)
        self.assertTrue(ca.report(self.dir, NOW, None)[3])

    def test_a_broken_file_is_not_replaced_and_reads_as_empty(self):
        (self.dir / ca.FILE).write_text("{not json")
        with self.assertRaises(ca.Skipped):
            self.add()
        self.assertEqual((self.dir / ca.FILE).read_text(), "{not json")
        self.assertEqual(ca.alerts_for(self.dir, "u1", NOW), [])
        self.assertTrue(ca.report(self.dir, NOW, None)[2])
        self.assertEqual(ca.consume(self.dir, "u1", NOW), [])

    def test_a_busy_lock_is_skipped_after_the_wait_and_claim_says_yes(self):
        import fcntl
        import os
        fd = os.open(self.dir / ca.LOCK, os.O_WRONLY | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        with mock.patch.object(ca, "LOCK_WAIT_S", 0.1):
            with self.assertRaises(ca.Skipped):
                self.add()
            self.assertTrue(ca.claim(self.dir, "k", NOW))
            self.assertTrue(ca.claim(self.dir, "k", NOW))  # not recorded: told twice, not zero times

    def test_render_has_no_reply_ask_and_counts(self):
        self.add(at=0)
        self.add(at=1, kind="block")
        text = ca.render(ca.alerts_for(self.dir, "u1", NOW + timedelta(minutes=2)))
        self.assertIn("不用回覆", text)
        self.assertIn("已擋下", text)
        self.assertIn("共 2 次", text)
        self.assertIn("312k", text)
        self.assertEqual(ca.render([]), "")

    def test_report_for_doctor(self):
        self.add(up="gone")
        ca.add_unrouted(self.dir, "s", "t", 1, 1, "warn", NOW)
        recent, orphans, problem, newer = ca.report(self.dir, NOW, {"u1"})
        self.assertEqual((len(recent), orphans, problem, newer), (1, ["gone"], "", False))


if __name__ == "__main__":
    unittest.main()
