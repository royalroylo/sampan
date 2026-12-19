"""0.39 P2 stage 5: telling the upstream of a send over a context limit (no dispatch, no ring)."""
import dataclasses
import io
import os
import unittest
from datetime import timedelta
from unittest import mock

from sampan import (
    actionlog,
    config,
    ctxalerts,
    ctxguard,
    dispatch,
    doctor,
    heartbeat,
    inbox,
    mcp_server,
    notify,
    send,
    tree,
)
from sampan.status import State
from tests.helpers import status_row
from tests.test_ctx_send import BIG, Measured
from tests.test_doorbell import ID_B, STARTED, runner
from tests.test_inbox import InboxBase
from tests.test_send import CALLER_A, ID_A, NOW, SID_B

ID_Z = "zzzzzzzz-0000-4000-8000-000000000009"
SECRET = "XYZZY-the-words-of-the-message"
NOTIFY = ("/usr/bin/true",)


class Notice(Measured, InboxBase):
    """a (sender) sends to b (big); z is b's confirmed parent."""

    def setUp(self):
        super().setUp()
        self.rows["z"] = status_row("z", sid="zz-sid", pane="%9", id=ID_Z)
        self.set_parent(ID_B, ID_Z)
        self.calls = []
        for p in (mock.patch("sampan.notify.run_command", side_effect=self._run_command),
                  mock.patch("sampan.procs.start_time", return_value=STARTED)):
            p.start()
            self.addCleanup(p.stop)

    def _run_command(self, ncfg, message):
        self.calls.append((ncfg, message))
        return notify.Result(0)

    def set_parent(self, child, parent):
        def fn(t):
            e = t.ensure(child)
            e.parent, e.set_by, e.confirmed_at = parent, "human", "2026-12-12T00:00:00Z"
        tree.edit(self.cfg.state_dir, fn)

    def beat(self, sid=ID_Z, conversation="zz-sid"):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.conn.execute("INSERT OR REPLACE INTO inboxes (session_id, nonce, agent, conversation, pid, started, version, at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (sid, f"n-{sid}", "claude", conversation, os.getpid(), STARTED,
                                "0.39.0" + heartbeat.CHANNEL_MARK + heartbeat.LOCAL_MARK, NOW.isoformat(timespec="seconds")))

    def owner(self, passed=True, stale=False):
        """b's owner is owner1, reached by NOTIFY."""
        def fn(t):
            t.ensure(ID_B).owner = "owner1"
        tree.edit(self.cfg.state_dir, fn)
        ncfg = config.NotifyCfg("owner1", NOTIFY, 20)
        self.cfg = dataclasses.replace(self.cfg, notify={"owner1": ncfg})
        if passed:
            notify.record_pass(self.cfg.state_dir, "owner1", NOTIFY, (NOW - timedelta(days=60 if stale else 1)).isoformat(timespec="seconds"))

    def alerts(self, sid=ID_Z):
        return ctxalerts.alerts_for(self.cfg.state_dir, sid, NOW)

    def unrouted(self):
        return ctxalerts.read(self.cfg.state_dir)[0]["unrouted"]

    def log(self):
        p = actionlog.log_path(self.cfg)
        return p.read_text() if p.exists() else ""

    def everything(self):
        """every place a message body could leak to"""
        parts = [self.log()] + [m for _c, m in self.calls]
        f = self.cfg.state_dir / ctxalerts.FILE
        return "\n".join(parts + ([f.read_text()] if f.exists() else []))


