import signal
import tempfile
import unittest
from pathlib import Path

from sampan.session_run import (
    BG_BLIND,
    BG_BLIND_LATE,
    BG_DRY,
    BG_DRY_BLIND,
    BG_MAYBE,
    BG_MAYBE_LATE,
    BG_OPEN,
    BG_STAYED,
    _stay_out,
    background_dialog,
    background_maybe,
    cmd_stop,
)
from tests.fakes import FakeRunner, cp, pane_line, ps_line
from tests.helpers import make_env
from tests.test_claude_state import write_session

FIXTURES = Path(__file__).parent / "fixtures"
DIALOG = (FIXTURES / "claude_background_dialog.txt").read_text()
QUOTED = DIALOG + "\n" + (FIXTURES / "claude_empty_placeholder.ansi").read_text()  # the words in the conversation, above the prompt
DRAFT = (FIXTURES / "claude_draft.ansi").read_text()
AFTER_EXIT = DIALOG + "\n➜  proj git:(main)\n"  # the shell's screen once Claude has gone, its last reply quoting the question
STATUS_DIALOG = (FIXTURES / "claude_background_dialog_status.txt").read_text()  # a hint line and a two-row status line under it
EMPTY = (FIXTURES / "claude_empty_placeholder.ansi").read_text()


def tall(tasks):
    """The question with that many scheduled-task lines under its title."""
    lines = DIALOG.splitlines()
    i = next(n for n, ln in enumerate(lines) if "scheduled task" in ln)
    more = [f" scheduled task · every {n} minutes · do thing number {n}" for n in range(tasks)]
    return "\n".join(lines[:i] + more + lines[i + 1:]) + "\n"


A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"
NO_PROC = Path("/nonexistent-proc-root")
PANE_OF = {200: 100, 201: 101, 202: 102, 203: 103}


class StopTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.alive = {200, 201, 202}
        self.reparented = set()  # pid replaced by another process (tests re-verification before force)
        self.orphaned = set()  # still a claude, but no longer under its pane's shell
        self.exit_on_keys = True
        self.screens = {}
        self.die_after = None
        self.msgs, self.killed = [], []
        self.panes = [pane_line("a", "%1", 100, "claude", "/c"), pane_line("b", "%2", 101, "claude", "/c"),
                      pane_line("me", "%3", 102, "claude", "/c")]
        write_session(self.cfg, "alice", 200, sid=A, tmux="a:@1.%1", status="idle")
        write_session(self.cfg, "work", 201, sid=B, tmux="b:@2.%2", status="busy")
        write_session(self.cfg, "alice", 202, sid=C, tmux="me:@3.%3", status="idle")

    def ps(self, _args):
        if self.die_after is not None:  # the agent exits after that many more process listings
            if self.die_after == 0:
                self.alive.discard(200)
                self.die_after = None
            else:
                self.die_after -= 1
        lines = [ps_line(pp, 1, "-zsh", "-zsh") for pp in (100, 101, 102, 103)]
        for pid in sorted(self.alive):
            if pid in self.reparented:
                lines.append(ps_line(pid, 1, "node", "node other"))
            elif pid in self.orphaned:
                lines.append(ps_line(pid, 1, "claude", "claude"))
            else:
                lines.append(ps_line(pid, PANE_OF[pid], "claude", "claude"))
        return cp(out="\n".join(lines) + "\n")

    def screen_of(self, pane):
        """What capture-pane shows for a pane (a test sets self.screens[pane]; an empty input box is the default)."""
        return self.screens.get(pane, EMPTY)

    def runner(self):
        r = FakeRunner(strict=True)
        r.on(["tmux", "-u", "list-sessions"], lambda a: cp(out="srv\n") if "-F" in a else cp())
        r.on(["tmux", "-u", "set-option"], cp())
        r.on(["tmux", "-u", "list-panes"], lambda a: cp(out="\n".join(self.panes) + "\n"))
        r.on(["ps", "-A"], self.ps)
        r.on(["ps", "eww"], cp())  # no environment readable
        r.on(["tmux", "-u", "kill-session"], cp())
        r.on(["tmux", "-u", "capture-pane"], lambda a: cp(out=self.screen_of(a[a.index("-t") + 1])))

        def send_keys(args):
            if self.exit_on_keys and args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.alive.discard(200)
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        return r

    def stop(self, r, **kw):
        kw.setdefault("own_pane", "%3")
        return cmd_stop(self.cfg, r, self.msgs.append, sleep=lambda _: None, proc_root=NO_PROC,
                        kill=lambda pid, sig: self.killed.append((pid, sig)), **kw)

    def sent(self, r):
        return [c["args"][4:] for c in r.called(["tmux", "-u", "send-keys"])]

    def test_idle_gets_exit_busy_and_self_skipped(self):
        # Review Focus 5
        r = self.runner()
        rc = self.stop(r)
        self.assertEqual(self.sent(r), [["%1", "C-u"], ["%1", "/exit", "Enter"]])
        self.assertEqual(rc, 1)  # b is busy
        text = "\n".join(self.msgs)
        self.assertIn("b（busy）", text)
        self.assertIn("自己", text)
        self.assertTrue(self.cfg.registry_path.exists())  # save first

    def test_cmd_stop_fills_stopped_and_left(self):
        r = self.runner()
        stopped, left = [], []
        self.stop(r, stopped=stopped, left=left)
        self.assertEqual(stopped, ["a"])
        self.assertEqual(sorted(left), ["b", "me"])

    def killed_sessions(self, r):
        return [c["args"][3:] for c in r.called(["tmux", "-u", "kill-session"])]

    def test_exited_single_pane_session_is_closed(self):
        r = self.runner()
        self.stop(r, names=("a",))
        self.assertEqual(self.killed_sessions(r), [["-t", "=a"]])
        self.assertIn("tmux session 已關閉", "\n".join(self.msgs))

    def test_agent_as_pane_root_session_gone_counts_as_closed(self):
        # `tmux new-session -s a claude`: /exit ends the pane's own process and tmux closes the session itself
        self.panes[0] = pane_line("a", "%1", 200, "claude", "/c")
        r = self.runner()
        r.on(["ps", "-A"], lambda a: cp(out=self.ps(a).stdout.replace(ps_line(200, 100, "claude", "claude"),
                                                                      ps_line(200, 1, "claude", "claude"))))
        r.on(["tmux", "-u", "list-panes"],
             lambda a: cp(out="\n".join(p for p in self.panes if 200 in self.alive or not p.startswith("a\t")) + "\n"))
        self.stop(r, names=("a",))
        self.assertEqual(self.sent(r), [["%1", "C-u"], ["%1", "/exit", "Enter"]])
        self.assertEqual(self.killed_sessions(r), [])  # nothing left to kill
        text = "\n".join(self.msgs)
        self.assertIn("a：已結束，tmux session 已關閉", text)
        self.assertNotIn("保留 session", text)

    def test_saves_again_after_stopping_so_the_stopped_one_is_not_last_running(self):
        import itertools
        from unittest import mock

        from sampan.registry import load_rows
        from sampan.restore import last_running
        times = (f"2026-11-04T01:00:{n:02d}+00:00" for n in itertools.count())  # save.log stamps use it too
        with mock.patch("sampan.save.now_iso", lambda: next(times)):
            self.stop(self.runner(), names=("a",))
        names, _when, _server = last_running(load_rows(self.cfg.registry_path))
        self.assertEqual(names, {"b", "me"})

    def test_stopping_everything_leaves_them_as_the_last_running(self):
        # stop all, then reboot: the last save still has them running, so R pre-selects them (on purpose: they are
        # what ran before the shutdown); the second save finds no agent (or no server) and changes no seen_at
        from sampan.registry import load_rows
        from sampan.restore import last_running
        self.alive = {200}  # only a runs
        self.panes = self.panes[:1]
        self.stop(self.runner(), own_pane=None)
        names, _when, _server = last_running(load_rows(self.cfg.registry_path))
        self.assertEqual(names, {"a"})

    def stopped_and_warned(self):
        from sampan.registry import Row, write_rows
        self.panes.append(pane_line("empty", "%4", 103, "zsh", "/c"))  # registered, no agent: a warning
        write_rows(self.cfg.registry_path, [Row(f"gone{i}", "claude", "alice", f"dddddddd-0000-4000-8000-00000000000{i}", "/c")
                                             for i in range(7)]
                   + [Row("empty", "claude", "alice", B, "/c")], "t", self.cfg.history_dir)

    def test_save_before_stop_counts_the_stopped_ones_and_keeps_warnings(self):
        self.stopped_and_warned()
        self.stop(self.runner(), names=("a",))
        save = [m for m in self.msgs if m.startswith("存檔") or m.startswith("  ⚠") or m.startswith("  …")]
        self.assertEqual(save, ["存檔：已停止 7（-v 看清單）、警告 1", "  ⚠ empty：沒有 claude，沿用上次的對話 bbbbbbbb"])

    def test_verbose_lists_every_stopped_one(self):
        self.stopped_and_warned()
        self.stop(self.runner(), names=("a",), verbose=True)
        text = "\n".join(self.msgs)
        self.assertEqual(sum("：已停止（sampan restore 接回" in m for m in self.msgs), 7)
        self.assertIn("⚠ empty：沒有 claude", text)
        self.assertNotIn("-v 看清單", text)

    def test_nothing_to_say_says_nothing(self):
        self.stop(self.runner(), names=("a",))
        self.assertFalse(any(m.startswith("存檔") for m in self.msgs))

    def test_unknown_names_are_errors(self):
        r = self.runner()
        self.assertEqual(self.stop(r, names=("zz",)), 2)
        self.assertEqual(self.sent(r), [])
        self.assertIn("❌ 找不到 session：zz（tmux 裡沒有：沒在跑，或名稱打錯）", self.msgs)
        self.msgs.clear()
        self.stop(r, names=("a", "zz"))  # the known one is still stopped
        self.assertEqual(self.sent(r), [["%1", "C-u"], ["%1", "/exit", "Enter"]])
        self.assertIn("❌ 找不到 session：zz（tmux 裡沒有：沒在跑，或名稱打錯）", self.msgs)

    def test_closed_session_stays_in_registry_for_restore(self):
        # Regression: since v0.3.2 stop closes tmux, and the next save treated it as closed by the user and deleted that row
        from sampan.registry import load_rows, merge
        self.stop(self.runner(), names=("a",))
        rows = load_rows(self.cfg.registry_path)
        res = merge(rows, [], {"b", "me"}, "2026-10-21T00:00:00+08:00", "srv")
        self.assertIn("a", res.pending)
        self.assertIn("a", [r.tmux for r in res.rows])

    def test_progress_is_reported_while_waiting(self):
        self.exit_on_keys = False
        self.stop(self.runner(), names=("a",), timeout=10)
        text = "\n".join(self.msgs)
        self.assertIn("▶ a：已送出 /exit，等待結束…", text)
        self.assertIn("… 還在等 a（10／10 秒）", text)

    def test_finished_is_reported_as_it_happens(self):
        self.stop(self.runner(), names=("a",))
        self.assertIn("· a 已結束（2 秒）", "\n".join(self.msgs))

    def test_session_with_other_panes_is_kept(self):
        self.panes.append(pane_line("a", "%9", 109, "npm", "/c"))
        r = self.runner()
        self.stop(r, names=("a",))
        self.assertEqual(self.killed_sessions(r), [])
        self.assertIn("a：已結束；tmux 裡還有其他視窗或 pane，保留 session", "\n".join(self.msgs))

    def test_pane_opened_while_waiting_keeps_session(self):
        r = self.runner()

        def panes(_a):  # after /exit is sent, the user opened another pane in a
            extra = [] if 200 in self.alive else [pane_line("a", "%9", 109, "zsh", "/c")]
            return cp(out="\n".join(self.panes + extra) + "\n")
        r.on(["tmux", "-u", "list-panes"], panes)
        self.stop(r, names=("a",))
        self.assertEqual(self.killed_sessions(r), [])

    def test_keep_tmux_leaves_session(self):
        r = self.runner()
        self.stop(r, names=("a",), keep_tmux=True)
        self.assertEqual(self.killed_sessions(r), [])

    def test_timed_out_session_is_not_closed(self):
        self.exit_on_keys = False
        r = self.runner()
        self.stop(r, names=("a",), timeout=4)
        self.assertEqual(self.killed_sessions(r), [])

    def test_timeout_and_force(self):
        self.exit_on_keys = False
        self.assertEqual(self.stop(self.runner(), names=("a",), timeout=4), 1)
        self.assertEqual(self.killed, [])
        self.stop(self.runner(), names=("a",), timeout=4, force=True)
        self.assertEqual(self.killed, [(200, signal.SIGTERM)])

    def dialog_runner(self, closes=True):
        """/exit meets the background-work question; the key of its Stay option closes it (or, with closes=False, does not)."""
        self.exit_on_keys = False
        self.screens["%1"] = DIALOG
        r = self.runner()

        def send_keys(args):
            if args[-1] == "3" and closes:
                self.screens["%1"] = EMPTY
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        return r

    def test_the_background_work_question_is_answered_stay_and_the_stop_fails_at_once(self):
        r = self.dialog_runner()
        stopped, left, why, timed = [], [], {}, []
        rc = self.stop(r, names=("a",), timeout=90, stopped=stopped, left=left, why=why, timed=timed)
        self.assertEqual(rc, 1)
        keys = r.sent_keys()
        self.assertIn(["-t", "%1", "3"], keys)
        self.assertNotIn(["-t", "%1", "1"], keys)
        self.assertNotIn(["-t", "%1", "2"], keys)
        self.assertEqual((stopped, left, timed), ([], ["a"], []))  # not a timeout: no mark has to outlive it
        self.assertIn("Stay", why["a"])
        self.assertIn("預約還在", why["a"])
        self.assertFalse(any("還在等" in m or "秒內沒結束" in m for m in self.msgs))  # it did not wait the 90 s out
        self.assertEqual(self.killed, [])

    def test_a_question_that_a_key_does_not_close_is_left_alone_and_counted_as_open(self):
        r = self.dialog_runner(closes=False)
        left, why, timed = [], {}, []
        self.assertEqual(self.stop(r, names=("a",), left=left, why=why, timed=timed, force=True), 1)
        self.assertEqual((left, timed), (["a"], []))  # not a timeout: retire must not think SIGTERM went out
        self.assertIn("沒能選 Stay", why["a"])
        self.assertEqual(self.killed, [])  # nothing is killed under an open question, --force or not
        self.assertEqual(sum(k[-1] == "3" for k in r.sent_keys()), 1)  # one answer, not a stream of keys

    def test_a_question_whose_options_cannot_be_read_gets_no_key_no_exit_and_no_sigterm(self):
        self.exit_on_keys = False
        self.screens["%1"] = "Background work is running\n  1. Exit and stop tasks\n  2. Move to background and exit\n"
        r = self.runner()
        left, why, timed = [], {}, []
        rc = self.stop(r, names=("a",), left=left, why=why, timed=timed, force=True, timeout=4)
        self.assertEqual((rc, left, timed), (1, ["a"], []))
        self.assertEqual(why["a"], BG_MAYBE)
        self.assertEqual(r.sent_keys(), [])  # not even /exit
        self.assertEqual(self.killed, [])

    def test_a_tall_question_is_still_answered_stay_and_a_taller_one_is_only_held_back(self):
        from sampan.session_run import background_dialog, background_maybe
        self.assertEqual(background_dialog(tall(7)), "3")
        self.assertEqual(background_dialog(STATUS_DIALOG), "3")  # the hint line and a status line below it
        very = tall(25)  # the title is out of the strict window now, but within the loose one
        self.assertIsNone(background_dialog(very))
        self.assertTrue(background_maybe(very))
        self.screens["%1"] = very
        r = self.runner()
        left, why = [], {}
        self.assertEqual(self.stop(r, names=("a",), left=left, why=why, force=True), 1)
        self.assertEqual((left, why["a"], r.sent_keys()), (["a"], BG_MAYBE, []))
        self.assertEqual(self.killed, [])

    def test_a_tall_question_that_opens_after_exit_gets_no_sigterm_either(self):
        self.exit_on_keys = False
        r = self.runner()

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.screens["%1"] = tall(25)
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        left, why, timed = [], {}, []
        self.assertEqual(self.stop(r, names=("a",), left=left, why=why, timed=timed, force=True, timeout=6), 1)
        self.assertEqual((left, why["a"], timed), (["a"], BG_MAYBE_LATE, ["a"]))  # /exit went out: it says so
        self.assertEqual(self.killed, [])
        self.assertEqual([k[-1] for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])

    def test_the_words_inside_a_line_or_with_a_prefix_of_text_are_not_the_question(self):
        from sampan.session_run import background_dialog, background_maybe
        logged = ("2026-12-13 10:00 log: Background work is running\n2026-12-13 10:00 log: 1. Exit and stop tasks\n"
                  "2026-12-13 10:00 log: 2. Move to background and exit\n2026-12-13 10:00 log: 3. Stay\n")
        self.assertIsNone(background_dialog(logged))
        self.assertFalse(background_maybe(logged))
        said = "⏺ The dialog says it: Background work is running\n"
        self.assertFalse(background_maybe(said))

    def test_a_screen_that_cannot_be_read_after_the_key_is_not_taken_for_closed(self):
        r = self.dialog_runner()  # the key empties the screen completely
        self.screens.clear()

        def send_keys(args):
            if args[-1] == "3":
                self.screens["%1"] = ""
            return cp()
        self.screens["%1"] = DIALOG
        r.on(["tmux", "-u", "send-keys"], send_keys)
        left, why, timed = [], {}, []
        self.stop(r, names=("a",), left=left, why=why, timed=timed)
        self.assertEqual((left, why["a"], timed), (["a"], BG_OPEN, []))

    def test_a_draft_is_refused_in_a_dry_run_too_and_no_key_is_pressed(self):
        self.screens["%1"] = DRAFT
        r = self.runner()
        self.assertEqual(self.stop(r, names=("a",), dry_run=True), 1)
        self.assertEqual(r.sent_keys(), [])
        self.assertFalse(any("[dry-run]" in m for m in self.msgs), self.msgs)

    def test_the_question_that_opens_on_the_last_wait_is_still_answered(self):
        self.exit_on_keys = False
        r = self.runner()
        sleeps = []

        def sleep(_s):
            sleeps.append(1)
            if len(sleeps) == 2:  # timeout=4: the second and last 2-second wait
                self.screens["%1"] = DIALOG

        def send_keys(args):
            if args[-1] == "3":
                self.screens["%1"] = EMPTY
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        left, why = [], {}
        kw = {"own_pane": "%3", "names": ("a",), "timeout": 4, "left": left, "why": why}
        rc = cmd_stop(self.cfg, r, self.msgs.append, sleep=sleep, proc_root=NO_PROC, kill=lambda *_: None, **kw)
        self.assertEqual((rc, why["a"]), (1, BG_STAYED))

    def test_the_words_in_the_scrollback_alone_are_no_question(self):
        self.exit_on_keys = False
        self.screens["%1"] = "the log said: Background work is running\n(nothing else)\n"
        r = self.runner()
        self.stop(r, names=("a",), timeout=4)
        self.assertEqual([k for k in r.sent_keys() if k[-1] == "3"], [])

    def test_a_draft_in_the_input_box_is_not_cleared_and_not_sent_with_exit(self):
        self.screens["%1"] = DRAFT
        r = self.runner()
        left, why = [], {}
        self.assertEqual(self.stop(r, names=("a",), left=left, why=why), 1)
        self.assertEqual(r.sent_keys(), [])
        self.assertEqual(left, ["a"])
        self.assertIn("輸入框", why["a"])
        self.assertTrue(any("輸入框有還沒送出的字" in m for m in self.msgs))

    def test_an_empty_input_box_stops_as_before(self):
        self.screens["%1"] = EMPTY
        r = self.runner()
        self.assertEqual(self.stop(r, names=("a",)), 0)
        self.assertIn(["-t", "%1", "C-u"], r.sent_keys())

    def exit_opens_question(self, pane="%1", closes=True):
        """The question appears only once /exit + Enter was sent (as Claude does with a schedule set)."""
        self.exit_on_keys = False
        r = self.runner()

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == pane:
                self.screens[pane] = DIALOG
            elif args[-1] == "3" and closes:
                self.screens[pane] = EMPTY
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        return r

    def test_a_quoted_question_above_the_prompt_is_not_a_question(self):
        from sampan.session_run import background_dialog
        self.assertIsNone(background_dialog(QUOTED))
        self.assertEqual(background_dialog(DIALOG), "3")
        self.screens["%1"] = QUOTED
        r = self.runner()
        self.assertEqual(self.stop(r, names=("a",)), 0)  # a normal stop: /exit ended it, no number key pressed
        self.assertEqual([k for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])

    def test_the_question_needs_its_title_and_all_three_options_at_the_bottom(self):
        from sampan.session_run import background_dialog
        no_stay = "\n".join(DIALOG.splitlines()[:-1])
        self.assertIsNone(background_dialog(no_stay))
        self.assertIsNone(background_dialog("1. Exit and stop tasks\n2. Move to background\n3. Stay\n"))  # no title
        self.assertEqual(background_dialog(DIALOG + "\n Esc to cancel\n"), "3")  # one hint line may follow
        self.assertEqual(background_dialog(DIALOG.replace("3. Stay", "4. Stay")), "4")  # the key is read from the line

    def test_an_open_question_gets_no_c_u_exit_or_enter(self):
        r = self.dialog_runner()
        self.stop(r, names=("a",))
        keys = r.sent_keys()
        self.assertNotIn(["-t", "%1", "C-u"], keys)
        self.assertFalse([k for k in keys if "/exit" in k or k[-1] == "Enter"], keys)
        self.assertEqual([k[-1] for k in keys], ["3"])

    def test_a_question_that_opens_after_exit_is_answered_stay(self):
        r = self.exit_opens_question()
        left, why = [], {}
        self.assertEqual(self.stop(r, names=("a",), left=left, why=why), 1)
        keys = r.sent_keys()
        self.assertIn(["-t", "%1", "3"], keys)
        self.assertNotIn(["-t", "%1", "1"], keys)
        self.assertEqual((left, why["a"]), (["a"], BG_STAYED))
        self.assertTrue(any("Stay" in m for m in self.msgs))

    def test_a_mixed_stop_reports_each_session_on_its_own(self):
        write_session(self.cfg, "work", 201, sid=B, tmux="b:@2.%2", status="idle")
        r = self.exit_opens_question(pane="%2")

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"]:
                if args[4] == "%1":
                    self.alive.discard(200)
                elif args[4] == "%2":
                    self.screens["%2"] = DIALOG
            elif args[-1] == "3":
                self.screens["%2"] = EMPTY
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        stopped, left, why, timed = [], [], {}, []
        rc = self.stop(r, stopped=stopped, left=left, why=why, timed=timed)
        self.assertEqual(rc, 1)
        self.assertEqual(stopped, ["a"])
        self.assertEqual(sorted(left), ["b", "me"])  # me: sampan's own pane
        self.assertEqual((why["b"], timed), (BG_STAYED, []))
        self.assertTrue(any("預約問題已選 Stay 1" in m for m in self.msgs), self.msgs)

    def test_the_summary_counts_a_draft_a_stay_and_an_open_question(self):
        self.screens["%1"] = DRAFT
        self.stop(self.runner(), names=("a",))
        self.assertTrue(any(m.startswith("sampan stop：") and "輸入框有字 1" in m for m in self.msgs), self.msgs)
        self.msgs.clear()
        r = self.dialog_runner(closes=False)
        self.stop(r, names=("a",))
        self.assertTrue(any(m.startswith("sampan stop：") and "預約問題還開著 1" in m for m in self.msgs), self.msgs)

    # ---- exit races, unreadable screens, dry runs, the edges of both readings ----

    def test_an_agent_that_exits_just_before_the_look_gets_no_key_in_its_shell(self):
        self.exit_on_keys = False
        r = self.runner()

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.screens["%1"] = AFTER_EXIT
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)

        def sleep(_s):
            if self.die_after is None and 200 in self.alive:
                self.die_after = 1  # the loop's own listing still sees it; the look right after does not
        stopped, left = [], []
        rc = cmd_stop(self.cfg, r, self.msgs.append, names=("a",), own_pane="%3", sleep=sleep, proc_root=NO_PROC,
                      kill=lambda *_: None, timeout=10, stopped=stopped, left=left)
        self.assertEqual((rc, stopped, left), (0, ["a"], []))
        self.assertEqual([k for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])

    def test_a_quoted_question_with_a_short_tail_above_an_ordinary_box_is_not_pressed(self):
        box = "\n".join(EMPTY.rstrip("\n").splitlines()[-5:-1]) + "\n"  # the box and one status line: a 4-line tail
        short = DIALOG + box
        self.assertIsNone(background_dialog(short))
        self.assertFalse(background_maybe(short))
        self.screens["%1"] = short
        r = self.runner()
        self.assertEqual(self.stop(r, names=("a",)), 0)
        self.assertEqual([k for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])

    def test_an_unreadable_screen_gets_no_exit_and_no_sigterm(self):
        self.screens["%1"] = ""
        r = self.runner()
        left, why, timed = [], {}, []
        self.assertEqual(self.stop(r, names=("a",), force=True, left=left, why=why, timed=timed), 1)
        self.assertEqual((r.sent_keys(), left, why["a"], timed, self.killed), ([], ["a"], BG_BLIND, [], []))

    def test_a_screen_that_goes_unreadable_after_exit_gets_no_sigterm(self):
        self.exit_on_keys = False
        r = self.runner()

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.screens["%1"] = ""
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        left, why, timed = [], {}, []
        self.assertEqual(self.stop(r, names=("a",), force=True, timeout=4, left=left, why=why, timed=timed), 1)
        self.assertEqual((left, why["a"], timed, self.killed), (["a"], BG_BLIND_LATE, ["a"], []))
        self.assertFalse(any("沒送 /exit" in m for m in self.msgs), self.msgs)  # it was sent

    def test_the_title_alone_or_options_behind_text_are_never_pressed(self):
        title_only = "Background work is running\n"
        self.assertIsNone(background_dialog(title_only))
        self.assertTrue(background_maybe(title_only))  # held back, not pressed
        one_logged = ("Background work is running\n log: 1. Exit and stop tasks\n 2. Move to background and exit\n"
                      " 3. Stay\n")
        self.assertIsNone(background_dialog(one_logged))
        stay_logged = "Background work is running\n 1. Exit and stop tasks\n 2. Move to background and exit\n log: 3. Stay\n"
        self.assertIsNone(background_dialog(stay_logged))

    def test_five_lines_under_the_options_are_too_many(self):
        self.assertEqual(background_dialog(DIALOG + "a\nb\nc\nd\n"), "3")
        self.assertIsNone(background_dialog(DIALOG + "a\nb\nc\nd\ne\n"))

    def test_a_title_more_than_30_lines_up_holds_nothing_back(self):
        far = DIALOG + "".join(f"line {n}\n" for n in range(31))
        self.assertFalse(background_maybe(far))
        self.screens["%1"] = far
        r = self.runner()
        self.assertEqual(self.stop(r, names=("a",)), 0)
        self.assertIn(["-t", "%1", "/exit", "Enter"], r.sent_keys())

    def test_after_stay_a_question_only_the_loose_reading_sees_is_still_open(self):
        class T:
            def __init__(self):
                self.shown, self.keys = [DIALOG, tall(25)], []

            def capture(self, _p, escapes=False):
                return self.shown.pop(0) if len(self.shown) > 1 else self.shown[0]

            def send_keys(self, _p, *k):
                self.keys.append(k)
        t = T()
        self.assertEqual(_stay_out(t, "%1", lambda _s: None), "open")
        self.assertEqual(t.keys, [("3",)])

    def test_a_dry_run_reports_an_open_question_and_presses_nothing(self):
        self.screens["%1"] = DIALOG
        r = self.runner()
        why = {}
        self.assertEqual(self.stop(r, names=("a",), dry_run=True, why=why), 1)
        self.assertEqual((r.sent_keys(), why["a"]), ([], BG_DRY))
        self.assertTrue(any("預約問題開著（dry-run）1" in m for m in self.msgs), self.msgs)

    # ---- a look that cannot be read after /exit, the last look before SIGTERM ----

    def blink(self, shown):
        """/exit is sent; then each process listing after it takes the next entry of `shown`: a screen for %1, or None
        for "Claude has exited"."""
        self.exit_on_keys = False
        r = self.runner()
        seq = list(shown)

        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.started = True
            return cp()
        self.started = False
        r.on(["tmux", "-u", "send-keys"], send_keys)

        def sleep(_s):
            if self.started and seq:
                nxt = seq.pop(0)
                if nxt is None:
                    self.alive.discard(200)
                else:
                    self.screens["%1"] = nxt
        return r, sleep

    def stop_with(self, r, sleep, **kw):
        kw.setdefault("own_pane", "%3")
        return cmd_stop(self.cfg, r, self.msgs.append, sleep=sleep, proc_root=NO_PROC,
                        kill=lambda pid, sig: self.killed.append((pid, sig)), **kw)

    def test_a_screen_unreadable_for_one_look_after_exit_does_not_stop_the_wait(self):
        r, sleep = self.blink(["", None])  # one empty capture, then Claude exits normally
        stopped, left, why, timed = [], [], {}, []
        rc = self.stop_with(r, sleep, names=("a",), timeout=10, stopped=stopped, left=left, why=why, timed=timed)
        self.assertEqual((rc, stopped, left, timed, why), (0, ["a"], [], [], {}))
        self.assertIn(["-t", "=a"], self.killed_sessions(r))  # its tmux session is closed as for any stop

    def test_a_title_seen_for_one_look_after_exit_does_not_stop_the_wait(self):
        r, sleep = self.blink([tall(25), None])
        stopped, left = [], []
        self.assertEqual(self.stop_with(r, sleep, names=("a",), timeout=10, stopped=stopped, left=left), 0)
        self.assertEqual((stopped, left), (["a"], []))
        self.assertEqual([k for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])

    def test_an_unreadable_look_followed_by_a_readable_one_times_out_as_a_plain_timeout(self):
        r, sleep = self.blink(["", EMPTY])
        why, timed = {}, []
        self.assertEqual(self.stop_with(r, sleep, names=("a",), timeout=4, why=why, timed=timed), 1)
        self.assertEqual((why["a"], timed), ("4 秒內沒結束", ["a"]))

    def test_an_unreadable_screen_until_the_timeout_says_exit_was_sent(self):
        r, sleep = self.blink([""])
        why, timed = {}, []
        self.assertEqual(self.stop_with(r, sleep, names=("a",), timeout=4, why=why, timed=timed, force=True), 1)
        self.assertEqual((why["a"], timed, self.killed), (BG_BLIND_LATE, ["a"], []))
        self.assertIn("已送 /exit", why["a"])
        self.assertTrue(any("畫面讀不到，不送 SIGTERM" in m for m in self.msgs), self.msgs)

    def captures_then(self, n, screen):
        """%1 shows an empty input box for its first n captures, then `screen`."""
        count = [0]

        def capture(a):
            pane = a[a.index("-t") + 1]
            if pane != "%1":
                return cp(out=self.screen_of(pane))
            count[0] += 1
            return cp(out=EMPTY if count[0] <= n else self.screens.get("%1", screen))
        return capture

    # with timeout=4 the captures of %1 are: the draft check, the look before /exit, one look in each of the two
    # waits, the look after the loop, the look before SIGTERM
    def test_a_question_that_opens_after_the_last_look_in_the_loop_is_answered_before_sigterm(self):
        self.exit_on_keys = False
        r = self.runner()
        r.on(["tmux", "-u", "capture-pane"], self.captures_then(4, DIALOG))

        def send_keys(args):
            if args[-1] == "3":
                self.screens["%1"] = EMPTY
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        why, timed = {}, []
        self.assertEqual(self.stop(r, names=("a",), timeout=4, force=True, why=why, timed=timed), 1)
        self.assertEqual((why["a"], timed, self.killed), (BG_STAYED, [], []))

    def test_a_question_that_opens_just_before_sigterm_gets_no_sigterm(self):
        self.exit_on_keys = False
        r = self.runner()
        r.on(["tmux", "-u", "capture-pane"], self.captures_then(5, DIALOG))
        why, timed = {}, []
        self.assertEqual(self.stop(r, names=("a",), timeout=4, force=True, why=why, timed=timed), 1)
        self.assertEqual((timed, self.killed), (["a"], []))
        self.assertTrue(any("像是在問預約問題，不送 SIGTERM" in m for m in self.msgs), self.msgs)
        self.assertEqual([k for k in r.sent_keys() if k[-1] in ("1", "2", "3")], [])  # the last look presses nothing

    def test_a_clean_screen_before_sigterm_lets_force_through(self):
        self.exit_on_keys = False
        r = self.runner()
        r.on(["tmux", "-u", "capture-pane"], self.captures_then(99, DIALOG))
        self.stop(r, names=("a",), timeout=4, force=True)
        self.assertEqual(self.killed, [(200, signal.SIGTERM)])

    def orphan_on_exit(self, r):
        def send_keys(args):
            if args[-2:] == ["/exit", "Enter"] and args[4] == "%1":
                self.orphaned.add(200)  # still a claude process, no longer this pane's: the waits do not see it end
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)

    def test_an_agent_gone_before_sigterm_is_not_said_to_be_at_a_question(self):
        self.exit_on_keys = False
        r = self.runner()
        r.on(["tmux", "-u", "capture-pane"], self.captures_then(5, DIALOG))  # the question words only at the SIGTERM look
        self.orphan_on_exit(r)
        timed = []
        self.stop(r, names=("a",), timeout=4, force=True, timed=timed)
        self.assertEqual((timed, self.killed), (["a"], []))
        self.assertTrue(any("pid 200 已不是" in m for m in self.msgs), self.msgs)
        self.assertFalse(any("預約問題" in m for m in self.msgs), self.msgs)

    def test_a_clean_look_at_force_sends_sigterm_and_drops_the_unreadable_reason(self):
        r, sleep = self.blink([""])  # every look in the waits is unreadable
        n = [0]

        def capture(a):  # the look before SIGTERM reads a clean screen
            if a[a.index("-t") + 1] != "%1":
                return cp(out=EMPTY)
            n[0] += 1
            return cp(out=EMPTY if n[0] >= 6 else self.screens.get("%1", EMPTY))
        r.on(["tmux", "-u", "capture-pane"], capture)
        why, timed = {}, []
        self.assertEqual(self.stop_with(r, sleep, names=("a",), timeout=4, force=True, why=why, timed=timed), 1)
        self.assertEqual(self.killed, [(200, signal.SIGTERM)])
        self.assertEqual(why["a"], "4 秒內沒結束")
        self.assertFalse(any("讀不到畫面" in m for m in self.msgs), self.msgs)

    def test_a_dry_run_of_an_unreadable_screen_reads_as_a_dry_run(self):
        self.screens["%1"] = ""
        r = self.runner()
        why = {}
        self.assertEqual(self.stop(r, names=("a",), dry_run=True, why=why), 1)
        self.assertEqual((r.sent_keys(), why["a"]), ([], BG_DRY_BLIND))

    def test_stay_out_presses_nothing_when_the_agent_is_gone_by_the_time_the_screen_is_read(self):
        class T:
            keys = []

            def capture(self, _p, escapes=False):
                return DIALOG

            def send_keys(self, _p, *k):
                self.keys.append(k)
        t = T()
        self.assertIsNone(_stay_out(t, "%1", lambda _s: None, alive=lambda: False))
        self.assertEqual(t.keys, [])
        self.assertEqual(_stay_out(t, "%1", lambda _s: None, alive=lambda: True), "open")  # alive: it is answered
        self.assertEqual(t.keys, [("3",)])

    def test_stay_out_asks_whether_the_agent_is_alive_after_reading_the_screen(self):
        order = []

        class T:
            def capture(self, _p, escapes=False):
                order.append("read")
                return DIALOG

            def send_keys(self, _p, *k):
                order.append("key")

        def alive():
            order.append("alive")
            return "read" not in order  # alive until the screen has been read: it exited while being looked at
        self.assertIsNone(_stay_out(T(), "%1", lambda _s: None, alive=alive))
        self.assertEqual(order, ["read", "alive"])

    def test_force_reverifies_pid_before_kill(self):
        # Review R2: the pid is no longer this pane's agent by the time of --force -> must not kill
        self.exit_on_keys = False
        r = self.runner()
        self.orphan_on_exit(r)
        timed = []
        self.stop(r, names=("a",), timeout=4, force=True, timed=timed)
        self.assertEqual((timed, self.killed), (["a"], []))
        self.assertTrue(any("pid 200 已不是" in m for m in self.msgs), self.msgs)

    def test_claude_without_session_file_is_reported_not_ignored(self):
        # Review R6
        self.alive.add(203)
        self.panes.append(pane_line("nofile", "%4", 103, "claude", "/c"))
        r = self.runner()
        rc = self.stop(r, names=("nofile",))
        self.assertEqual(rc, 1)
        self.assertEqual(self.sent(r), [])
        self.assertTrue(any("nofile" in m and "沒有 session 檔" in m for m in self.msgs))

    def test_profile_filter_and_dry_run(self):
        r = self.runner()
        self.assertEqual(self.stop(r, profile="alice", dry_run=True), 0)
        self.assertEqual(self.sent(r), [])
        self.assertTrue(any("[dry-run]" in m and "a" in m for m in self.msgs))

    def test_no_own_pane_stops_everything_idle(self):
        r = self.runner()
        self.stop(r, own_pane=None)
        self.assertEqual({a[0] for a in self.sent(r)}, {"%1", "%3"})

    PROMPT = "❯ "
    QUESTION = "Exiting worktree session\n\n❯ 1. Keep worktree\n  2. Remove worktree\n"

    def worktree(self, *screens):
        """a runs in a worktree; each capture shows the next of screens (the last one repeats)."""
        write_session(self.cfg, "alice", 200, sid=A, tmux="a:@1.%1", status="idle",
                      cwd="/Users/u/proj/.claude/worktrees/feature-schedule")
        r = self.runner()
        seq = list(screens)
        r.on(["tmux", "-u", "capture-pane"], lambda a: cp(out=seq.pop(0) if len(seq) > 1 else seq[0]))
        return r

    def test_worktree_session_without_the_question_exits_like_any_other(self):
        # a resumed session in a worktree it did not create this run: /exit just ends it (Mac mini, 2026-10-24)
        r = self.worktree(self.PROMPT)
        stopped, left = [], []
        rc = self.stop(r, names=("a",), stopped=stopped, left=left)
        self.assertEqual(self.sent(r), [["%1", "C-u"], ["%1", "/exit", "Enter"]])
        self.assertEqual((rc, stopped, left), (0, ["a"], []))

    def test_worktree_question_after_exit_is_left_to_the_user(self):
        # Task 14 real-machine test: a --worktree session receiving /exit pops up a Keep/Remove worktree confirmation
        self.exit_on_keys = False
        r = self.worktree(self.PROMPT, self.PROMPT, self.QUESTION)  # shows up on the second look, not the first
        stopped, left, why = [], [], {}
        rc = self.stop(r, names=("a",), stopped=stopped, left=left, why=why)
        self.assertEqual(self.sent(r), [["%1", "C-u"], ["%1", "/exit", "Enter"]])  # nothing pressed on the question
        self.assertEqual((rc, stopped, left), (1, [], ["a"]))
        self.assertEqual(why, {"a": "在問要不要保留 worktree"})
        text = "\n".join(self.msgs)
        self.assertIn("  ⎇ a：在問要不要保留 worktree，sampan 沒有替你選；請進去選「Keep worktree」，再 sampan restore a", text)
        self.assertNotIn("逾時 1", text)
        self.assertIn("worktree 1", text)

    def test_question_already_showing_gets_no_keys(self):
        # a second stop while the first one's question is still open: /exit + Enter would confirm the highlighted option
        r = self.worktree(self.QUESTION)
        why = {}
        self.assertEqual(self.stop(r, names=("a",), why=why), 1)
        self.assertEqual(self.sent(r), [])
        self.assertEqual(why, {"a": "在問要不要保留 worktree"})

    def test_unreadable_worktree_screen_gets_no_keys(self):
        r = self.worktree("")
        why = {}
        self.assertEqual(self.stop(r, names=("a",), why=why), 1)
        self.assertEqual(self.sent(r), [])
        self.assertEqual(why, {"a": "worktree，讀不到畫面"})
        self.assertIn("  ⎇ a：worktree session，讀不到畫面，沒送 /exit；請自己進去 /exit", self.msgs)

    def test_worktree_timeout_with_force_sends_no_sigterm(self):
        self.exit_on_keys = False
        r = self.worktree(self.PROMPT)
        self.assertEqual(self.stop(r, names=("a",), force=True, timeout=4), 1)
        self.assertEqual(self.killed, [])
        self.assertIn("  ↷ a：worktree session，不送 SIGTERM；請進去看看", self.msgs)

    def test_question_words_in_the_scrollback_do_not_count(self):
        talk = "we print 1. Keep worktree and 2. Remove worktree in the docs\n" + "\n".join(f"line {i}" for i in range(20))
        r = self.worktree(talk + "\n" + self.PROMPT)
        stopped = []
        self.assertEqual(self.stop(r, names=("a",), stopped=stopped), 0)
        self.assertEqual(stopped, ["a"])

    def test_restart_list_names_the_worktree_reason_end_to_end(self):
        from sampan.plugin_apply import restart_profiles
        r = self.worktree(self.QUESTION)
        out = []
        restart_profiles(self.cfg, r, out.append, None, ["alice"], own_pane="%3",
                         stop_fn=lambda *a, **k: cmd_stop(*a, sleep=lambda _: None, proc_root=NO_PROC, **k))
        self.assertEqual(out[-1], "⚠ 這些還在跑舊版，處理後再重開：a（在問要不要保留 worktree）、me（sampan 自己所在的 pane）")

    def test_left_sessions_carry_their_reason(self):
        r = self.runner()
        left, why = [], {}
        self.stop(r, left=left, why=why)
        self.assertEqual(why, {"b": "忙碌中", "me": "sampan 自己所在的 pane"})


