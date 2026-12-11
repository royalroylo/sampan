"""A channel message that went into the other session and got no reply is not a failed delivery: status no_reply (state
stays failed so an older sampan only shows what it always showed), shown the same way on every screen."""
import re
import unittest
from pathlib import Path

from sampan import channel, channel_remote, dispatch, mcp_server, send
from sampan import hubproto as hp
from tests.channel_box import Pair

ROOT = Path(__file__).resolve().parents[1]


class Case(unittest.TestCase):
    def setUp(self):
        self.p = Pair(self)
        self.a, self.b, self.clock = self.p.alice, self.p.bob, self.p.clock

    def ending(self, kind, reason="other", status="failed", phase=None):
        """What the hub hands alice: bob's failed reply, or a receipt (kind "receipt", phase)."""
        r = channel.info(self.sent)
        env = hp.new_channel_envelope("reply" if kind == "reply" else "receipt", "team", now=self.clock(),
                                      **({"in_reply_to": r["id"], "status": status, "reason": reason} if kind == "reply"
                                         else {"ref": r["id"], "phase": phase, "reason": reason}))
        env["channel"], env["from"] = "team", {"person": "bob", "session": "api"}
        return env

    def reply(self, **kw):
        channel_remote.apply_reply(self.a.cfg, self.ending("reply", **kw), self.clock())

    def receipt(self, phase):
        channel_remote.apply_receipt(self.a.cfg, self.ending("receipt", phase=phase), self.clock())

    def now(self):
        return self.a.get(self.sent.id)


class NoReplyTest(Case):
    def setUp(self):
        super().setUp()
        self.sent = self.a.send("@bob/api")

    def test_sent_then_failed_other_is_no_reply(self):
        self.receipt("sent")
        self.reply()
        d = self.now()
        self.assertEqual((d.state, d.status, d.reason, d.reply), ("failed", "no_reply", dispatch.NO_REPLY_TEXT, None))
        self.assertTrue(send.is_no_reply(d))
        self.assertEqual(send.state_label(d), send.NO_REPLY_LABEL)

    def test_failed_other_without_a_sent_receipt_stays_a_failure(self):
        self.reply()
        d = self.now()
        self.assertEqual((d.state, send.status_of(d), d.reason), ("failed", "failed", "other"))
        self.assertFalse(send.is_no_reply(d))

    def test_other_reasons_after_sent_stay_failures(self):
        for code in ("not-running", "not-joined", "permission-mode", "expired"):
            with self.subTest(code=code):
                self.setUp()
                self.receipt("sent")
                self.reply(reason=code)
                self.assertEqual((send.status_of(self.now()), self.now().reason), ("failed", code))

    def test_the_reply_before_the_receipt_is_upgraded_by_the_receipt(self):
        self.reply()  # a sent receipt that went through outbox retry comes after the failed reply
        self.assertEqual(send.status_of(self.now()), "failed")
        self.receipt("sent")
        d = self.now()
        self.assertEqual((d.state, d.status, d.reason), ("failed", "no_reply", dispatch.NO_REPLY_TEXT))
        self.assertTrue(d.sent_at)

    def test_a_late_receipt_does_not_upgrade_another_failure(self):
        self.reply(reason="not-joined")
        self.receipt("sent")
        self.assertEqual((send.status_of(self.now()), self.now().reason), ("failed", "not-joined"))

    def test_nothing_after_a_no_reply_moves_it(self):
        self.receipt("sent")
        self.reply()
        before = self.now()
        self.reply()  # a duplicate
        self.receipt("sent")
        self.receipt("taken")
        self.reply(status="done")
        d = self.now()
        self.assertEqual((d.state, d.status, d.reason, d.done_at), (before.state, before.status, before.reason, before.done_at))

    def test_a_hub_expiry_after_sent_is_no_reply_before_sent_it_is_expired(self):
        self.receipt("expired")
        self.assertEqual((send.status_of(self.now()), self.now().reason), ("failed", "expired"))
        self.setUp()
        self.receipt("sent")
        self.receipt("expired")
        self.assertEqual(self.now().status, "no_reply")

    def test_a_reply_with_words_is_still_a_reply(self):
        self.receipt("sent")
        env = self.ending("reply", status="done")
        env["body"] = "ok"
        channel_remote.apply_reply(self.a.cfg, env, self.clock())
        self.assertEqual((self.now().state, send.status_of(self.now())), ("done", "replied"))