class SessionUpstreamTest(Notice):
    def test_a_warn_leaves_an_alert_for_the_upstream_and_makes_no_dispatch_for_it(self):
        self.beat()
        before = len(dispatch.load(self.cfg.state_dir, ids=()))
        self.assertNotIsInstance(self.submit(message=SECRET), str)
        self.assertEqual([(e["sender"], e["target"], e["kind"]) for e in self.alerts()], [("a", "b", "warn")])
        self.assertEqual(len(dispatch.load(self.cfg.state_dir, ids=())), before + 1)  # the message itself only
        self.assertEqual(self.calls, [])  # a session upstream: no second notice to a person
        self.assertNotIn(SECRET, self.everything())

    def test_a_block_is_told_too(self):
        self.beat()
        self.mode("block")
        self.assertIsInstance(self.submit(message=SECRET), str)
        self.assertEqual([e["kind"] for e in self.alerts()], ["block"])
        self.assertNotIn(SECRET, self.everything())

    def test_the_take_shows_it_once_first_even_with_no_message_and_not_in_the_receipt(self):
        self.beat()
        self.submit()
        self.beat(ID_B, SID_B)
        text = inbox.take(self.cfg, mcp_caller(ID_Z, "z"), rows=list(self.rows.values()), now=NOW + timedelta(seconds=5))
        self.assertTrue(text.startswith("〔sampan 提醒｜不用回覆〕"), text)
        self.assertIn("沒有新訊息", text)
        self.assertNotIn("N 則", text)
        again = inbox.take(self.cfg, mcp_caller(ID_Z, "z"), rows=list(self.rows.values()), now=NOW + timedelta(seconds=6))
        self.assertNotIn("提醒", again)

    def test_the_upstream_being_the_sender_is_not_told(self):
        self.beat()
        self.assertNotIsInstance(self.submit(caller=mcp_caller(ID_Z, "z")), str)
        self.assertEqual(self.alerts(), [])

    def test_the_same_sender_and_target_merge_into_one_entry(self):
        self.beat()
        self.submit()
        self.submit()
        self.assertEqual([e["count"] for e in self.alerts()], [2])

    def test_no_dispatch_is_made_for_the_alert_and_a_terminal_sender_is_not_judged(self):
        self.beat()
        self.submit(caller=send.TERMINAL)
        self.assertEqual(self.alerts(), [])

    def test_a_batch_tells_once_per_target_after_the_transaction(self):
        self.beat()
        r = send.submit_batch(self.cfg, runner(), CALLER_A, ["b"], "hi", raw=False, notify=False, now=NOW, status_fn=self.status_fn)
        self.assertNotIsInstance(r, str)
        self.assertEqual(len(self.alerts()), 1)

    def test_a_batch_where_every_target_is_over_in_block_mode_still_tells(self):
        self.beat()
        self.mode("block")
        r = send.submit_batch(self.cfg, runner(), CALLER_A, ["b"], "hi", raw=False, notify=False, now=NOW, status_fn=self.status_fn)
        self.assertIsInstance(r, str)
        self.assertEqual([e["kind"] for e in self.alerts()], ["block"])

    def test_the_tool_results_carry_the_callers_own_alerts_only(self):
        self.beat()
        self.submit()
        s = server(self, mcp_caller(ID_Z, "z"))
        self.assertEqual([e["target"] for e in s.tool_list_sessions({})["ctx_alerts"]], ["b"])
        self.assertEqual(len(self.alerts()), 1)  # a list does not consume
        other = server(self, CALLER_A).tool_list_sessions({})
        self.assertNotIn("ctx_alerts", other)

    def test_nothing_is_added_when_there_is_no_alert(self):
        self.assertNotIn("ctx_alerts", server(self, mcp_caller(ID_Z, "z")).tool_list_sessions({}))


class OtherPathsTest(Notice):
    def test_dispatch_result_reads_the_alerts_without_consuming_them(self):
        self.beat()
        d = self.submit()
        s = server(self, mcp_caller(ID_Z, "z"))
        s._own = lambda did: d  # z is not the sender: the point here is only what the result carries
        out = s.tool_dispatch_result({"id": d.id})
        self.assertEqual([e["sender"] for e in out["ctx_alerts"]], ["a"])
        self.assertEqual(len(self.alerts()), 1)
        self.assertNotIn("ctx_alerts", server(self, CALLER_A).tool_dispatch_result({"id": d.id}))

    def test_a_resend_over_the_limit_tells_the_upstream_too(self):
        self.beat()
        d = self.submit()
        with dispatch.transaction(self.cfg.state_dir) as items:
            next(x for x in items if x.id == d.id).state = "failed"
        ctxalerts.consume(self.cfg.state_dir, ID_Z, NOW)
        r = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"], rows=list(self.rows.values()), caller_kind="session")
        self.assertNotIsInstance(r, str)
        self.assertEqual([e["sender"] for e in self.alerts()], ["a"])


