import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan.registry import Row, write_rows
from sampan.restore import Candidate, candidates, cmd_restore, start_one
from tests.fakes import FakeRunner, cp, pane_line, ps_line
from tests.helpers import make_env
from tests.test_claude_state import write_session

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"
TID = "01a1568b-81c2-71f1-99f7-b7a590f4ed96"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = datetime(2026, 10, 20, 2, 0, tzinfo=timezone.utc)
CLAUDE_TRUST = "Accessing workspace:\n\n /Users/u/proj\n\n Quick safety check: Is this a project you created or one you trust?\n ❯ 1. Yes, I trust this folder\n   2. No, exit\n"


def dead(pid, sig):
    raise ProcessLookupError(pid)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_env(self.tmp)
        self.cwd = self.tmp / "repo-proj"
        self.cwd.mkdir()
        self.msgs = []
        self.events = []  # send-keys and sleep calls, in order
        self.panes = []
        self.procs = []
        self.screen = ""
        self.server = True
        self.server_id = None  # the live tmux server's pid-start_time (None: list-sessions prints none)
        self.on_send = None

    def transcript(self, sid, days_ago=1, profile="alice"):
        d = self.cfg.profiles[profile].projects_dir / "-x"
        d.mkdir(parents=True, exist_ok=True)
        ts = (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
        (d / f"{sid}.jsonl").write_text(json.dumps({"type": "user", "timestamp": ts}) + "\n")

    def rollout(self, tid, days_ago=1):
        p = self.cfg.codex.home / "sessions/2026/10/20" / f"rollout-2026-10-20T07-42-25-{tid}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
        p.write_text(json.dumps({"timestamp": ts, "type": "session_meta"}) + "\n")
        return p

    def registry(self, rows):
        write_rows(self.cfg.registry_path, rows, "t", self.cfg.history_dir)

    def runner(self):
        r = FakeRunner(strict=True)

        def list_panes(_a):
            return cp(out="\n".join(self.panes) + "\n") if self.server else cp(rc=1, err="no server running")

        def send(a):
            self.events.append(("keys", a[4:]))
            if self.on_send:
                self.on_send(a[4:])
            return cp()

        made = []

        def new_session(a):
            self.server = True
            made.append(a)
            return cp(out=f"%{49 + len(made)}\n")

        r.on(["tmux", "-u", "list-panes"], list_panes)
        def list_sessions(a):
            if not self.server:
                return cp(rc=1)
            return cp(out=f"{self.server_id}\n") if "#{pid}-#{start_time}" in a and self.server_id else cp()

        r.on(["tmux", "-u", "list-sessions"], list_sessions)
        r.on(["tmux", "-u", "new-session"], new_session)
        r.on(["tmux", "-u", "set-option"], cp())
        r.on(["tmux", "-u", "send-keys"], send)
        r.on(["tmux", "-u", "capture-pane"], lambda a: cp(out=self.screen))
        r.on(["ps", "-A"], lambda a: cp(out="\n".join(self.procs) + "\n"))
        r.on(["ps", "eww"], cp())  # no environment readable
        return r

    def sleep(self, s):
        self.events.append(("sleep", s))

    def restore(self, r, answers=("",), **kw):
        answers = list(answers)
        kw.setdefault("timeout", 0)
        kw.setdefault("alive", dead)
        return cmd_restore(self.cfg, r, self.msgs.append, lambda _p: answers.pop(0) if answers else None,
                           sleep=self.sleep, now_fn=lambda: NOW, **kw)

    def keys(self):
        return [e[1] for e in self.events if e[0] == "keys"]

    def sleeps(self):
        return [e[1] for e in self.events if e[0] == "sleep"]

    def text(self):
        return "\n".join(self.msgs)


class CandidatesTest(Base):
    def test_default_selection_is_recent_active_only(self):
        self.transcript(A, days_ago=3)
        self.transcript(B, days_ago=10)
        self.transcript(C, days_ago=1)
        self.registry([Row("recent", "claude", "alice", A, str(self.cwd)),
                       Row("stale", "claude", "alice", B, str(self.cwd)),
                       Row("old", "claude", "alice", C, str(self.cwd), "retired")])
        cands = candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)
        self.assertEqual([(c.row.tmux, c.selected, c.skip) for c in cands],
                         [("recent", True, None), ("stale", False, None)])
        self.assertIsInstance(cands[0], Candidate)
        self.assertEqual(cands[0].last, NOW - timedelta(days=3))

    def test_session_with_running_agent_not_listed(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("x", "%7", 100, "claude", str(self.cwd))]
        self.procs = [ps_line(100, 1, "-zsh", "-zsh"), ps_line(200, 100, "claude", "claude")]
        self.assertEqual(candidates(self.cfg, self.runner(), _rows(self.cfg), NOW), [])

    def test_skip_reasons(self):
        self.transcript(A)
        self.rollout(TID)
        self.registry([Row("nodir", "claude", "alice", A, "/no/such/dir"),
                       Row("notx", "claude", "alice", B, str(self.cwd)),
                       Row("noprof", "claude", "gone", A, str(self.cwd)),
                       Row("cx-noid", "codex", "", "", str(self.cwd)),
                       Row("cx-badid", "codex", "", "*", str(self.cwd)),
                       Row("cl-noid", "claude", "alice", "", str(self.cwd)),
                       Row("cl-badid", "claude", "alice", "*", str(self.cwd)),
                       Row("wrongprof", "claude", "work", A, str(self.cwd)),
                       Row("cx-norollout", "codex", "", C, str(self.cwd)),
                       Row("cx-ok", "codex", "", TID, str(self.cwd))])
        skips = {c.row.tmux: c.skip for c in candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)}
        self.assertIn("目錄不存在", skips["nodir"])
        self.assertIn("找不到逐字稿", skips["notx"])
        self.assertIn("profile gone", skips["noprof"])
        for name in ("cx-noid", "cl-noid"):
            self.assertIn("沒有對話 id", skips[name])
        for name in ("cx-badid", "cl-badid"):
            self.assertIn("不是 UUID", skips[name])
        self.assertIn("逐字稿在 profile alice，不是 work", skips["wrongprof"])
        self.assertIn("找不到 rollout", skips["cx-norollout"])
        self.assertIsNone(skips["cx-ok"])

    def test_restore_skips_rows_of_disabled_profile(self):
        from sampan.config import load_config
        from sampan.config_edit import set_profile_flag
        from tests.helpers import TOML
        toml = set_profile_flag(TOML, "work", "disabled", True)
        toml += '\n[profiles.cx]\nagent = "codex"\nconfig_dir = "~/.codex"\ndisabled = true\n'
        self.cfg.path.write_text(toml)
        self.cfg = load_config(self.cfg.path, home=self.cfg.home, state_dir=self.cfg.state_dir)
        self.rollout(TID)
        self.registry([Row("w", "claude", "work", A, str(self.cwd)),
                       Row("cx", "codex", "cx", TID, str(self.cwd)),
                       Row("cx-old", "codex", "", TID, str(self.cwd))])
        skips = {c.row.tmux: c.skip for c in candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)}
        self.assertEqual(skips, {"w": "profile work 已停用（sampan profile enable work 後可接回）",
                                 "cx": "profile cx 已停用（sampan profile enable cx 後可接回）",
                                 "cx-old": "profile cx 已停用（sampan profile enable cx 後可接回）"})


