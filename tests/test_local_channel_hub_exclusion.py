"""A session is in one kind of channel only: the hub side of that rule (channel join, the checks on receiving, sending and
replying), and what ends a local membership (retire, forget; activate does not bring it back)."""
import unittest
from unittest import mock

from sampan import channel_local, channel_remote, channelcmd, dispatch, inbox, session_run
from sampan.registry import Row, load_rows, write_rows
from tests.fakes import FakeRunner, cp
from tests.test_channel_cmd import Case
from tests.test_doorbell import ID_B, SID_B, later, runner
from tests.test_local_channel_paths import ID_A, SID_A, LocalBase


def in_local_channel(store, session_id, name="lteam"):
    store.local_put_channel(name)
    store.local_put_member(session_id, channel=name, profile="alice", membership_id="m1", screen_version=1)


class HubSideTest(Case):
    """bob's session b is bound in the hub channel team; the local records are written by hand."""

    def setUp(self):
        super().setUp()
        self.said = []

    def join_again(self, answer="yes", during=None, **kw):
        def ask(question):
            if during is not None:
                during()
            return answer
        return channelcmd.cmd_join(self.b.cfg, self.b.run, self.said.append, ask, "team", "api", stdin_tty=True,
                                   status_fn=self.b.status_fn, now_fn=self.p.clock, sleep=lambda s: self.p.clock.advance(seconds=s) or self.b.tick(), **kw)

    def test_a_hub_join_is_refused_for_a_session_in_a_local_channel(self):
        self.b.store.unbind("team", self.b.id)
        self.b.refresh()
        in_local_channel(self.b.store, self.b.id)
        self.assertEqual(self.join_again(), 2, self.said)
        self.assertIn("本機頻道", "\n".join(self.said))
        self.assertEqual(self.b.store.bindings(), [])

    def test_a_local_join_that_lands_during_the_answer_is_found_when_the_binding_is_written(self):
        self.b.store.unbind("team", self.b.id)
        self.b.refresh()
        rc = self.join_again(during=lambda: in_local_channel(self.b.store, self.b.id))
        self.assertEqual(rc, 2, self.said)
        self.assertEqual(self.b.store.bindings(), [])
        self.assertIn("剛接上了本機頻道", "\n".join(self.said))

    def test_a_hub_join_that_the_hub_has_not_confirmed_yet_still_blocks_a_local_join(self):
        self.b.store.unbind("team", self.b.id)
        self.b.store.bind("team", self.b.id, "api", "bob")  # written before the hub answers
        self.b.store.local_put_channel("lteam")
        self.assertEqual(self.b.store.local_join_exclusive(self.b.id, channel="lteam", profile="alice", membership_id="m",
                                                           screen_version=1), "hub")

    def test_with_both_records_what_the_hub_sends_to_the_session_is_not_taken(self):
        d = self.p.message()
        in_local_channel(self.b.store, self.b.id)
        (got,) = self.b.inbound()
        text = self.b.take()
        self.assertNotIn("please check the build", text)
        after = self.b.get(got.id)
        self.assertEqual((after.state, after.reason), ("failed", "other"))
        self.assertEqual(d.from_kind, "session")

    def test_with_both_records_the_session_cannot_send_into_the_hub_channel(self):
        in_local_channel(self.b.store, self.b.id)
        got = channel_remote.submit(self.b.cfg, self.b.run, self.b.caller, "team", "@alice/web", "hi", now=self.p.clock(),
                                    status_fn=self.b.status_fn)
        self.assertEqual(got, channel_local.REASON_BOTH)
        self.assertEqual(self.b.store.outbox_pending(), [])

    def test_with_both_records_a_reply_to_the_hub_is_refused_at_inbox_reply(self):
        """Only as far as inbox.reply: channel_remote.pump_one, which carries a reply to the hub, asks binding_of alone and is
        not stopped here (known gap; it takes both records written by hand to get there)."""
        self.p.message()
        (got,) = self.b.inbound()
        self.b.take()
        in_local_channel(self.b.store, self.b.id)
        with self.assertRaises(inbox.InboxError) as e:
            self.b.reply(got.id, "yes")
        self.assertIn(channel_local.REASON_BOTH, str(e.exception))

    def test_the_hub_check_without_a_local_record_is_what_it_was(self):
        self.assertIsNone(channel_local.local_conflict(self.b.store, self.b.id))
        self.p.message()
        self.assertIn("please check the build", self.b.take())