TID = "01a1568b-81c2-71f1-99f7-b7a590f4ed96"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class CodexStopTest(unittest.TestCase):
    """Pane %1 (shell 100) runs codex 300; the screen is determined by self.screen."""

    def setUp(self):
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.msgs, self.events = [], []
        self.codex_alive = True
        self.screen = (FIXTURES / "codex_idle.txt").read_text()
        self.panes = [pane_line("cx", "%1", 100, "codex", "/c")]
        self.extra_ps = []

    def ps(self, _a):
        lines = [ps_line(100, 1, "-zsh", "-zsh"), *self.extra_ps]
        if self.codex_alive:
            lines.append(ps_line(300, 100, "codex", "codex"))
        return cp(out="\n".join(lines) + "\n")

    def runner(self):
        rollout = self.cfg.codex.home / "sessions/2026/10/20" / f"rollout-2026-10-20T07-42-25-{TID}.jsonl"
        r = FakeRunner(strict=True)
        r.on(["tmux", "-u", "list-sessions"], lambda a: cp(out="srv\n") if "-F" in a else cp())
        r.on(["tmux", "-u", "set-option"], cp())
        r.on(["tmux", "-u", "list-panes"], lambda a: cp(out="\n".join(self.panes) + "\n"))
        r.on(["tmux", "-u", "capture-pane"], lambda a: cp(out=self.screen))
        r.on(["ps", "-A"], self.ps)
        r.on(["ps", "eww"], cp())  # no environment readable
        r.on(["tmux", "-u", "kill-session"], cp())
        r.on(["lsof"], cp(out=f"p300\nf10\nn{rollout}\n"))

        def send_keys(args):
            self.events.append(args[4:])
            if args[4:] == ["%1", "Enter"] and self.events[-3:-1] == [["%1", "/quit"], ("sleep", 1)]:
                self.codex_alive = False
            return cp()
        r.on(["tmux", "-u", "send-keys"], send_keys)
        return r

    def stop(self, r, **kw):
        return cmd_stop(self.cfg, r, self.msgs.append, sleep=lambda s: self.events.append(("sleep", s)),
                        proc_root=NO_PROC, kill=lambda pid, sig: None, **kw)

    def test_stop_codex_idle_sends_quit_then_enter_separately(self):
        r = self.runner()
        self.assertEqual(self.stop(r, names=("cx",)), 0)
        keys = [e for e in self.events if e != ("sleep", 2)]
        self.assertEqual(keys, [["%1", "C-u"], ["%1", "/quit"], ("sleep", 1), ["%1", "Enter"]])
        self.assertIn("sampan stop：已結束 1", "\n".join(self.msgs))

    def test_stop_codex_unknown_is_left_alone(self):
        self.screen = (FIXTURES / "codex_waiting.txt").read_text()  # waiting for approval: judged unknown
        r = self.runner()
        self.assertEqual(self.stop(r, names=("cx",)), 1)
        self.assertEqual([e for e in self.events if isinstance(e, list)], [])
        self.assertIn("cx（unknown）", "\n".join(self.msgs))

    def test_stop_codex_working_is_left_alone(self):
        self.screen = (FIXTURES / "codex_working.txt").read_text()
        r = self.runner()
        self.assertEqual(self.stop(r, names=("cx",)), 1)
        self.assertEqual([e for e in self.events if isinstance(e, list)], [])

    def test_stop_refuses_multi_agent_session(self):
        self.panes.append(pane_line("cx", "%2", 101, "claude", "/c"))
        self.extra_ps = [ps_line(101, 1, "-zsh", "-zsh"), ps_line(201, 101, "claude", "claude")]
        write_session(self.cfg, "alice", 201, sid=A, tmux="cx:@1.%2", status="idle")
        r = self.runner()
        self.assertEqual(self.stop(r, names=("cx",)), 1)
        self.assertEqual([e for e in self.events if isinstance(e, list)], [])
        self.assertIn("拆成各自的 tmux session", "\n".join(self.msgs))

    def test_stop_counts_codex_even_when_codex_disabled(self):
        import dataclasses
        self.cfg = dataclasses.replace(self.cfg, codex=dataclasses.replace(self.cfg.codex, enabled=False))
        self.panes.append(pane_line("cx", "%2", 101, "claude", "/c"))
        self.extra_ps = [ps_line(101, 1, "-zsh", "-zsh"), ps_line(201, 101, "claude", "claude")]
        write_session(self.cfg, "alice", 201, sid=A, tmux="cx:@1.%2", status="idle")
        r = self.runner()
        self.assertEqual(self.stop(r, names=("cx",)), 1)
        self.assertEqual([e for e in self.events if isinstance(e, list)], [])
        self.assertIn("拆成各自的 tmux session", "\n".join(self.msgs))
