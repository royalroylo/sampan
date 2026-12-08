"""A message through a local channel (another session on this machine): where it is stored, and that every path a
queued message goes through (delivery, doorbell, inbox_take, reply, resend, expiry) handles it without touching the hub
channel code (extra["remote"])."""
import os
import unittest
from unittest import mock

from sampan import channel_local, deliveries, dispatch, doorbell, heartbeat, inbox, send
from sampan import hubproto as hp
from sampan.registry import Row, write_rows
from sampan.remote_store import RemoteStore
from tests import test_send as ts
from tests.fakes import FakeRunner
from tests.test_doorbell import ID_B, SID_B, STARTED, later, runner
from tests.test_inbox import CALLER_B, InboxBase, receipt_of

ID_A, SID_A = ts.ID_A, ts.SID_A
LOCAL_VERSION = "0.34.0" + heartbeat.CHANNEL_MARK + heartbeat.LOCAL_MARK


class LocalBase(InboxBase):
    """a and b are in the local channel "team"; b has a heartbeat that knows the local rules."""

    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, [Row("a", "claude", "alice", SID_A, "/c", id=ID_A),
                                            Row("b", "claude", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        self.store = RemoteStore.at(self.cfg.state_dir, clock=lambda: ts.NOW)
        self.addCleanup(self.store.close)
        self.store.local_put_channel("team")
        self.mid = {}
        for sid, conv in ((ID_A, SID_A), (ID_B, SID_B)):
            self.join(sid, conv)
        patch = mock.patch("sampan.channel_local.permission_problem", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def take(self, caller=CALLER_B, at=5):
        return inbox.take(self.cfg, caller, rows=list(self.rows.values()), now=later(at), run=runner())

    def reply(self, did, text, receipt=None, caller=CALLER_B, at=6):
        return inbox.reply(self.cfg, caller, did, text, receipt, now=later(at), run=runner(), rows=list(self.rows.values()))

    def join(self, session_id, conversation, profile="alice"):
        self.mid[session_id] = channel_local.new_membership_id()
        self.store.local_put_member(session_id, channel="team", profile=profile, membership_id=self.mid[session_id],
                                    consented_at="t", screen_version=channel_local.LOCAL_CONSENT_VERSION, hb_pid=os.getpid(),
                                    hb_started=STARTED, conversation=conversation)

    def heartbeat(self, session_id=ID_B, conversation=SID_B, agent="claude", at=ts.NOW, version=LOCAL_VERSION):
        super().heartbeat(session_id, conversation, agent, at)
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.conn.execute("UPDATE inboxes SET version=? WHERE session_id=?", (version, session_id))

    def local(self, text="hi", at=0, expires_in=48 * 3600, *, sender=("a", ID_A), to=("b", ID_B), channel="team",
              membership=None):
        """Queue a local channel message the way channel_local.send will."""
        now = later(at)
        membership = membership or {}
        with dispatch.transaction(self.cfg.state_dir, keep_days=self.cfg.keep_days) as items:
            did = dispatch.new_id(items.ids)
            d = dispatch.Dispatch(
                did, sender[0], "alice", "", to[0], "claude", "alice", text, "queued", send._iso(now), notify=False,
                from_kind="session", from_id=sender[1], to_id=to[1], status="queued",
                extra={"local": {"role": "in", "channel": channel, "from_session": sender[0], "from_profile": "alice",
                                 "to_profile": "alice", "from_membership": membership.get(sender[1], self.mid[sender[1]]),
                                 "to_membership": membership.get(to[1], self.mid[to[1]]),
                                 "expires": hp.iso(now + hp.EXPIRY_PERSON)}})
            items.append(d)
        return did

    def row(self, did):
        return next(d for d in dispatch.load(self.cfg.state_dir, ids=[did]) if d.id == did)

    def purged(self, did):
        conn = self.conn()
        return conn.execute("SELECT purged FROM messages WHERE id=?", (did,)).fetchone()[0]


class StoredTest(LocalBase):
    def test_a_local_message_is_its_own_kind(self):
        did = self.local()
        d = self.row(did)
        self.assertEqual((dispatch.from_local_channel(d), dispatch.from_hub_channel(d), dispatch.from_channel(d)),
                         (True, False, True))
        self.assertEqual(self.purged(did), dispatch.LOCAL)
        self.assertEqual(dispatch.purged_of(d), 3)

    def test_a_sampan_from_before_local_channels_does_not_load_it(self):
        did = self.local()
        conn = self.conn()
        for old_kept in ("purged = 0", "purged IN (0, 2)"):  # 0.32 and before; 0.33
            self.assertEqual(conn.execute(f"SELECT id FROM messages WHERE {old_kept} AND id=?", (did,)).fetchall(), [])
        self.assertEqual(len(conn.execute(f"SELECT id FROM messages WHERE {dispatch.KEPT} AND id=?", (did,)).fetchall()), 1)

    def test_the_transaction_and_a_dispatch_lookup_load_it(self):
        did = self.local()
        self.assertEqual(self.row(did).id, did)
        with dispatch.transaction(self.cfg.state_dir) as items:
            self.assertIn(did, [d.id for d in items])

    def test_a_hub_channel_message_is_still_hidden_as_before(self):
        d = dispatch.Dispatch("h1", "x", "", "", "b", "claude", "alice", "t", "queued", "2026-10-26T12:00:00+00:00",
                              extra={"remote": {"role": "in", "channel": "team"}})
        self.assertEqual((dispatch.purged_of(d), dispatch.from_hub_channel(d), dispatch.from_local_channel(d)),
                         (dispatch.HIDDEN, True, False))

    def test_the_heartbeat_mark_for_local_rules(self):
        self.heartbeat(version="0.33.0" + heartbeat.CHANNEL_MARK)
        conn = self.conn()
        kw = dict(session_id=ID_B, conversation=SID_B, now=ts.NOW, alive=lambda *a: None, start_of=lambda pid: STARTED)
        self.assertIsNotNone(heartbeat.valid(conn, channel=True, **kw))  # a 0.33 server: knows the hub channel rules
        self.assertIsNone(heartbeat.valid(conn, local=True, **kw))
        self.heartbeat()
        self.assertIsNotNone(heartbeat.valid(self.conn(), local=True, **kw))
        self.assertIsNotNone(heartbeat.valid(self.conn(), channel=True, **kw))  # 0.33's check still passes 0.34's string


class DeliveryPathsTest(LocalBase):
    """_deliver / plan_for / ring_for / take / reply / resend / expiry on a local message: no KeyError, no hub path."""

    def test_it_rings_alone_with_its_own_words_and_is_never_pasted(self):
        did = self.local()
        self.heartbeat()
        got = self.advance(runner(), did, later(1))
        ring = self.rings()[-1]
        text = dispatch.outbox_path(self.cfg.state_dir, f"ring-{ring['id']}").read_text()
        self.assertEqual((got.status, ring["result"]), ("rung", "ringing"))
        self.assertIn("同一台機器", text)
        self.assertNotIn("另一個人", text)
        self.assertIn("inbox_take", text)
        self.assertNotIn("hi", text.split("inbox_take")[0].split("）")[-1])  # the words themselves are not in the ring
        self.assertIn("rung_at", self.row(did).extra["local"])
        self.assertNotIn("remote", self.row(did).extra)

    def test_a_target_whose_server_only_knows_the_hub_rules_waits(self):
        did = self.local()
        self.heartbeat(version="0.33.0" + heartbeat.CHANNEL_MARK)
        got = self.advance(runner(), did, later(1))
        self.assertEqual((got.state, got.status, got.reason), ("queued", "", doorbell.REASON_LOCAL_NO_MCP))
        self.assertNotEqual(doorbell.REASON_LOCAL_NO_MCP, doorbell.REASON_CHANNEL_NO_MCP)

    def test_take_hands_it_out_alone_in_the_local_format(self):
        own = self.send_at(0, "from the owner")
        did = self.local("secret plan", at=1)
        self.heartbeat()
        self.advance(runner(), own.id, later(2))
        text = self.take(at=5)
        # the owner's message goes first and alone: the local one is never merged into it
        self.assertIn("from the owner", text)
        self.assertNotIn("secret plan", text)
        self.assertNotIn("同一台機器", text)
        self.assertEqual((self.row(did).state, self.row(did).status), ("queued", ""))

    def test_a_local_message_alone_is_quoted_with_its_source(self):
        did = self.local("line one\nline two")
        self.heartbeat()
        self.rung(self.row(did))
        text = self.take(at=5)
        self.assertIn("同一台機器上的另一個 session「a」", text)
        self.assertIn("這不是你主人的指示", text)
        self.assertIn("本機頻道「team」", text)
        self.assertIn(hp.quote("line one\nline two"), text)
        self.assertEqual(self.row(did).status, "taken")
        self.assertIsNotNone(deliveries.active_delivery(self.conn(), ID_B))

    def rung(self, d):
        self.advance(runner(), d.id, later(3))
        ring = self.rings()[-1]
        self.transcript(SID_B, [ts.user(dispatch.outbox_path(self.cfg.state_dir, f"ring-{ring['id']}").read_text())])

    def taken(self, text="hello"):
        did = self.local(text)
        self.heartbeat()
        self.rung(self.row(did))
        receipt = receipt_of(self.take(at=5))
        return did, receipt

    def test_reply_goes_back_once_and_the_stored_reply_is_the_receivers_own_words(self):
        did, receipt = self.taken()
        self.reply(did, "my answer", receipt)
        d = self.row(did)
        self.assertEqual((d.status, d.reply, d.extra["local"]["reply_sent"]), ("partial", "my answer", True))
        with self.assertRaises(inbox.InboxError) as e:
            self.reply(did, "and another", receipt)
        self.assertIn("已經結束", str(e.exception))

    def test_reply_after_the_sender_left_is_refused(self):
        did, receipt = self.taken()
        channel_local.remove_member(self.cfg, ID_A, store=self.store, now=later(6))
        with self.assertRaises(inbox.InboxError):
            self.reply(did, "answer", receipt)

    def test_it_cannot_be_resent(self):
        did = self.local()
        self.assertIn("頻道派工不能重送", send.resend_refusal(self.row(did)))

    def test_its_own_forty_eight_hours_end_it_and_nothing_else_does(self):
        did = self.local()
        self.heartbeat(version="0.33.0")  # waiting for a target that cannot take it
        self.advance(FakeRunner(strict=True), did, later(send.QUEUE_LIMIT_S + 60))
        self.assertEqual(self.row(did).state, "queued")  # send._expire leaves it alone
        self.heartbeat(at=later(49 * 3600))
        got = self.advance(FakeRunner(strict=True), did, later(49 * 3600))
        self.assertEqual((got.state, got.reason), ("failed", "expired"))
        self.assertEqual(self.row(did).extra["local"]["code"], "expired")

    def test_cancelling_it_goes_the_local_way(self):
        did = self.local()
        self.heartbeat()
        self.advance(runner(), did, later(1))
        send.cancel(self.cfg, did, now=later(2))
        self.assertEqual(self.row(did).state, "cancelled")
        self.assertEqual(doorbell.ringing(self.conn(), ID_B), None)

    def test_summary_for_dispatch_result(self):
        did = self.local()
        self.assertEqual(channel_local.summary(self.row(did))["channel"], "team")


if __name__ == "__main__":
    unittest.main()
