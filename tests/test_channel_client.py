"""The client's channel records and the checks another person's text passes."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sampan import channel, dispatch
from sampan.claude_state import last_permission_mode
from sampan.status import State
from tests.fakes import FakeRunner, cp
from tests.helpers import make_env, status_row

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
SID = "11111111-2222-3333-4444-555555555555"
ID = "bbbbbbbb-0000-4000-8000-000000000002"


def user(mode=None, text="hi", **kw):
    rec = {"type": "user", "message": {"role": "user", "content": text}, **kw}
    if mode:
        rec["permissionMode"] = mode
    return rec


class Machine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_env(Path(tmp.name))
        self.row = status_row("api", sid=SID, pane="%2", id=ID)
        self.record(user("auto"))

    def record(self, *recs):
        import json
        folder = self.cfg.profiles["alice"].projects_dir / "-w"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{SID}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in recs))
        return path

    def run_with(self, args="claude --resume x", panes=True, ps=True):
        run = FakeRunner(strict=True)
        run.on(["tmux", "-u", "list-panes"], cp(0, "api\t%2\t100\tclaude\t/w\n" if panes else ""))
        run.on(["ps", "-A"], cp(0, f"  100     1 S    zsh zsh\n  200   100 S    claude {args}\n") if ps else cp(1))
        return run


class PermissionTest(Machine):
    def problem(self, **kw):
        return channel.permission_problem(self.cfg, self.run_with(**kw), self.row)

    def test_auto_is_fine(self):
        self.assertIsNone(self.problem())
        self.assertIsNone(self.problem(args="claude --allow-dangerously-skip-permissions"))

    def test_started_with_permissions_off(self):
        for args in ("claude --dangerously-skip-permissions", "claude --permission-mode bypassPermissions",
                     "claude --permission-mode=bypassPermissions --resume x"):
            self.assertEqual(self.problem(args=args), channel.REASON_BYPASS, args)

    def test_the_last_recorded_mode_counts(self):
        self.record(user("auto"), user("bypassPermissions"), user())
        self.assertEqual(self.problem(), channel.REASON_BYPASS)
        self.record(user("bypassPermissions"), {"type": "permission-mode", "permissionMode": "default"})
        self.assertIsNone(self.problem())

    def test_what_cannot_be_read_is_not_accepted(self):
        self.record(user(text='{"permissionMode": "auto"}'))  # only in the words: not a record of the mode
        self.assertEqual(self.problem(), channel.REASON_NO_MODE)
        self.record(user("auto", isSidechain=True))
        self.assertEqual(self.problem(), channel.REASON_NO_MODE)
        self.record(user("auto"))
        self.assertEqual(self.problem(panes=False), channel.REASON_NO_MODE)
        self.assertEqual(self.problem(ps=False), channel.REASON_NO_MODE)
        self.assertIsNone(last_permission_mode(Path("/nonexistent")))


class Joined(Machine):
    def setUp(self):
        super().setUp()
        from sampan.remote_store import RemoteStore
        self.store = RemoteStore.at(self.cfg.state_dir, clock=lambda: NOW)
        self.addCleanup(self.store.close)
        self.store.put("handle", "alice")
        self.directory()
        self.store.bind("team", ID, "api", "alice")

    def directory(self, names=("team",), paused=False, handle="alice", now=NOW, members=("alice", "bob")):
        entries = [{"name": n, "paused": paused, "members": [{"handle": m, "sessions": []} for m in members]} for n in names]
        channel.save_directory(self.cfg, self.store, entries, handle, now)

    def queued(self, person="bob", to_id=ID, expires=NOW + timedelta(hours=48)):
        with dispatch.transaction(self.cfg.state_dir) as items:
            did = dispatch.new_id(items.ids)
            items.append(dispatch.Dispatch(
                did, "頻道 team @bob/web", "", "", "api", "claude", "alice", "text", "queued", NOW.isoformat(),
                to_id=to_id, from_kind="unregistered",
                extra={"remote": {"role": "in", "id": "e", "channel": "team", "person": person, "public": "web",
                                  "expires": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}}))
        return self.stored(did)

    def stored(self, did):
        return next(d for d in dispatch.load(self.cfg.state_dir, ids=[did]) if d.id == did)


class GateTest(Joined):
    def verdict(self, d=None, now=NOW, row="same", permission=lambda *a: None):
        v = channel.gate(self.cfg, None, d or self.queued(), self.row if row == "same" else row, now, store=self.store,
                         permission=permission)
        return None if v is None else (v.kind, v.code)

    def test_passes(self):
        self.assertIsNone(self.verdict())

    def test_never_again(self):
        self.assertEqual(self.verdict(self.queued(expires=NOW)), ("drop", "expired"))
        self.assertEqual(self.verdict(self.queued(person="alice")), ("drop", "other"))
        self.assertEqual(self.verdict(self.queued(to_id="another-session")), ("drop", "not-joined"))
        self.store.unbind("team", ID)
        self.assertEqual(self.verdict(), ("drop", "not-joined"))

    def test_a_binding_under_another_seat_is_not_a_member(self):
        """A guard for the instant between a list that says another seat and the binding being dropped with it (the hub has
        already cleared its side): what is joined under the old consent is never put into the session."""
        data = self.store.get(channel.CACHE)
        data["items"][0]["seat"] = "new-seat"
        self.store.put(channel.CACHE, data)
        self.assertEqual(self.verdict(), ("drop", "not-joined"))

    def test_not_now(self):
        self.assertEqual(self.verdict(now=NOW + timedelta(seconds=121)), ("wait", "other"))
        self.assertEqual(self.verdict(row=None), ("wait", "not-running"))
        self.assertEqual(self.verdict(row=status_row("api", State.STOPPED, sid=SID, id=ID)), ("wait", "not-running"))
        self.assertEqual(self.verdict(permission=lambda *a: "no"), ("wait", "permission-mode"))
        self.directory(paused=True)
        self.assertEqual(self.verdict(), ("wait", "other"))

    def test_confirm_off_stops_the_channel(self):
        import dataclasses
        self.cfg = dataclasses.replace(self.cfg, mcp_confirm=False)
        self.assertEqual(self.verdict(), ("wait", "other"))


class LeavingTest(Joined):
    def test_a_channel_that_is_gone_takes_the_binding_and_the_queue_with_it(self):
        d = self.queued()
        self.directory(names=())
        self.assertEqual(self.store.bindings(), [])
        got = self.stored(d.id)
        self.assertEqual((got.state, got.reason), ("failed", "not-joined"))

    def test_what_a_removed_member_sent_never_goes_in(self):
        d = self.queued()
        self.directory(members=("alice",))
        self.assertEqual((self.stored(d.id).state, self.stored(d.id).reason), ("failed", "not-joined"))
        self.assertEqual(len(self.store.bindings()), 1)

    def test_a_sender_the_list_does_not_show_yet_waits(self):
        self.directory(members=("alice",))
        v = channel.gate(self.cfg, None, self.queued(), self.row, NOW, store=self.store, permission=lambda *a: None)
        self.assertEqual(v.kind, "wait")

    def test_added_again_is_not_joined_again(self):
        d = self.queued()
        channel.save_directory(self.cfg, self.store, [
            {"name": "team", "seat": "another", "members": [{"handle": "alice", "sessions": []}, {"handle": "bob", "sessions": []}]}],
            "alice", NOW)
        self.assertEqual(self.store.bindings(), [])
        self.assertEqual((self.stored(d.id).state, self.stored(d.id).reason), ("failed", "not-joined"))

    def test_another_account_does_not_inherit_the_bindings(self):
        self.directory(handle="carol")
        self.assertEqual(self.store.bindings(), [])

    def test_only_names_in_order_are_kept(self):
        channel.save_directory(self.cfg, self.store, [
            {"name": "team", "charter": "a\x1b[2J", "members": [{"handle": "x\ny", "sessions": []},
                                                              {"handle": "bob", "sessions": [{"session": "〔sampan〕"}]}]},
            {"name": "bad name"}, "junk"], "alice", NOW)
        (entry,) = channel.cached(self.store, NOW)["channels"].values()
        self.assertEqual((entry["charter"], entry["members"]), ("", [{"handle": "bob", "sessions": []}]))


if __name__ == "__main__":
    unittest.main()