class LastRunningTest(Base):
    SAVE = "2026-10-20T01:00:00+00:00"  # the last save (09:00 +08:00)

    def setup_abc(self):
        for sid, days in ((A, 0), (B, 0), (C, 3)):
            self.transcript(sid, days_ago=days)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd), seen_at=self.SAVE, server="111-1"),
                       Row("b", "claude", "alice", B, str(self.cwd), seen_at="2026-10-20T09:00:00+08:00", server="111-1"),
                       Row("c", "claude", "alice", C, str(self.cwd), seen_at="2026-10-17T01:00:00+00:00", server="111-1")])

    def picked(self):
        return {c.row.tmux: c.selected for c in candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)}

    def test_after_a_reboot_only_the_ones_running_at_the_last_save(self):
        self.setup_abc()
        self.server = False  # no tmux server at all
        self.assertEqual(self.picked(), {"a": True, "b": True, "c": False})
        self.server, self.server_id = True, "222-2"  # a new server (sampan opened one already)
        self.assertEqual(self.picked(), {"a": True, "b": True, "c": False})

    def test_same_server_keeps_the_recent_days_rule(self):
        self.setup_abc()
        self.server_id = "111-1"
        self.assertEqual(self.picked(), {"a": True, "b": True, "c": True})

    def test_no_save_on_record_keeps_the_recent_days_rule(self):
        for sid, days in ((A, 0), (C, 3)):
            self.transcript(sid, days_ago=days)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd), seen_at="junk", server="111-1"),
                       Row("c", "claude", "alice", C, str(self.cwd))])
        self.server = False
        self.assertEqual(self.picked(), {"a": True, "c": True})

    def test_header_says_which_rule(self):
        self.setup_abc()
        self.server = False
        self.restore(self.runner(), answers=("q",))
        from sampan.clock import fmt_local
        when = fmt_local(datetime(2026, 10, 20, 1, tzinfo=timezone.utc))
        self.assertIn(f"[x] = 預設勾選：關機前在跑的，最後存檔 {when}", self.text())

    def test_candidates_carry_the_rule_and_why_not_checked(self):
        self.setup_abc()
        self.server = False
        by = {c.row.tmux: c for c in candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)}
        self.assertTrue(by["a"].rule.startswith("關機前在跑的，最後存檔 "))
        self.assertEqual((by["a"].why, by["c"].why), ("", "最後一次存檔時它沒在跑，所以沒預設勾"))
        self.server, self.server_id = True, "111-1"
        self.transcript(C, days_ago=10)
        by = {c.row.tmux: c for c in candidates(self.cfg, self.runner(), _rows(self.cfg), NOW)}
        self.assertEqual((by["c"].rule, by["c"].why), ("7 天內有活動", "超過 7 天沒動，所以沒預設勾"))

    def test_nothing_checked_says_so_instead_of_cancelled(self):
        self.transcript(A, days_ago=10)
        self.registry([Row("old", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.assertEqual(self.restore(r, picker_fn=lambda cands: []), 0)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertIn("沒有勾選任何 session，沒有接回", self.text())
        self.assertNotIn("已取消", self.text())

    def test_last_running(self):
        from sampan.restore import last_running
        rows = [Row("a", "claude", "p", A, "/", seen_at="2026-10-20T01:00:00+00:00", server="s"),
                Row("b", "claude", "p", B, "/", seen_at="2026-10-20T09:00:00+08:00", server="s"),
                Row("c", "claude", "p", C, "/", seen_at="2026-10-19T01:00:00+00:00", server="s"),
                Row("d", "claude", "p", C, "/", seen_at="2026-10-21T01:00:00", server="s")]  # no zone: ignored
        names, when, server = last_running(rows)
        self.assertEqual((names, when, server), ({"a", "b"}, datetime(2026, 10, 20, 1, tzinfo=timezone.utc), "s"))
        self.assertEqual(last_running([Row("a", "claude", "p", A, "/")]), (None, None, ""))


def _rows(cfg):
    from sampan.registry import load_rows
    return load_rows(cfg.registry_path)


class RestoreTest(Base):
    def test_missing_transcript_skipped_not_new_conversation(self):
        self.transcript(A)
        self.rollout(TID)
        self.registry([Row("has", "claude", "alice", A, str(self.cwd)),
                       Row("lost", "claude", "alice", B, str(self.cwd)),
                       Row("cx-lost", "codex", "", C, str(self.cwd)),
                       Row("cx-has", "codex", "", TID, str(self.cwd))])
        self.restore(self.runner(), select_all=True)
        lines = [k[1] for k in self.keys() if len(k) > 1 and k[1] not in ("Enter", "C-u")]
        self.assertEqual(len(lines), 2)
        for line in lines:
            if "claude" in line:
                self.assertIn(f"--resume {A}", line)
            else:
                self.assertIn(f"codex resume {TID}", line)
        self.assertRegex(self.text(), r"lost.*找不到逐字稿")
        self.assertRegex(self.text(), r"cx-lost.*找不到 rollout")

    def test_already_running_elsewhere_skipped(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("other", "%9", 100, "claude", "/c")]
        self.procs = [ps_line(100, 1, "-zsh", "-zsh"), ps_line(200, 100, "claude", "claude")]
        write_session(self.cfg, "alice", 200, sid=A, tmux="other:@1.%9")
        r = self.runner()
        self.restore(r, select_all=True)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertEqual(self.keys(), [])
        self.assertRegex(self.text(), r"x.*已在 other 執行")

    def test_old_pid_still_alive_skipped(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), pid=4242)])
        probed = []
        r = self.runner()
        self.restore(r, select_all=True, alive=lambda pid, sig: probed.append((pid, sig)))
        self.assertIn((4242, 0), probed)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertEqual(self.keys(), [])
        self.assertIn("4242", self.text())

    def test_old_pid_seen_as_agent_in_ps_skipped(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), pid=4242)])
        self.procs = [ps_line(1, 0, "launchd", "launchd"), ps_line(4242, 1, "claude", "claude")]
        r = self.runner()
        self.restore(r, select_all=True, alive=lambda pid, sig: None)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertIn("pid 4242", self.text())

    def test_reused_pid_of_unrelated_process_does_not_block(self):
        # pid reused by another process (common after a reboot): os.kill says it is alive, but in ps it is not an agent
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), pid=4242)])
        self.procs = [ps_line(1, 0, "launchd", "launchd"), ps_line(4242, 1, "zsh", "-zsh")]
        r = self.runner()
        self.restore(r, select_all=True, alive=lambda pid, sig: None)
        self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1)

    def test_rows_sharing_an_id_launch_once(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd)), Row("y", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.restore(r, select_all=True)
        self.assertEqual([c["args"][-3] for c in r.called(["tmux", "-u", "new-session"])], ["x"])
        self.assertEqual(len(self.keys()), 1)
        self.assertRegex(self.text(), r"y.*本次已在 x 接回")

    def test_duplicate_picker_names_launch_once(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.restore(r, picker_fn=lambda cands: ["x", "x"])
        self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1)
        self.assertEqual(len(self.keys()), 1)
        self.assertEqual(self.sleeps(), [])

    def test_interval_comes_before_the_fresh_check(self):
        self.transcript(A)
        self.transcript(B)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd)), Row("b", "claude", "alice", B, str(self.cwd))])
        r = self.runner()
        orig = self.sleep

        def sleep_then_b_starts_elsewhere(s):
            orig(s)
            if s == 3:  # the user opened b's conversation elsewhere while waiting
                self.panes = [pane_line("other", "%9", 100, "claude", "/c")]
                self.procs = [ps_line(100, 1, "-zsh", "-zsh"), ps_line(200, 100, "claude", "claude")]
                write_session(self.cfg, "alice", 200, sid=B, tmux="other:@1.%9")
        self.sleep = sleep_then_b_starts_elsewhere
        self.restore(r)
        self.assertEqual([c["args"][-3] for c in r.called(["tmux", "-u", "new-session"])], ["a"])
        self.assertRegex(self.text(), r"b.*已在 other 執行")

    def test_old_pid_of_another_user_is_not_ours(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), pid=4242)])

        def other_user(pid, sig):
            raise PermissionError(pid)
        r = self.runner()
        self.restore(r, select_all=True, alive=other_user)
        self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1)

    def test_restore_without_tmux_server_creates_sessions(self):
        # Review Focus 5: tmux server isn't up yet after a reboot
        self.server = False
        self.transcript(A)
        self.transcript(B, profile="work")
        self.registry([Row("003-帳務", "claude", "work", B, str(self.cwd)), Row("a", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.restore(r)
        made = [c["args"][-4:] for c in r.called(["tmux", "-u", "new-session"])]
        self.assertEqual(made, [["-s", "003-帳務", "-c", str(self.cwd)], ["-s", "a", "-c", str(self.cwd)]])
        self.assertEqual(self.keys()[0],
                         ["%50", f"env CLAUDE_CONFIG_DIR={self.cfg.profiles['work'].config_dir} claude --resume {B} --name '003-帳務'", "Enter"])

    def test_reuses_shell_pane_of_existing_session(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("x", "%7", 100, "zsh", "/Users/u")]
        self.procs = [ps_line(100, 1, "-zsh", "-zsh")]
        r = self.runner()
        self.restore(r)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertEqual(self.keys(), [["%7", "C-u"], ["%7", f"cd {self.cwd} && env -u CLAUDE_CONFIG_DIR claude --resume {A} --name x", "Enter"]])

    def test_restore_stamps_the_row_id_on_new_and_existing_sessions(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), id="x-id")])
        r = self.runner()
        self.restore(r)  # no tmux session yet: created
        self.assertEqual([c["args"][3:] for c in r.called(["tmux", "-u", "set-option"])], [["-t", "=x", "@sampan_id", "x-id"]])
        self.panes = [pane_line("x", "%7", 100, "zsh", "/Users/u")]
        self.procs = [ps_line(100, 1, "-zsh", "-zsh")]
        r = self.runner()
        self.restore(r)  # a shell pane reused
        self.assertEqual([c["args"][3:] for c in r.called(["tmux", "-u", "set-option"])], [["-t", "=x", "@sampan_id", "x-id"]])

    def test_session_without_shell_pane_skipped(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("x", "%7", 100, "vim", "/c")]
        self.procs = [ps_line(100, 1, "vim", "vim")]
        r = self.runner()
        self.assertEqual(self.restore(r, select_all=True), 1)
        self.assertEqual(self.keys(), [])
        self.assertIn("沒有 shell pane", self.text())

    def test_codex_enter_sent_separately(self):
        self.rollout(TID)
        self.registry([Row("cx", "codex", "", TID, str(self.cwd))])
        self.restore(self.runner())
        self.assertEqual(self.events[:3], [("keys", ["%50", f"codex resume {TID}"]), ("sleep", 1), ("keys", ["%50", "Enter"])])

    def test_confirmed_resume_is_reported(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])

        def started(keys):
            if len(keys) > 1 and "claude --resume" in keys[1]:
                self.panes = [pane_line("x", "%50", 100, "claude", str(self.cwd))]
                self.procs = [ps_line(100, 1, "-zsh", "-zsh"), ps_line(200, 100, "claude", f"claude --resume {A}")]
                write_session(self.cfg, "alice", 200, sid=A, cwd=str(self.cwd), tmux="x:@1.%50")
        self.on_send = started
        self.assertEqual(self.restore(self.runner(), timeout=10), 0)
        self.assertIn("接回 1", self.text())
        self.assertNotIn(("sleep", 1), self.events)  # seen on the first check

    def test_trust_prompt_not_pressed(self):
        from tests.test_screens import CLAUDE_TRUST as CL_NOW
        codex = (FIXTURES / "codex_trust.txt").read_text()
        # the older footer-less Claude screen and the current one (2.1.287); each agent's own screen
        for claude in (CLAUDE_TRUST, CL_NOW.format(path="/Users/u/proj")):
            with self.subTest(screen=claude[:20]):
                self.setUp()
                self.two_rows()
                self.assertEqual(self.restore(self.per_pane({"%50": claude, "%51": codex}), timeout=10), 1)
                sent = [k[1:] for k in self.keys()]
                self.assertEqual(sent, [[f"env -u CLAUDE_CONFIG_DIR claude --resume {A} --name cl", "Enter"],
                                        [f"codex resume {TID}"], ["Enter"]])
                self.assertIn("停在信任提示 2", self.text())
                self.assertIn("請到視窗確認", self.text())

    def test_trust_text_in_scrollback_is_not_a_prompt_without_relay(self):
        from tests.test_screens import COMPOSER
        self.two_rows()
        stale = {"%50": CLAUDE_TRUST + COMPOSER, "%51": (FIXTURES / "codex_trust.txt").read_text() + COMPOSER}
        self.assertEqual(self.restore(self.per_pane(stale), timeout=2), 1)
        self.assertIn("停在信任提示 0", self.text())
        self.assertIn("未確認 2", self.text())

    def test_other_menu_is_not_called_a_trust_prompt(self):
        from tests.test_prompts import CODEX_UPDATE
        self.two_rows()
        self.assertEqual(self.restore(self.per_pane({"%50": "", "%51": CODEX_UPDATE}), timeout=2), 1)
        self.assertIn("停在信任提示 0", self.text())

    def test_not_live_in_time_reported_without_pressing(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.screen = "Update available! Press enter to continue\n"
        self.assertEqual(self.restore(self.runner(), timeout=10), 1)
        self.assertEqual(len(self.keys()), 1)
        self.assertEqual(self.sleeps(), [1] * 10)
        self.assertIn("停在提示或尚未接回，請到視窗確認", self.text())

    def two_rows(self):
        self.transcript(A)
        self.rollout(TID)
        self.registry([Row("cl", "claude", "alice", A, str(self.cwd)), Row("cx", "codex", "", TID, str(self.cwd))])

    def per_pane(self, screens):
        """capture-pane answers per pane id (%50 = cl, %51 = cx)."""
        r = self.runner()
        r.on(["tmux", "-u", "capture-pane"], lambda a: cp(out=screens.get(a[a.index("-t") + 1], "")))
        return r

    def test_prompts_are_relayed_and_skipped_ones_listed(self):
        from sampan.prompts import SKIP
        from tests.test_prompts import CLAUDE_TRUST as CL
        from tests.test_prompts import CODEX_UPDATE
        self.two_rows()
        screens = {"%50": CL, "%51": CODEX_UPDATE}

        def on_send(keys):
            if keys == ["%51", "2"]:
                screens["%51"] = ""
        self.on_send = on_send
        asked = []
        rc = self.restore(self.per_pane(screens), timeout=3,
                          on_prompt=lambda n, a, p: asked.append(n) or (SKIP if n == "cl" else 1))
        self.assertEqual(rc, 1)
        self.assertEqual(asked, ["cl", "cx"])  # cl was set to "ignore for now": not asked again
        self.assertEqual(self.keys()[-1], ["%51", "2"])
        self.assertIn("停在提示 1", self.text())
        self.assertIn("  ⚠ cl 停在提示，進去處理", self.msgs)
        self.assertIn("  ⚠ cx：停在提示或尚未接回，請到視窗確認", self.msgs)  # answered but not resumed

    def test_attach_stops_watching_the_others(self):
        from sampan.prompts import ATTACH
        from tests.test_prompts import CLAUDE_TRUST as CL
        from tests.test_prompts import CODEX_UPDATE
        self.two_rows()
        asked = []
        rc = self.restore(self.per_pane({"%50": CL, "%51": CODEX_UPDATE}), timeout=3,
                          on_prompt=lambda n, a, p: asked.append(n) or ATTACH)
        self.assertEqual(rc, 1)
        self.assertEqual(asked, ["cl"])
        self.assertEqual(len(self.keys()), 3)  # only the two launch commands (codex's Enter is sent separately)
        self.assertIn("進去 cl；其他 session 已送出接回指令，不再等待", self.text())
        self.assertIn("  ⚠ cl 停在提示，進去處理", self.msgs)

    def test_trust_text_in_scrollback_is_not_a_prompt_with_relay(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.screen = CLAUDE_TRUST + "\n> hi\n\n  ? for shortcuts\n"
        asked = []
        self.restore(self.runner(), timeout=2, on_prompt=lambda *a: asked.append(a) or 0)
        self.assertEqual(asked, [])
        self.assertNotIn("停在信任提示 1", self.text())

    def test_cancel_does_nothing(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.assertEqual(self.restore(r, answers=["q"]), 0)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]) + r.called(["tmux", "-u", "send-keys"]), [])
        self.assertIn("已取消", self.text())
        r = self.runner()
        self.restore(r, picker_fn=lambda cands: None)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]) + r.called(["tmux", "-u", "send-keys"]), [])

    def test_y_or_yes_accepts_the_defaults(self):
        for answer in ("y", "YES", " Yes "):
            self.transcript(A)
            self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
            self.events.clear()
            r = self.runner()
            self.server = False
            self.restore(r, answers=[answer])
            self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1, answer)

    def test_eof_and_ctrl_c_at_prompt_cancel(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        for exc in (EOFError, KeyboardInterrupt):
            r = self.runner()

            def boom(_p, exc=exc):
                raise exc
            rc = cmd_restore(self.cfg, r, self.msgs.append, boom, sleep=self.sleep, now_fn=lambda: NOW,
                             timeout=0, alive=dead)
            self.assertEqual(rc, 0)
            self.assertEqual(r.called(["tmux", "-u", "new-session"]) + r.called(["tmux", "-u", "send-keys"]), [])
        self.assertIn("已取消", self.text())

    def test_numbers_change_selection(self):
        self.transcript(A, days_ago=1)
        self.transcript(B, days_ago=30)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd)), Row("b", "claude", "alice", B, str(self.cwd))])
        r = self.runner()
        self.restore(r, answers=["2"])
        self.assertEqual([c["args"][-3] for c in r.called(["tmux", "-u", "new-session"])], ["b"])

    def test_picker_result_is_used(self):
        self.transcript(A)
        self.transcript(B)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd)), Row("b", "claude", "alice", B, str(self.cwd))])
        seen = []
        r = self.runner()
        self.restore(r, picker_fn=lambda cands: seen.extend(c.row.tmux for c in cands) or ["b"])
        self.assertEqual(seen, ["a", "b"])
        self.assertEqual([c["args"][-3] for c in r.called(["tmux", "-u", "new-session"])], ["b"])

    def test_no_confirm_skips_question_and_reports_opened(self):
        self.transcript(B)
        self.registry([Row("b", "claude", "alice", B, str(self.cwd))])
        asked, opened = [], []
        r = self.runner()
        cmd_restore(self.cfg, r, self.msgs.append, lambda p: asked.append(p) or "", names=("b",), confirm=False,
                    opened=opened, sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead)
        self.assertEqual(asked, [])
        self.assertEqual(opened, ["b"])

    def test_reattach_is_logged_and_a_dry_run_is_not(self):
        from tests.test_session_run import action_lines
        self.transcript(B)
        self.registry([Row("b", "claude", "alice", B, str(self.cwd))])
        cmd_restore(self.cfg, self.runner(), self.msgs.append, lambda p: "", names=("b",), dry_run=True,
                    sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead)
        self.assertEqual(action_lines(self.cfg), [])
        cmd_restore(self.cfg, self.runner(), self.msgs.append, lambda p: "", names=("b",), confirm=False,
                    sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead)
        lines = action_lines(self.cfg)
        self.assertTrue(lines and all("[接回]" in x for x in lines), lines)
        self.assertIn("[接回] 接回：b", lines[0])

    def test_no_wait_sends_resume_and_returns_without_watching(self):
        self.transcript(B)
        self.registry([Row("b", "claude", "alice", B, str(self.cwd))])
        opened, slept = [], []
        r = self.runner()
        rc = cmd_restore(self.cfg, r, self.msgs.append, lambda p: "", names=("b",), confirm=False, opened=opened,
                         sleep=slept.append, now_fn=lambda: NOW, timeout=10, alive=dead, wait=False)
        self.assertEqual(rc, 0)
        self.assertEqual(opened, ["b"])
        self.assertEqual(r.called(["tmux", "-u", "capture-pane"]), [])
        self.assertTrue(any("已送出接回指令 1" in m for m in self.msgs))

    def test_names_limit_rows_but_still_confirm(self):
        self.transcript(A)
        self.transcript(B, days_ago=30)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd)), Row("b", "claude", "alice", B, str(self.cwd))])
        asked = []
        r = self.runner()
        cmd_restore(self.cfg, r, self.msgs.append, lambda p: asked.append(p) or "", names=("b", "nope"),
                    sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead)
        self.assertEqual(len(asked), 1)
        self.assertEqual([c["args"][-3] for c in r.called(["tmux", "-u", "new-session"])], ["b"])
        self.assertIn("❌ 找不到 session：nope（登記表沒有）", self.text())

    def test_only_unknown_names_is_rc2(self):
        self.registry([Row("a", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.assertEqual(self.restore(r, names=("nope",)), 2)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertEqual(self.text(), "❌ 找不到 session：nope（登記表沒有）")

    def test_interval_between_launches(self):
        for sid in (A, B, C):
            self.transcript(sid)
        self.registry([Row(n, "claude", "alice", sid, str(self.cwd)) for n, sid in (("a", A), ("b", B), ("c", C))])
        self.restore(self.runner())
        self.assertEqual(self.sleeps(), [3, 3])

    def test_dry_run_sends_nothing(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.assertEqual(self.restore(r, dry_run=True), 0)
        self.assertEqual(r.called(["tmux", "-u", "new-session"]) + r.called(["tmux", "-u", "send-keys"]), [])
        self.assertIn("[dry-run]", self.text())

    def test_does_not_ask_when_nothing_can_be_restored(self):
        self.registry([Row("lost", "claude", "alice", B, str(self.cwd))])
        asked = []
        r = self.runner()
        rc = cmd_restore(self.cfg, r, self.msgs.append, lambda p: asked.append(p) or "",
                         sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead)
        self.assertEqual((rc, asked, self.keys()), (1, [], []))
        self.assertRegex(self.text(), r"跳過 1")

    def test_nothing_to_restore(self):
        self.registry([])
        self.assertEqual(self.restore(self.runner()), 0)
        self.assertIn("沒有要接回", self.text())

    def test_restore_named_retired_row_says_activate_first(self):
        self.registry([Row("old", "claude", "alice", B, str(self.cwd), "retired")])
        r = self.runner()
        self.assertEqual(self.restore(r, names=["old"]), 0)
        self.assertIn("old 是 retired（已停止）；先 sampan activate old", self.msgs)
        self.assertNotIn("沒有要接回", self.text())
        self.assertEqual(self.keys(), [])
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])

    def test_restore_mixed_names_reports_retired_and_restores_the_rest(self):
        self.transcript(A)
        self.registry([Row("old", "claude", "alice", B, str(self.cwd), "retired"),
                       Row("live", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.restore(r, names=["old", "live"], select_all=True)
        self.assertIn("old 是 retired（已停止）；先 sampan activate old", self.msgs)
        self.assertTrue(any(f"--resume {A}" in str(k) for k in self.keys()))
        self.assertFalse(any(f"--resume {B}" in str(k) for k in self.keys()))

    def test_restore_names_nothing_keeps_old_message_with_retired_rows(self):
        self.registry([Row("old", "claude", "alice", B, str(self.cwd), "retired")])
        self.assertEqual(self.restore(self.runner()), 0)
        self.assertIn("沒有要接回", self.text())

    def test_corrupt_registry(self):
        self.cfg.registry_path.parent.mkdir(parents=True)
        self.cfg.registry_path.write_text("{")
        self.assertEqual(self.restore(self.runner()), 2)


class StepsFixture(Base):
    """Panes where a sent claude resume command brings the conversation up; steps.launch / steps.rc_step recorded."""

    def setUp(self):
        super().setUp()
        self.order = []
        self.up = {}  # session name → (pane, claude pid) once its resume command is sent
        self.on_send = self.come_up

    def rc_on(self, on=True):
        (self.cfg.profiles["alice"].config_dir / "settings.json").write_text(
            '{"remoteControlAtStartup": %s}' % ("true" if on else "false"))

    up_only = None  # names whose conversation comes up (None = all)

    def come_up(self, keys):
        """A claude resume command sent to a pane brings the conversation up there."""
        if len(keys) < 2 or "claude --resume" not in keys[1]:
            return
        sid = keys[1].split("--resume ")[1].split()[0]
        name = next(r.tmux for r in _rows(self.cfg) if r.session_id == sid)
        if self.up_only is not None and name not in self.up_only:
            return
        pid = 200 + len(self.up)
        self.up[name] = keys[0]
        self.panes.append(pane_line(name, keys[0], 100 + len(self.up), "claude", str(self.cwd)))
        self.procs += [ps_line(100 + len(self.up), 1, "-zsh", "-zsh"), ps_line(pid, 100 + len(self.up), "claude", "claude")]
        write_session(self.cfg, "alice", pid, sid=sid, cwd=str(self.cwd), tmux=f"{name}:@1.{keys[0]}")

    def recorded(self):
        from unittest import mock

        from sampan import steps
        launch = steps.launch

        def rec_launch(cfg, tmux, target, row, **kw):
            self.order.append(("launch", row.tmux))
            return launch(cfg, tmux, target, row, **kw)

        def rec_rc(cfg, tmux, row, pane, out, **kw):
            self.order.append(("rc", row.tmux, pane, len(self.msgs)))
        return mock.patch.multiple(steps, launch=rec_launch, rc_step=rec_rc)


class StepsTest(StepsFixture):
    """Every reattach goes through steps.launch, and a confirmed one ends with steps.rc_step."""

    def test_restore_calls_rc_step_after_resumed(self):
        self.transcript(A)
        self.transcript(B)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd)), Row("b", "claude", "alice", B, str(self.cwd))])
        self.up_only = {"a"}
        with self.recorded():
            rc = self.restore(self.runner(), select_all=True, timeout=2)
        self.assertEqual(rc, 1)  # b never came up
        self.assertEqual([o[:3] for o in self.order], [("launch", "a"), ("launch", "b"), ("rc", "a", self.up["a"])])
        # the reset runs after the summary and the per-session lines
        at = self.order[2][3]
        self.assertTrue(any(m.startswith("sampan restore：接回 1") for m in self.msgs[:at]))
        self.assertIn("  ✔ a", self.msgs[:at])

    def test_restore_launch_line_uses_the_alias(self):
        self.transcript(A)
        self.rc_on()
        self.registry([Row("a", "claude", "alice", A, str(self.cwd), alias="讀書 PM")])
        self.up_only = set()
        self.restore(self.runner(), select_all=True)
        self.assertIn("--name '讀書 PM' --remote-control '讀書 PM'", self.keys()[0][1])
        self.restore(self.runner(), select_all=True, dry_run=True)
        self.assertIn("--name '讀書 PM' --remote-control '讀書 PM'", self.text())

    def test_restore_no_wait_still_resets_rc_when_wanted(self):
        self.transcript(A)
        self.rc_on()
        self.registry([Row("a", "claude", "alice", A, str(self.cwd))])
        opened = []
        with self.recorded():
            rc = self.restore(self.runner(), names=("a",), confirm=False, opened=opened, wait=False, timeout=5)
        self.assertEqual(rc, 0)
        self.assertEqual(opened, ["a"])
        self.assertEqual([o[:2] for o in self.order], [("launch", "a"), ("rc", "a")])
        self.assertNotIn("已送出接回指令", self.text())
        self.assertIn("  ✔ a", self.msgs)

    def test_restore_no_wait_off_profile_returns_immediately(self):
        self.transcript(A)
        self.rc_on(False)
        self.registry([Row("a", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        with self.recorded():
            rc = self.restore(r, names=("a",), confirm=False, wait=False, timeout=5)
        self.assertEqual(rc, 0)
        self.assertEqual(self.order, [("launch", "a")])
        self.assertEqual(r.called(["tmux", "-u", "capture-pane"]), [])
        self.assertTrue(any("已送出接回指令 1" in m for m in self.msgs))

    def test_rc_failure_is_reported_not_fatal(self):
        self.transcript(A)
        self.rc_on()
        self.registry([Row("a", "claude", "alice", A, str(self.cwd))])
        self.screen = "nothing like Remote Control here\n"
        rc = self.restore(self.runner(), select_all=True, timeout=2)
        self.assertEqual(rc, 0)
        t = self.text()
        self.assertIn("  ⚠ a：RC 校正沒做：沒看到 Remote Control 連上；之後按 S 重開（或 sampan restart a）會再校正", self.msgs)
        self.assertLess(t.index("RC 校正中"), t.index("RC 校正沒做"))
        self.assertLess(t.index("  ✔ a"), t.index("RC 校正沒做"))


class IsolationTest(unittest.TestCase):
    def test_save_module_does_not_import_restore(self):
        code = "import sys, sampan.save, sampan.cli; print('sampan.restore' in sys.modules)"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
        self.assertEqual(r.stdout.strip(), "False", r.stderr)


class NoTerminalTest(Base):
    def setUp(self):
        super().setUp()
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd)), Row("y", "claude", "alice", B, str(self.cwd))])

    def test_names_without_a_terminal_reattach_without_asking(self):
        asked = []
        r = self.runner()
        rc = cmd_restore(self.cfg, r, self.msgs.append, lambda p: asked.append(p) or (_ for _ in ()).throw(EOFError),
                         names=("x",), sleep=self.sleep, now_fn=lambda: NOW, timeout=0, alive=dead,
                         interactive=False)
        self.assertEqual(asked, [])
        self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1)
        self.assertNotIn("已取消", self.text())
        self.assertIn("接回：x", self.text())
        self.assertNotEqual(rc, 2)  # 1 here: the fake agent never shows it is back within timeout=0

    def test_no_names_without_a_terminal_is_an_error(self):
        for kw in ({}, {"select_all": True}):
            self.msgs.clear()
            r = self.runner()
            self.assertEqual(self.restore(r, interactive=False, **kw), 2)
            self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
            self.assertEqual(self.text(), "❌ 沒有終端機可以確認；指定名稱（sampan restore <名稱…>）或用 sampan restart <名稱…>")

    def test_dry_run_without_a_terminal_still_lists(self):
        self.assertEqual(self.restore(self.runner(), interactive=False, dry_run=True), 0)
        self.assertIn("可接回的 session", self.text())


