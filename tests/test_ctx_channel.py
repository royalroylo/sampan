"""0.39 P2 stage 4: the size check on a local channel message and on a message from another machine (machine/session)."""
import dataclasses
import fcntl
import os
import unittest
from unittest import mock

from sampan import config, ctxguard, dispatch, remote
from sampan.connect import Rejected
from sampan.hub.core import Principal
from tests.test_local_channel_flow import FlowBase
from tests.test_remote import Setup

BIG = 320_000


def with_ctx(cfg, mode="warn"):
    return dataclasses.replace(cfg, ctx=config.CtxCfg(mode, 250_000, (("pm", 400_000),), True))


def lock_probe(taken):
    """A stand-in for ctxguard.deliver_alert that notes whether dispatches.lock was free when it was called."""
    def probe(cfg, alert, now, **kw):
        fd = os.open(cfg.state_dir / "dispatches.lock", os.O_WRONLY | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            taken.append(alert.kind)
        finally:
            os.close(fd)
    return probe


class LocalChannelCtxTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.tokens, self.measured = BIG, 0
        p = mock.patch("sampan.ctxcheck.context_tokens", side_effect=self._tokens)
        p.start()
        self.addCleanup(p.stop)

    def _tokens(self, *a):
        self.measured += 1
        return self.tokens

    def server(self, *a, **kw):
        s = super().server(*a, **kw)
        s.cfg = self.cfg
        return s

    def test_over_the_limit_warns_and_goes(self):
        out = self.send_tool()
        self.assertIn("超過", out["warning"])
        d = self.row(out["dispatch"])
        self.assertEqual(d.extra[ctxguard.WARN_KEY]["tokens"], BIG)
        self.assertEqual(d.extra["local"]["channel"], "team")  # the rest of the record is what it was

    def test_a_warn_and_a_block_are_told_to_the_upstream_path(self):
        from sampan import ctxalerts
        self.send_tool()
        self.cfg = with_ctx(self.cfg, "block")
        self.refused()
        kinds = [e["kind"] for e in ctxalerts.read(self.cfg.state_dir)[0]["unrouted"]]  # nobody above: kept for doctor
        self.assertEqual(kinds, ["warn", "block"])

    def test_the_dispatch_lock_is_free_when_the_upstream_is_told(self):
        taken = []
        with mock.patch("sampan.ctxguard.deliver_alert", side_effect=lock_probe(taken)):
            self.send_tool()
            self.cfg = with_ctx(self.cfg, "block")
            self.refused()
        self.assertEqual(taken, ["warn", "block"])

    def test_block_mode_refuses_with_the_code_other_and_makes_no_dispatch(self):
        self.cfg = with_ctx(self.cfg, "block")
        why = self.refused()
        self.assertTrue(why.startswith("other："), why)
        self.assertIn("超過", why)
        self.assertEqual(self.dispatches(), [])

    def test_under_the_limit_has_no_warning(self):
        self.tokens = 100_000
        self.assertNotIn("warning", self.send_tool())
        self.assertEqual(self.measured, 1)

    def test_unknown_size_goes(self):
        self.tokens = None
        self.cfg = with_ctx(self.cfg, "block")
        self.assertNotIn("warning", self.send_tool())


class RemoteCtxTest(Setup):
    def setUp(self):
        super().setUp()
        self.tokens, self.measured = BIG, 0
        p = mock.patch("sampan.ctxcheck.context_tokens", side_effect=self._tokens)
        p.start()
        self.addCleanup(p.stop)

    def _tokens(self, *a):
        self.measured += 1
        return self.tokens

    def env(self):
        self.send()
        self.a.conn.tick()
        return self.hub.fetch(Principal("client-desktop", "sub-desktop"))[0]

    def hook(self, mode):
        cfg = with_ctx(self.b.cfg, mode)
        return remote.make_deliver_local(cfg, None, self.b.store, now_fn=self.clock,
                                         status_fn=lambda cfg, run, **kw: self.b.rows)

    def remote_dispatches(self):
        return [x for x in dispatch.load(self.b.cfg.state_dir, ids=()) if remote.info(x)]

    def test_warn_delivers_and_records_the_warning(self):
        did = self.hook("warn")(self.env())
        d = self.b.dispatch(did)
        self.assertEqual(d.extra[ctxguard.WARN_KEY]["tokens"], BIG)

    def test_block_rejects_in_at_most_100_chars_and_makes_no_dispatch(self):
        with self.assertRaises(Rejected) as e:
            self.hook("block")(self.env())
        self.assertIn("超過", str(e.exception))
        self.assertLessEqual(len(str(e.exception)), 100)
        self.assertEqual(self.remote_dispatches(), [])

    def test_a_block_is_told_to_the_upstream_path_with_the_remote_sender_named(self):
        from sampan import ctxalerts
        with self.assertRaises(Rejected):
            self.hook("block")(self.env())
        e = ctxalerts.read(self.b.cfg.state_dir)[0]["unrouted"]
        self.assertEqual([(x["kind"], x["target"]) for x in e], [("block", "proj-a")])
        self.assertIn("laptop", e[0]["sender"])

    def test_the_dispatch_lock_is_free_when_the_upstream_is_told(self):
        taken = []
        with mock.patch("sampan.ctxguard.deliver_alert", side_effect=lock_probe(taken)):
            self.hook("warn")(self.env())
            with self.assertRaises(Rejected):
                self.hook("block")(self.env())  # the same envelope again would be found; a new one is judged
        self.assertEqual(taken, ["warn", "block"])

    def test_under_the_limit_goes_in_block_mode(self):
        self.tokens = 100_000
        did = self.hook("block")(self.env())
        self.assertNotIn(ctxguard.WARN_KEY, self.b.dispatch(did).extra)

    def test_a_remote_sender_is_never_a_terminal(self):
        with self.assertRaises(Rejected):
            self.hook("block")(self.env())  # a person at the other end's terminal is still judged (Known limits)

    def test_an_envelope_that_came_again_finds_its_message_even_if_the_target_grew(self):
        env = self.env()
        self.tokens = 100_000
        first = self.hook("block")(env)
        self.tokens, self.measured = BIG, 0
        self.assertEqual(self.hook("block")(env), first)  # not Rejected
        self.assertEqual(self.measured, 0)  # not even measured
        self.assertEqual(len(self.remote_dispatches()), 1)

    def test_not_running_is_still_refused_first(self):
        from sampan.status import State
        from tests.helpers import status_row
        self.b.rows[0] = status_row("proj-a", State.STOPPED)
        with self.assertRaises(Rejected) as e:
            self.hook("block")(self.env())
        self.assertIn("沒在執行", str(e.exception))
        self.assertEqual(self.measured, 0)


if __name__ == "__main__":
    unittest.main()
