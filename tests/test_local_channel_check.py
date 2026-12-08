"""Who may send to whom through a local channel, every time: membership, one kind of channel, consent, profile, pauses,
identity that carries on, ending a membership."""
import dataclasses
import io
import tempfile
import unittest
from pathlib import Path

from sampan import channel_local, dispatch, mcp_server
from sampan.send import Caller
from tests import test_send as ts
from tests.fakes import FakeRunner
from tests.helpers import make_env, status_row
from tests.test_doorbell import ID_B, SID_B, later, runner
from tests.test_local_channel_paths import ID_A, SID_A, LocalBase

PROC = (4242, "2026-10-26T08:00:00")


class CheckTest(LocalBase):
    def setUp(self):
        super().setUp()
        self.heartbeat()

    def verdict(self, did, *, delivering=True, at=1, rows=None, run=None):
        d = self.row(did)
        row = self.rows["b"]
        with dispatch.transaction(self.cfg.state_dir) as items:
            return channel_local.verdict(self.cfg, run or runner(), d, row, later(at), store=self.store, conn=items.conn,
                                         rows=rows or list(self.rows.values()), delivering=delivering)

    def codes(self, did, **kw):
        v = self.verdict(did, **kw)
        return None if v is None else (v.kind, v.code)

    def test_a_member_to_a_member_goes(self):
        self.assertIsNone(self.verdict(self.local()))

    def test_after_forty_eight_hours_it_expired_before_anything_else(self):
        did = self.local()
        self.store.local_del_member(ID_A)
        self.assertEqual(self.codes(did, at=49 * 3600), ("drop", "expired"))

    def test_not_a_member_is_not_joined_and_both_ends_count(self):
        did = self.local()
        self.store.local_del_member(ID_A)
        self.assertEqual(self.codes(did), ("drop", "not-joined"))
        self.join(ID_A, SID_A)
        self.store.local_del_member(ID_B)
        self.assertEqual(self.codes(self.local()), ("drop", "not-joined"))

    def test_another_channel_is_not_this_one(self):
        self.store.local_put_member(ID_A, channel="other")
        self.assertEqual(self.codes(self.local()), ("drop", "not-joined"))

    def test_a_message_from_an_earlier_membership_does_not_come_back_after_joining_again(self):
        did = self.local()
        self.store.local_del_member(ID_A)  # a removal that stopped after its first half
        self.join(ID_A, SID_A)  # joined again: a new membership
        self.assertEqual(self.codes(did), ("drop", "not-joined"))
        self.assertIsNone(self.verdict(self.local()))  # one sent now is fine
        mine = self.local()
        self.join(ID_B, SID_B)
        self.assertEqual(self.codes(mine), ("drop", "not-joined"))  # the receiver's side too

    def test_resuming_keeps_the_membership(self):
        did = self.local()
        self.store.local_put_member(ID_B, paused=0, consented_at="again")  # only a resume: same membership_id
        self.assertIsNone(self.verdict(did))

    def test_a_registry_that_cannot_be_read_is_not_a_missing_session(self):
        did = self.local()
        self.cfg.registry_path.write_text("{ not json")
        self.assertEqual(self.codes(did), ("wait", "other"))
        self.assertIsNotNone(self.store.local_member(ID_A))
        self.assertIsNotNone(self.store.local_member(ID_B))

    def test_a_retired_or_missing_session_is_no_member_and_its_record_goes(self):
        from sampan.registry import Row, write_rows
        did = self.local()
        write_rows(self.cfg.registry_path, [Row("a", "claude", "alice", SID_A, "/c", id=ID_A, state="retired"),
                                            Row("b", "claude", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        self.assertEqual(self.codes(did), ("drop", "not-joined"))
        self.assertIsNone(self.store.local_member(ID_A))

    def test_a_session_in_a_hub_channel_too_stops_both_sides(self):
        did = self.local()
        self.store.bind("hubteam", ID_B, "api", "alice")
        self.assertEqual(self.codes(did), ("drop", "other"))
        self.assertEqual(channel_local.local_conflict(self.store, ID_B).code, "other")
        self.store.unbind("hubteam", ID_B)
        self.store.bind("hubteam", ID_A, "web", "alice")  # the sender this time
        self.assertEqual(self.codes(did), ("drop", "other"))
        self.assertIsNone(channel_local.local_conflict(self.store, "nobody"))

    def test_with_confirm_off_it_waits_and_is_not_dropped(self):
        did = self.local()
        self.cfg = dataclasses.replace(self.cfg, mcp_confirm=False)
        self.assertEqual(self.codes(did), ("wait", "other"))

    def test_a_paused_member_or_channel_waits(self):
        did = self.local()
        channel_local.pause_member(self.store, ID_B, "manual")
        self.assertEqual(self.codes(did), ("wait", "other"))
        self.store.local_put_member(ID_B, paused=0)
        self.assertIsNone(self.verdict(did))
        self.store.local_put_channel("team", paused=1)
        self.assertEqual(self.codes(did), ("wait", "other"))

    def test_a_new_consent_screen_pauses_the_old_member(self):
        did = self.local()
        self.store.local_put_member(ID_A, screen_version=0)
        self.assertEqual(self.codes(did), ("wait", "other"))
        m = self.store.local_member(ID_A)
        self.assertEqual((m["paused"], m["paused_why"]), (1, channel_local.PAUSE_RECONSENT))

    def test_a_changed_profile_pauses_the_member(self):
        from sampan.registry import Row, write_rows
        did = self.local()
        write_rows(self.cfg.registry_path, [Row("a", "claude", "other-profile", SID_A, "/c", id=ID_A),
                                            Row("b", "claude", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        self.assertEqual(self.codes(did), ("wait", "other"))
        self.assertEqual(self.store.local_member(ID_A)["paused_why"], channel_local.PAUSE_PROFILE)

    def test_not_to_itself(self):
        did = self.local(sender=("b", ID_B), to=("b", ID_B))
        self.assertEqual(self.codes(did), ("drop", "other"))

    def test_a_codex_session_is_not_a_member(self):
        from sampan.registry import Row, write_rows
        did = self.local()
        write_rows(self.cfg.registry_path, [Row("a", "codex", "codex", "tid", "/c", id=ID_A),
                                            Row("b", "claude", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        self.assertEqual(self.codes(did), ("drop", "other"))

    def test_a_target_that_is_not_running_or_in_the_wrong_mode_waits(self):
        did = self.local()
        self.rows["b"] = dataclasses.replace(self.rows["b"], state=status_row("b", state="stopped").state)
        self.assertEqual(self.codes(did), ("wait", "not-running"))
        self.rows["b"] = status_row("b", sid=SID_B, pane="%2", id=ID_B)
        from unittest import mock
        with mock.patch("sampan.channel_local.permission_problem", return_value="bypass"):
            self.assertEqual(self.codes(did), ("wait", "permission-mode"))

    def test_once_queued_only_the_receivers_heartbeat_counts_but_sending_needs_both(self):
        did = self.local()  # a (the sender) has no heartbeat at all
        self.assertIsNone(self.verdict(did, delivering=True))
        self.assertEqual(self.codes(did, delivering=False), ("wait", "not-running"))
        self.heartbeat(ID_A, SID_A)
        self.assertIsNone(self.verdict(did, delivering=False))

    def test_a_receiver_whose_server_does_not_know_the_local_rules_waits(self):
        did = self.local()
        self.heartbeat(version="0.33.0;channel")
        self.assertEqual(self.codes(did), ("wait", "not-running"))


class AdvanceTest(LocalBase):
    def setUp(self):
        super().setUp()
        self.store.local_put_member(ID_B, hb_pid=PROC[0], hb_started=PROC[1], conversation=SID_B)

    def advance(self, pid=PROC[0], started=PROC[1], conversation=SID_B, live=True):
        return channel_local.advance(self.store, ID_B, pid=pid, started=started, conversation=conversation,
                                     conversation_live=live, now=ts.NOW)

    def member(self):
        return self.store.local_member(ID_B)

    def test_nothing_changed(self):
        self.assertEqual(self.advance(), "same")

    def test_a_clear_changes_the_conversation_only(self):
        self.assertEqual(self.advance(conversation="new-conv"), "moved")
        self.assertEqual((self.member()["conversation"], self.member()["paused"]), ("new-conv", 0))

    def test_a_restore_changes_the_process_only(self):
        self.assertEqual(self.advance(pid=9, started="later"), "moved")
        self.assertEqual((self.member()["hb_pid"], self.member()["paused"]), (9, 0))

    def test_restore_then_clear_with_nothing_between_is_not_a_new_session(self):
        self.assertEqual(self.advance(pid=9, started="later"), "moved")  # the member's own server, a beat later
        self.assertEqual(self.advance(pid=9, started="later", conversation="cleared"), "moved")
        self.assertEqual(self.member()["paused"], 0)

    def test_both_different_is_someone_else_and_pauses(self):
        self.assertEqual(self.advance(pid=9, started="later", conversation="other"), "paused")
        self.assertEqual((self.member()["paused"], self.member()["paused_why"]), (1, channel_local.PAUSE_IDENTITY))
        self.assertEqual(self.member()["conversation"], SID_B)  # not moved

    def test_a_conversation_that_is_only_the_registrys_older_one_proves_nothing(self):
        self.assertEqual(self.advance(pid=9, started="later", conversation="old-registry-id", live=False), "unknown")
        m = self.member()
        self.assertEqual((m["hb_pid"], m["conversation"], m["paused"]), (PROC[0], SID_B, 0))  # nothing written
        self.assertEqual(self.advance(live=False), "same")  # same process: fine, and nothing is taken from the fallback

    def test_not_a_member(self):
        self.assertIsNone(channel_local.advance(self.store, "nobody", pid=1, started="x", conversation="c",
                                                conversation_live=True))


class BeatAdvancesTest(unittest.TestCase):
    """The member's own server moves its record forward when its heartbeat is written, and only then."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_env(Path(tmp.name))
        from sampan.remote_store import RemoteStore
        self.store = RemoteStore.at(self.cfg.state_dir, clock=lambda: ts.NOW)
        self.addCleanup(self.store.close)
        self.store.local_put_channel("team")
        self.store.local_put_member("S1", channel="team", profile="alice", membership_id="m1", screen_version=1,
                                    hb_pid=1, hb_started="old", conversation="conv-1")

    def server(self, live):
        rows = [status_row("alpha-pm", sid="conv-1", pane="%1", id="S1", sid_live=live)]
        return mcp_server.Server(self.cfg, FakeRunner(strict=True), io.StringIO(), io.StringIO(),
                                 caller=Caller("alpha-pm", "alice", "claude", "%1", id="S1"),
                                 status_fn=lambda cfg, run, snapshot_fn=None: rows, now_fn=lambda: ts.NOW,
                                 start_of=lambda pid: "2026-11-12T08:00:00", clock=lambda: 0.0)

    def test_the_heartbeat_moves_the_record_on_the_live_conversation(self):
        self.server(live=True).beat()
        m = self.store.local_member("S1")
        self.assertEqual((m["conversation"], m["hb_started"], m["paused"]), ("conv-1", "2026-11-12T08:00:00", 0))

    def test_a_fallback_conversation_moves_nothing_and_pauses_nothing(self):
        self.store.local_put_member("S1", conversation="conv-0")  # both the process and this conversation differ from now
        self.server(live=False).beat()
        m = self.store.local_member("S1")
        self.assertEqual((m["conversation"], m["hb_pid"], m["paused"]), ("conv-0", 1, 0))

    def test_a_server_whose_heartbeat_was_not_written_does_not_advance(self):
        first = self.server(live=True)
        first.beat()
        self.store.local_put_member("S1", hb_pid=1, hb_started="old", conversation="conv-1", paused=0)
        second = self.server(live=True)  # started before the first, which is live: its heartbeat is not written
        second.started = "2026-11-12T07:00:00"
        second.beat()
        self.assertEqual(self.store.local_member("S1")["hb_started"], "old")  # not moved by the second


class EndingTest(LocalBase):
    def test_removing_drops_what_waits_both_ways_and_closes_what_was_taken(self):
        taken = self.local("taken")
        self.heartbeat()
        self.rung(self.row(taken))
        self.take(at=5)
        to_b = self.local("to b", at=6)
        from_b = self.local("from b", at=6, sender=("b", ID_B), to=("a", ID_A))
        had, n = channel_local.remove_member(self.cfg, ID_B, store=self.store, now=later(7))
        self.assertEqual((had, n), (True, 3))
        self.assertEqual([self.row(x).state for x in (to_b, from_b)], ["failed", "failed"])
        self.assertEqual(self.row(to_b).extra["local"]["code"], "not-joined")
        self.assertTrue(self.row(taken).extra["local"]["closed"])
        self.assertIsNone(self.store.local_member(ID_B))
        self.assertIsNotNone(self.store.local_member(ID_A))

    def rung(self, d):
        from tests.test_local_channel_paths import DeliveryPathsTest
        DeliveryPathsTest.rung(self, d)

    def test_removing_again_changes_nothing(self):
        did = self.local()
        channel_local.remove_member(self.cfg, ID_B, store=self.store, now=later(1))
        had, n = channel_local.remove_member(self.cfg, ID_B, store=self.store, now=later(2))
        self.assertEqual((had, n), (False, 0))
        self.assertEqual(self.row(did).state, "failed")

    def test_what_was_left_by_a_stopped_removal_does_not_come_back_by_joining_again(self):
        did = self.local()
        self.store.local_del_member(ID_B)  # the first half only
        self.join(ID_B, SID_B)
        self.heartbeat()
        self.assertEqual(self.advance(runner(), did, later(1)).state, "failed")


if __name__ == "__main__":
    unittest.main()