class CliTest(unittest.TestCase):
    def test_start_is_renamed(self):
        from sampan.cli import main
        tmp = Path(tempfile.mkdtemp())
        make_env(tmp)
        msgs = []
        env = {"SAMPAN_CONFIG": str(tmp / "config.toml"), "SAMPAN_STATE_DIR": str(tmp / "state")}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            from unittest import mock
            with mock.patch("sampan.cli.out", msgs.append):
                self.assertEqual(main(["start", "--profile", "x"]), 2)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertIn("已改名為 sampan restore", "\n".join(msgs))



class StartOneTest(Base):
    """restore.start_one: what `send --restore` uses: the launch line only, no waiting and no Remote Control reset."""

    def start(self, r, name="x", **kw):
        kw.setdefault("alive", dead)
        return start_one(self.cfg, r, name, sleep=self.sleep, out=self.msgs.append, **kw)

    def test_it_sends_the_launch_line_for_the_recorded_conversation_and_returns_without_waiting(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        r = self.runner()
        self.assertIsNone(self.start(r))
        self.assertEqual(len(r.called(["tmux", "-u", "new-session"])), 1)
        lines = [k[1] for k in self.keys() if len(k) > 1 and k[1] != "Enter"]
        self.assertEqual(len(lines), 1)
        self.assertIn(f"--resume {A}", lines[0])
        self.assertFalse(any("remote-control" in " ".join(k) for k in self.keys()))
        self.assertIn("接回：x", self.text())

    def test_the_reasons_it_cannot(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd)),
                       Row("gone", "claude", "alice", B, str(self.cwd)),
                       Row("old", "claude", "alice", A, str(self.cwd), state="retired")])
        r = self.runner()
        gone = self.start(r, "gone")
        self.assertIn("找不到逐字稿", gone)
        for needle in ("cleanupPeriodDays", "預設 30 天", "sampan doctor", "sampan new <名稱>", "sampan retire <名稱>"):
            self.assertIn(needle, gone)  # what may have happened and what to do next
        self.assertIn("sampan activate old", self.start(r, "old"))
        self.assertIn("登記表沒有", self.start(r, "nope"))
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        self.assertEqual(self.keys(), [])

    def test_the_row_is_found_by_id_so_a_rename_does_not_matter_and_a_reused_name_is_never_launched(self):
        self.transcript(A)
        self.transcript(B)
        self.registry([Row("renamed", "claude", "alice", A, str(self.cwd), id="id-a"),
                       Row("old-name", "claude", "alice", B, str(self.cwd), id="id-b")])
        r = self.runner()
        self.assertIsNone(self.start(r, "old-name", target_id="id-a"))  # the sender addressed id-a, once "old-name"
        lines = [k[1] for k in self.keys() if len(k) > 1 and k[1] != "Enter"]
        self.assertEqual(len(lines), 1)
        self.assertIn(f"--resume {A}", lines[0])
        self.assertIn("登記表沒有", self.start(self.runner(), "x", target_id="id-gone"))

    def test_profile_changes_the_row_moves_the_transcript_and_launches_under_it(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd), id="id-x")])
        r = self.runner()
        self.assertIsNone(self.start(r, "x", target_id="id-x", profile="work"))
        from sampan.registry import load_rows
        self.assertEqual(load_rows(self.cfg.registry_path)[0].profile, "work")
        self.assertTrue(list((self.cfg.profiles["work"].projects_dir).rglob(f"{A}.jsonl")))
        self.assertFalse(list((self.cfg.profiles["alice"].projects_dir).rglob(f"{A}.jsonl")))
        lines = [k[1] for k in self.keys() if len(k) > 1 and k[1] != "Enter"]
        self.assertEqual(len(lines), 1)
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.cfg.profiles['work'].config_dir}", lines[0])
        self.assertIn(f"--resume {A}", lines[0])
        self.assertIn("登記表改成 work", self.text())

    def test_a_profile_that_cannot_be_switched_to_starts_nothing_and_changes_nothing(self):
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])  # no transcript at all
        r = self.runner()
        why = self.start(r, "x", profile="work")
        self.assertIn("找不到", why)
        self.assertEqual(self.keys(), [])
        self.assertEqual(r.called(["tmux", "-u", "new-session"]), [])
        from sampan.registry import load_rows
        self.assertEqual(load_rows(self.cfg.registry_path)[0].profile, "alice")

    def test_a_row_on_a_profile_missing_from_the_config_is_refused_plainly(self):
        self.registry([Row("x", "claude", "gone-profile", A, str(self.cwd))])
        why = self.start(self.runner(), "x", profile="work")
        self.assertEqual(why, "profile gone-profile 不在設定檔，不換")
        self.assertEqual(self.keys(), [])

    def test_an_agent_that_started_meanwhile_on_the_old_profile_is_reported_not_switched(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("x", "%7", 4242, "claude", str(self.cwd))]
        self.procs = [ps_line(4242, 1, "claude", "claude")]
        why = self.start(self.runner(), "x", profile="work")
        self.assertIn("已在執行（alice），沒換成 work", why)
        self.assertEqual(self.keys(), [])

    def test_the_switch_is_not_done_when_the_session_starts_between_the_looks(self):
        # rehome_stopped looks once before the lock and once inside it: a session that appears in between stops it
        from sampan import session_run
        from sampan.registry import load_rows
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        row = load_rows(self.cfg.registry_path)[0]
        calls = []
        from sampan.restore import _observe as real

        def appears(cfg, run):
            calls.append(1)
            live = real(cfg, run)
            if len(calls) > 1:
                live.running.add("x")
            return live
        out = []
        with mock.patch("sampan.restore._observe", appears):
            rc = session_run.rehome_stopped(self.cfg, self.runner(), out.append, "x", row, "work")
        self.assertEqual(rc, 1)
        self.assertIn("剛剛有人把它開起來了", "\n".join(out))
        self.assertEqual(load_rows(self.cfg.registry_path)[0].profile, "alice")
        self.assertTrue(list(self.cfg.profiles["alice"].projects_dir.rglob(f"{A}.jsonl")))

    def test_the_same_profile_is_a_plain_reattach(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.assertIsNone(self.start(self.runner(), "x", profile="alice"))
        self.assertNotIn("登記表改成", self.text())

    def test_an_agent_that_already_runs_is_not_started_twice(self):
        self.transcript(A)
        self.registry([Row("x", "claude", "alice", A, str(self.cwd))])
        self.panes = [pane_line("x", "%7", 4242, "claude", str(self.cwd))]
        self.procs = [ps_line(4242, 1, "claude", "claude")]
        r = self.runner()
        self.assertIsNone(self.start(r))
        self.assertEqual(self.keys(), [])


if __name__ == "__main__":
    unittest.main()


class BackTest(unittest.TestCase):
    """Whether a launched row counts as reattached (restore._back)."""

    TID = "01a18aa0-2b91-75d1-a9a3-3fbba66641a9"

    def la(self, sid=None, status="idle", pid=7, agent="codex"):
        from sampan.observe import LiveAgent
        return LiveAgent(agent, pid, "codex", sid, "/w", status, "%1")

    def procs(self, args):
        from sampan.procs import Proc
        return {7: Proc(7, 1, "S", "codex", args)}

    def row(self, agent="codex"):
        return Row("r", agent, "codex" if agent == "codex" else "alice", self.TID, "/w")

    def test_known_thread_matches(self):
        from sampan.restore import _back
        self.assertTrue(_back(self.la(self.TID), self.row(), {}))

    def test_codex_resumed_without_a_turn_counts_by_its_resume_argument(self):
        # Codex 0.166 resumed from the daemon: no rollout in lsof, nothing new in the threads table yet
        from sampan.restore import _back
        args = f"/opt/codex/bin/codex resume {self.TID}"
        self.assertTrue(_back(self.la(), self.row(), self.procs(args)))

    def test_codex_at_a_prompt_does_not_count(self):
        from sampan.restore import _back
        args = f"/opt/codex/bin/codex resume {self.TID}"
        self.assertFalse(_back(self.la(status="unknown"), self.row(), self.procs(args)))  # e.g. its update menu

    def test_codex_resuming_another_thread_does_not_count(self):
        from sampan.restore import _back
        args = "/opt/codex/bin/codex resume 11111111-2222-3333-4444-555555555555"
        self.assertFalse(_back(self.la(), self.row(), self.procs(args)))

    def test_claude_needs_its_session_id(self):
        from sampan.restore import _back
        args = f"claude --resume {self.TID}"
        self.assertFalse(_back(self.la(agent="claude"), self.row("claude"), self.procs(args)))