class EndingTest(LocalBase):
    """retire and forget end a local membership; activate does not bring it back; a removal that stopped half way does not
    come back by joining again."""

    def setUp(self):
        super().setUp()
        self.out = []

    def queued(self):
        return self.local("hello", sender=("a", ID_A), to=("b", ID_B))

    def test_retire_deletes_the_record_and_fails_what_waits_both_ways(self):
        did, back = self.queued(), self.local("back", sender=("b", ID_B), to=("a", ID_A))
        self.assertEqual(session_run.cmd_set_state(self.cfg, self.out.append, "b", "retired"), 0)
        self.assertIsNone(self.store.local_member(ID_B))
        self.assertIsNotNone(self.store.local_member(ID_A))
        for x in (did, back):
            self.assertEqual((self.row(x).state, self.row(x).reason), ("failed", "not-joined"))

    def test_activating_it_again_does_not_make_it_a_member(self):
        self.assertEqual(session_run.cmd_set_state(self.cfg, self.out.append, "b", "retired"), 0)
        self.assertEqual(session_run.cmd_set_state(self.cfg, self.out.append, "b", "active"), 0)
        self.assertIsNone(self.store.local_member(ID_B))
        did = self.local("hello", sender=("a", ID_A), to=("b", ID_B), membership={ID_B: self.mid[ID_B]})
        self.heartbeat()
        with dispatch.transaction(self.cfg.state_dir) as items:
            v = channel_local.verdict(self.cfg, runner(), self.row(did), self.rows["b"], later(1), store=self.store,
                                      conn=items.conn, rows=list(self.rows.values()))
        self.assertEqual((v.kind, v.code), ("drop", "not-joined"))

    def test_other_states_leave_the_record_alone(self):
        session_run.cmd_set_state(self.cfg, self.out.append, "b", "active")
        self.assertIsNotNone(self.store.local_member(ID_B))

    def test_forget_deletes_the_record_too(self):
        did = self.queued()
        write_rows(self.cfg.registry_path, [Row("a", "claude", "alice", SID_A, "/c", id=ID_A),
                                            Row("b", "claude", "alice", SID_B, "/c", state="retired", id=ID_B)], "t", self.cfg.history_dir)
        r = FakeRunner(strict=True)
        r.on(["tmux", "-u", "list-panes"], cp(out="\n"))
        r.on(["tmux", "-u", "has-session"], cp(rc=1))
        self.assertEqual(session_run.cmd_forget(self.cfg, r, self.out.append, "b"), 0)
        self.assertIsNone(self.store.local_member(ID_B))
        self.assertEqual(self.row(did).state, "failed")
        self.assertEqual([x.tmux for x in load_rows(self.cfg.registry_path)], ["a"])

    def test_a_removal_that_stopped_after_its_first_half_does_not_come_back_by_joining_again(self):
        did = self.queued()
        with mock.patch("sampan.channel_local.dispatch.transaction", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                channel_local.remove_member(self.cfg, ID_B, store=self.store, now=later(1))
        self.assertIsNone(self.store.local_member(ID_B))  # the record went first
        self.assertEqual(self.row(did).state, "queued")  # the second half never ran
        self.join(ID_B, SID_B)  # joined again: a new membership
        self.heartbeat()
        with dispatch.transaction(self.cfg.state_dir) as items:
            v = channel_local.verdict(self.cfg, runner(), self.row(did), self.rows["b"], later(1), store=self.store,
                                      conn=items.conn, rows=list(self.rows.values()))
        self.assertEqual((v.kind, v.code), ("drop", "not-joined"))  # the old message does not reach the new membership

    def test_the_sender_removed_the_same_way(self):
        did = self.queued()
        with mock.patch("sampan.channel_local.dispatch.transaction", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                channel_local.remove_member(self.cfg, ID_A, store=self.store, now=later(1))
        self.join(ID_A, SID_A)
        self.heartbeat()
        with dispatch.transaction(self.cfg.state_dir) as items:
            v = channel_local.verdict(self.cfg, runner(), self.row(did), self.rows["b"], later(1), store=self.store,
                                      conn=items.conn, rows=list(self.rows.values()))
        self.assertEqual((v.kind, v.code), ("drop", "not-joined"))

    def test_a_half_done_retire_is_told_not_hidden(self):
        with mock.patch("sampan.channel_local.remove_member", side_effect=OSError("disk")):
            self.assertEqual(session_run.cmd_set_state(self.cfg, self.out.append, "b", "retired"), 0)
        self.assertTrue(any("沒清乾淨" in s for s in self.out), self.out)


if __name__ == "__main__":
    unittest.main()