class BatchAndLockTest(Notice):
    def test_a_warn_for_a_batch_that_was_not_made_is_not_told_but_a_block_is(self):
        self.beat()
        with mock.patch("sampan.send._record", side_effect=dispatch.DispatchError("db busy")):
            r = send.submit_batch(self.cfg, runner(), CALLER_A, ["b"], "hi", raw=False, notify=False, now=NOW, status_fn=self.status_fn)
        self.assertIsInstance(r, str)
        self.assertEqual(self.alerts(), [])  # "sent anyway" would have been untrue
        self.mode("block")
        send.submit_batch(self.cfg, runner(), CALLER_A, ["b"], "hi", raw=False, notify=False, now=NOW, status_fn=self.status_fn)
        self.assertEqual([e["kind"] for e in self.alerts()], ["block"])

    def test_the_dispatch_lock_is_free_when_the_upstream_is_told(self):
        import fcntl
        taken = []

        def probe(cfg, alert, now, **kw):
            fd = os.open(cfg.state_dir / "dispatches.lock", os.O_WRONLY | os.O_CREAT)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises when somebody holds it
                taken.append(alert.kind)
            finally:
                os.close(fd)
        with mock.patch("sampan.ctxguard.deliver_alert", side_effect=probe):
            self.submit()  # warn
            self.mode("block")
            self.submit()  # block
            send.submit_batch(self.cfg, runner(), CALLER_A, ["b"], "hi", raw=False, notify=False, now=NOW, status_fn=self.status_fn)
            self.mode("warn")
            d = self.submit()
            with dispatch.transaction(self.cfg.state_dir) as items:
                next(x for x in items if x.id == d.id).state = "failed"
            send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"], rows=list(self.rows.values()), caller_kind="session")
        self.assertEqual(taken, ["warn", "block", "block", "warn", "warn"])

    def test_the_text_names_the_upstream_or_the_owner(self):
        self.assertIn("請找上游 z", self.submit_text())
        self.owner()
        self.set_parent(ID_B, "")  # no upstream session any more
        self.assertIn("沒有上游 session，請找 owner1", self.submit_text())

    def submit_text(self):
        self.mode("block")
        return self.submit()


class PersonTest(Notice):
    def test_a_session_upstream_without_a_heartbeat_goes_to_the_owner(self):
        self.owner()
        self.submit(message=SECRET)
        self.assertEqual(len(self.calls), 1)
        ncfg, message = self.calls[0]
        self.assertIn("「a」", message)
        self.assertIn("320k", message)
        self.assertLessEqual(ncfg.timeout_s, 5)
        self.assertNotIn(SECRET, self.everything())
        self.assertEqual(self.alerts(), [])

    def test_a_person_is_told_once_in_30_minutes(self):
        self.owner()
        self.submit()
        self.submit()
        self.assertEqual(len(self.calls), 1)

    def test_a_notify_that_did_not_pass_or_is_stale_is_not_used(self):
        self.owner(passed=False)
        self.submit()
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.unrouted()), 1)

    def test_a_stale_pass_is_not_used(self):
        self.owner(stale=True)
        self.submit()
        self.assertEqual(self.calls, [])
        self.assertEqual(len(self.unrouted()), 1)

    def test_a_failing_command_is_unrouted_and_the_send_goes(self):
        self.owner()
        notify.run_command.side_effect = lambda n, m: notify.Result(1)
        self.assertNotIsInstance(self.submit(), str)
        self.assertEqual(len(self.unrouted()), 1)

    def test_a_slow_command_cannot_hold_a_send_longer_than_five_seconds(self):
        import time
        self.owner()
        script = self.cfg.state_dir.parent / "slow.sh"
        script.write_text("#!/bin/sh\nsleep 30\n")
        script.chmod(0o755)
        ncfg = config.NotifyCfg("owner1", (str(script),), 120)
        self.cfg = dataclasses.replace(self.cfg, notify={"owner1": ncfg})
        notify.record_pass(self.cfg.state_dir, "owner1", (str(script),), (NOW - timedelta(days=1)).isoformat(timespec="seconds"))
        mock.patch.stopall()
        mp = mock.patch("sampan.ctxcheck.context_tokens", return_value=BIG)
        mp.start()
        self.addCleanup(mp.stop)
        start = time.monotonic()
        self.assertNotIsInstance(self.submit(), str)
        self.assertLess(time.monotonic() - start, 9)
        self.assertEqual(len(self.unrouted()), 1)