class ShownTest(Case):
    def setUp(self):
        super().setUp()
        self.sent = self.a.send("@bob/api")
        self.receipt("sent")
        self.reply()

    def test_the_notice_says_delivered_not_failed(self):
        text = send.notice_text(self.now())
        self.assertIn("已送達", text)
        self.assertNotIn("失敗", text)
        self.assertNotIn("已回覆", text)

    def test_the_merged_notice_keeps_it_apart_from_replies_and_failures(self):
        other = dispatch.Dispatch("zz01", "web", "", "claude", "x", "", "", "t", "failed", "2026-12-11T00:00:00+00:00",
                                  reason="not-running", status="failed")
        text = send.merged_notice_text([self.now(), other], [self.now(), other])
        self.assertIn(f"{self.now().id} {dispatch.NO_REPLY_TEXT}", text)
        self.assertIn("zz01 失敗：", text)
        self.assertNotIn("已回覆", text)

    def test_dispatch_result_says_delivered_and_not_replied(self):
        srv = mcp_server.Server.__new__(mcp_server.Server)
        srv.cfg, srv._own, srv._wait = self.a.cfg, self.a.get, lambda did, wait: self.a.get(did)
        srv._channel_reply_withheld = lambda d: None
        out = srv.tool_dispatch_result({"id": self.sent.id})
        self.assertEqual((out["delivered"], out["replied"]), (True, False))
        self.assertEqual((out["state"], out["status"], out["label"]), ("failed", "no_reply", send.NO_REPLY_LABEL))
        self.assertEqual(out["status_label"], dispatch.NO_REPLY_TEXT)
        self.assertEqual(len(out["deliveries"]), 1)
        self.assertEqual(out["deliveries"][0]["kind"], "channel")

    def test_a_failure_with_a_notice_already_told_is_upgraded_by_code_not_by_text(self):
        Case.setUp(self)
        self.sent = self.a.send("@bob/api")
        self.reply()
        with dispatch.transaction(self.a.cfg.state_dir, ids=[self.sent.id]) as items:  # a notice added words after the code
            next(x for x in items if x.id == self.sent.id).reason = "other；完成通知已送出"
        self.receipt("sent")
        self.assertEqual(send.status_of(self.now()), "no_reply")

    def test_a_failure_to_deliver_says_not_delivered(self):
        Case.setUp(self)  # fresh: no receipt
        self.sent = self.a.send("@bob/api")
        self.reply(reason="not-running")
        srv = mcp_server.Server.__new__(mcp_server.Server)
        srv.cfg, srv._own, srv._wait = self.a.cfg, self.a.get, lambda did, wait: self.a.get(did)
        srv._channel_reply_withheld = lambda d: None
        out = srv.tool_dispatch_result({"id": self.sent.id})
        self.assertEqual((out["delivered"], out["replied"], out["deliveries"]), (False, False, []))

    def test_lists_and_show_name_it(self):
        lines = []
        send.cmd_dispatches(self.a.cfg, lines.append, all_=True)
        self.assertTrue(any(send.NO_REPLY_LABEL in x for x in lines))
        shown = []
        rc = send.cmd_show(self.a.cfg, self.a.run, shown.append, self.sent.id, status_fn=self.a.status_fn)
        self.assertEqual(rc, 0)  # not a failure
        self.assertIn(send.NO_REPLY_LABEL, shown[0])
        self.assertNotIn("失敗", shown[0])
        self.assertNotIn("❌", "\n".join(shown))

    def test_the_screen_row_is_not_an_error_colour(self):
        from sampan.ui import dispatch_watch
        cells = dispatch_watch.dispatch_cells(self.now())
        self.assertEqual(cells[3], (send.NO_REPLY_LABEL, "warn"))


class NoStateLabelLeftTest(unittest.TestCase):
    def test_every_screen_goes_through_state_label(self):
        """A state shown by STATE_LABELS[d.state] would call a no-reply "失敗" again."""
        bad = []
        for path in (ROOT / "src" / "sampan").rglob("*.py"):
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if re.search(r"STATE_LABELS\[", line) and "def state_label" not in line and "else STATE_LABELS[d.state]" not in line:
                    bad.append(f"{path.name}:{n}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