class NobodyTest(Notice):
    def test_nobody_to_tell_is_kept_for_doctor_and_logged_and_the_send_goes(self):
        self.assertNotIsInstance(self.submit(message=SECRET), str)
        self.assertEqual([(e["sender"], e["target"]) for e in self.unrouted()], [("a", "b")])
        self.assertIn("沒有人收到", self.log())
        self.assertNotIn(SECRET, self.everything())
        self.assertTrue(any("沒有人收到" in c.title for c in doctor._ctx_alerts(self.cfg, NOW)))

    def test_a_broken_file_never_stops_a_send(self):
        (self.cfg.state_dir / ctxalerts.FILE).write_text("{nope")
        self.assertNotIsInstance(self.submit(), str)
        self.assertTrue(any("ctx-alerts.json" in c.title for c in doctor._ctx_alerts(self.cfg, NOW)))

    def test_doctor_names_an_upstream_the_registry_forgot_and_a_forgotten_ctx_json_entry(self):
        from sampan import ctxstore
        from sampan.registry import Row, write_rows
        write_rows(self.cfg.registry_path, [Row("b", "claude", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        ctxalerts.add(self.cfg.state_dir, "gone-id-0000", "a", "b", 1, 1, "warn", NOW)
        ctxstore.set_field(self.cfg.state_dir, "forgotten-1234", "limit", 300_000)
        titles = [c.title for c in doctor._ctx_alerts(self.cfg, NOW)] + [c.title for c in doctor._ctx(self.cfg)]
        self.assertTrue(any("gone-id-" in t and "ctx-alerts.json" in t for t in titles), titles)
        self.assertTrue(any("forgotte" in t and "ctx.json" in t for t in titles), titles)

    def test_doctor_says_when_a_roles_key_could_never_be_set(self):
        cfg = dataclasses.replace(self.cfg, ctx=config.CtxCfg("warn", 250_000, (("PM Team", 300_000), ("pm", 400_000)), True))
        titles = [c.title for c in doctor._ctx(cfg)]
        self.assertTrue(any("PM Team" in t for t in titles), titles)
        self.assertFalse(any("'pm'" in t for t in titles))

    def test_doctor_says_nothing_without_the_file(self):
        self.assertEqual(doctor._ctx_alerts(self.cfg, NOW), [])

    def test_a_mid_chain_upstream_is_found_through_a_stopped_parent(self):
        self.set_parent(ID_Z, ID_A)  # a is z's parent, z runs
        self.assertEqual(ctxguard.upstream_for(self.cfg, list(self.rows.values()), self.rows["b"]).row.id, ID_Z)
        self.rows["z"] = dataclasses.replace(self.rows["z"], state=State.STOPPED)
        self.assertEqual(ctxguard.upstream_for(self.cfg, list(self.rows.values()), self.rows["b"]).row.id, ID_A)

    def test_a_broken_tree_counts_as_no_tree(self):
        (self.cfg.state_dir / "tree.json").write_text("{nope")
        self.assertEqual(ctxguard.upstream_for(self.cfg, list(self.rows.values()), self.rows["b"]).kind, "none")


def mcp_caller(sid, name):
    return send.Caller(name, "alice", "claude", "%9", id=sid)


def server(case, caller):
    s = mcp_server.Server(case.cfg, runner(), io.StringIO(), io.StringIO(), caller=caller, parent_agent=True,
                          status_fn=case.status_fn, now_fn=lambda: NOW)
    s.client_name = mcp_server.CLAUDE_CODE
    return s


if __name__ == "__main__":
    unittest.main()
