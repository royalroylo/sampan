"""Commands only a person may run: an agent that calls them through its shell (Claude's `!` included) is refused."""
import argparse
import ast
import dataclasses
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from sampan import cli, person
from sampan.send import AGENT_REFUSED, TERMINAL, Caller, CallerUnsure
from sampan.status import State
from sampan.ui import cmd_ui
from tests.fakes import FakeRunner, cp
from tests.helpers import make_env, status_row

AGENT = Caller("a", "alice", "claude", "%1")
UNREGISTERED = Caller(None, "", "claude", None, kind="unregistered")


def agent_lookup(cfg, run):
    return AGENT


def unsure_lookup(cfg, run):
    raise CallerUnsure("讀不到行程表", "")


def terminal_lookup(cfg, run):
    return TERMINAL


class Base(unittest.TestCase):
    confirm = False

    def setUp(self):
        cfg = self.cfg = dataclasses.replace(make_env(Path(tempfile.mkdtemp())), mcp_confirm=self.confirm)
        p = mock.patch("sampan.cli.load_config", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict("os.environ")
        p.start()
        self.addCleanup(p.stop)
        import os
        os.environ.pop("TMUX", None)
        os.environ.pop("TMUX_PANE", None)

    def run_cli(self, argv, lookup=agent_lookup):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(person, "lookup", lookup):
            rc = cli.main(argv)
        return rc, buf.getvalue()


# every command the table calls a person's, with an argv that parses
PERSON_ARGV = {
    "stop": ["stop", "x"], "retire": ["retire", "x"], "restore": ["restore", "x"], "restart": ["restart", "x"],
    "switch": ["switch", "x", "work"], "switch-many": ["switch", "x", "y", "work"], "move": ["move", "x", "/tmp"],
    "forget": ["forget", "x"], "rename": ["rename", "x", "y"], "activate": ["activate", "x"],
    "send --restore": ["send", "x", "hi", "--restore"], "send --raw": ["send", "x", "/compact", "--raw"],
    "send-batch --restore": ["send-batch", "x", "-m", "hi", "--restore"],
    "send-batch --raw": ["send-batch", "x", "-m", "/compact", "--raw"],
    "profile forget": ["profile", "forget", "work"], "dispatches resend": ["dispatches", "resend", "ab12"],
    "ctx role": ["ctx", "role", "x", "pm"], "ctx limit": ["ctx", "limit", "x", "300k"], "ctx role --clear": ["ctx", "role", "x", "--clear"],
}


class PersonOnlyTest(Base):
    def test_every_person_command_is_refused_for_an_agent_and_nothing_runs(self):
        for label, argv in PERSON_ARGV.items():
            with self.subTest(label):
                rc, text = self.run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertIn("這個指令要由人在一般終端機執行", text)
                self.assertIn("sampan " + argv[0], text)

    def test_an_unregistered_agent_is_refused_too(self):
        rc, text = self.run_cli(["stop", "x"], lookup=lambda cfg, run: UNREGISTERED)
        self.assertEqual(rc, 2)
        self.assertIn("這個指令要由人", text)

    def test_a_lookup_that_fails_is_refused_with_the_reason(self):
        rc, text = self.run_cli(["restart", "x"], lookup=unsure_lookup)
        self.assertEqual(rc, 2)
        self.assertIn("查不出是誰在執行（讀不到行程表）", text)

    def test_ctx_role_and_limit_with_a_lookup_that_fails_are_refused_and_write_nothing(self):
        for argv in (["ctx", "role", "x", "pm"], ["ctx", "limit", "x", "300k"], ["ctx", "role", "x", "--clear"]):
            with self.subTest(argv):
                rc, text = self.run_cli(argv, lookup=unsure_lookup)
                self.assertEqual(rc, 2)
                self.assertIn("查不出是誰在執行（讀不到行程表）", text)
                self.assertFalse((self.cfg.state_dir / "ctx.json").exists())
                self.assertFalse((self.cfg.state_dir / "tree.json").exists())

    def test_a_lookup_that_raises_something_else_is_refused_too(self):
        def boom(cfg, run):
            raise OSError("no ps")
        rc, text = self.run_cli(["restart", "x"], lookup=boom)
        self.assertEqual(rc, 2)
        self.assertIn("查不出是誰在執行", text)

    def test_a_person_at_a_terminal_is_not_refused(self):
        for argv, target in [(["stop", "x"], "sampan.session_run.cmd_stop"), (["retire", "x"], "sampan.session_run.cmd_retire"),
                             (["forget", "x"], "sampan.session_run.cmd_forget"), (["rename", "x", "y"], "sampan.session_run.cmd_rename"),
                             (["activate", "x"], "sampan.session_run.cmd_activate")]:
            with self.subTest(argv), mock.patch(target, return_value=0) as fn:
                rc, text = self.run_cli(argv, lookup=terminal_lookup)
                self.assertEqual(rc, 0, text)
                fn.assert_called_once()

    def test_no_tty_is_not_a_reason_to_refuse(self):
        # ssh without -t, cron: stdin is not a terminal, nobody asked an agent: only the caller kind counts
        with mock.patch("sys.stdin", io.StringIO("")), mock.patch("sampan.session_run.cmd_stop", return_value=0) as fn:
            rc, _ = self.run_cli(["stop", "x"], lookup=terminal_lookup)
        self.assertEqual(rc, 0)
        fn.assert_called_once()

    def test_dry_run_is_not_refused(self):
        for argv, target in [(["stop", "x", "--dry-run"], "sampan.session_run.cmd_stop"),
                             (["forget", "x", "--dry-run"], "sampan.session_run.cmd_forget"),
                             (["move", "x", "/tmp", "--dry-run"], "sampan.session_run.cmd_move"),
                             (["switch", "x", "work", "--dry-run"], "sampan.session_run.cmd_switch"),
                             (["restore", "x", "--dry-run"], "sampan.restore.cmd_restore")]:
            with self.subTest(argv), mock.patch(target, return_value=0) as fn:
                rc, text = self.run_cli(argv)
                self.assertEqual(rc, 0, text)
                fn.assert_called_once()

    def test_plain_send_is_not_refused_without_restore_or_raw(self):
        with mock.patch("sampan.send.cmd_send", return_value=0) as fn, \
                mock.patch("sampan.send.command_caller", return_value=AGENT):
            rc, text = self.run_cli(["send", "x", "hi"])
        self.assertEqual(rc, 0, text)
        fn.assert_called_once()

    def test_commands_that_stay_open_to_an_agent(self):
        for argv in (["status"], ["limits"], ["tree", "show"], ["doctor"], ["dispatches"], ["dispatches", "show", "ab"],
                     ["dispatches", "cancel", "ab"], ["ctx", "show"], ["ctx", "show", "x"], ["save", "--dry-run"], ["alias", "x", "y"], ["model"], ["new", "a", "work", "/tmp"]):
            with self.subTest(argv):
                self.assertIsNone(person.needs_person(argv[0], cli.build_parser().parse_args(argv), False))

    def test_the_lookup_is_not_made_for_commands_that_do_not_need_a_person(self):
        calls = []
        rc, _ = self.run_cli(["tree", "show"], lookup=lambda cfg, run: calls.append(1) or AGENT)
        self.assertEqual(calls, [])


class ConfirmOnTest(Base):
    """[mcp] confirm on: the commands that were refused with AGENT_REFUSED keep that answer, word for word (0.36)."""
    confirm = True

    def test_shared_refusal_text_is_unchanged(self):
        argvs = [["alias", "x", "y"], ["model", "x", "opus"], ["machine", "--name", "z"],
                 ["new", "a", "work", "/tmp", "--message", "hi"], ["send", "x", "hi"], ["send", "x", "hi", "--restore"],
                 ["send", "x", "/c", "--raw"], ["send-batch", "x", "-m", "hi"], ["send-batch", "x", "-m", "hi", "--restore"],
                 ["switch", "x", "y", "work"], ["dispatches", "cancel", "ab12"], ["dispatches", "resend", "ab12"]]
        for argv in argvs:
            with self.subTest(argv), mock.patch("sampan.send.command_caller", return_value=AGENT):
                rc, text = self.run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertEqual(text, "❌ " + AGENT_REFUSED + "\n")

    def test_other_person_commands_get_the_new_refusal_under_confirm_too(self):
        for argv in (["stop", "x"], ["restore", "x"], ["restart", "x"], ["switch", "x", "work"]):
            with self.subTest(argv):
                rc, text = self.run_cli(argv)
                self.assertEqual(rc, 2)
                self.assertIn("這個指令要由人", text)


class TableTest(unittest.TestCase):
    """Every sub-command and action is on one of the two lists: a new command without a decision fails here."""

    def parser_choices(self):
        p = cli.build_parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        found = {}
        for name, sp in sub.choices.items():
            actions = set()
            for a in sp._actions:
                if a.dest == "action" and a.choices:
                    actions = set(a.choices)
            found[name] = actions
        return found

    def test_every_command_is_classified(self):
        for cmd in self.parser_choices():
            self.assertIn(cmd, person.COMMAND_TABLE, f"sampan {cmd}: say whether an agent may run it (person.COMMAND_TABLE)")
        for cmd in person.COMMAND_TABLE:
            self.assertIn(cmd, self.parser_choices(), f"{cmd} is not a command any more")

    def test_commands_with_actions_decide_each_action(self):
        choices = self.parser_choices()
        for cmd, kind in person.COMMAND_TABLE.items():
            if kind != person.ACTIONS:
                continue
            for action in choices[cmd]:
                self.assertIn((cmd, action), person.ACTION_TABLE, f"sampan {cmd} {action}")

    def test_internals_never_look_at_the_check(self):
        root = Path(__file__).resolve().parents[1] / "src" / "sampan"
        for name in ("session_run", "restore", "profile_ops", "restart", "plugin_apply", "switch_many", "steps", "save"):
            text = (root / f"{name}.py").read_text()
            for needle in ("import person", "from . import person", "from .person", "person.refuse", "person_check"):
                self.assertNotIn(needle, text, name)


# ---------- the plain-text screen ----------

def row(name, state=State.RUNNING):
    return status_row(name, state, agent_status="idle" if state is State.RUNNING else "-", sid="aaaaaaaa-x")


ROWS = [row("a"), row("b"), row("gone", State.STOPPED)]


class PlainUiTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.msgs, self.calls = [], []
        self.r = FakeRunner()
        self.r.on(["tmux", "-u", "has-session"], cp())
        p = mock.patch.object(person, "lookup", agent_lookup)
        p.start()
        self.addCleanup(p.stop)

    def ui(self, answers, picker=None, **extra):
        answers = iter(answers)
        rec = lambda name: lambda *a, **kw: self.calls.append(name) or 0  # noqa: E731
        return cmd_ui(
            self.cfg, self.r, self.msgs.append, lambda prompt: next(answers), own_pane="%9",
            rows_fn=lambda cfg, run: ROWS, exec_fn=lambda *a: None, picker_fn=picker, loop=picker is not None,
            stop_fn=rec("stop"), set_state_fn=lambda cfg, out, name, state: self.calls.append(("state", state)) or 0,
            retire_fn=rec("retire"), move_fn=rec("move"), switch_fn=rec("switch"), forget_fn=rec("forget"),
            restore_fn=rec("restore"), restart_fn=rec("restart"), **extra)

    def text(self):
        return "\n".join(self.msgs)

    def test_each_session_moving_action_is_refused_in_plain_for_an_agent(self):
        for answers in (["s", "1", "y"], ["r", "1"], ["a", "3"], ["X", "3", "y"], ["m", "1"], ["P", "1"], ["S", "1", "y"],
                        ["R"], ["e", "1"]):
            self.msgs.clear()
            with self.subTest(answers):
                self.ui(answers + ["q"])
                self.assertEqual(self.calls, [])
                self.assertIn("這個指令要由人在一般終端機執行", self.text())

    def test_picking_a_stopped_row_by_number_does_not_reattach_for_an_agent(self):
        self.ui(["3", "q"])
        self.assertEqual(self.calls, [])
        self.assertIn("這個指令要由人", self.text())

    def test_actions_that_move_nothing_stay_open(self):
        self.ui(["l", "1", "new", "q"])
        self.assertNotIn("這個指令要由人", self.text())

    def test_a_person_at_the_plain_screen_is_not_refused(self):
        with mock.patch.object(person, "lookup", terminal_lookup):
            self.ui(["s", "1", "y"])
        self.assertEqual(self.calls, ["stop"])

    def test_a_lookup_that_fails_refuses_in_plain(self):
        with mock.patch.object(person, "lookup", unsure_lookup):
            self.ui(["s", "1", "y", "q"])
        self.assertEqual(self.calls, [])
        self.assertIn("查不出是誰在執行", self.text())

    def test_a_screen_with_a_picker_is_not_checked(self):
        picks = iter([("stop!", ["a"]), ("quit", [])])
        self.ui([], picker=lambda rows, current: next(picks))
        self.assertEqual(self.calls, ["stop"])
        self.assertNotIn("這個指令要由人", self.text())

    def test_restart_offer_in_the_plugin_menu_refuses_an_agent_on_R(self):
        from sampan.ui.plugin_actions import restart_offer
        called = []
        rc = restart_offer(self.cfg, self.r, self.msgs.append, lambda p: "", ["alice"], lambda hint: "R",
                           rows_fn=lambda cfg, run: ROWS, restart_fn=lambda *a, **kw: called.append(1) or 0,
                           person_check=lambda what: person.refuse(self.cfg, self.r, self.msgs.append, what))
        self.assertEqual((rc, called), (1, []))

    def test_forget_flow_of_the_profile_menu_refuses_an_agent(self):
        from sampan.ui.profile_actions import forget_flow
        with mock.patch("sampan.profile_ops.cmd_profile_forget") as fg:
            cfg = self.cfg
            forget_flow(cfg, self.r, self.msgs.append, lambda p: "y", "work",
                        person_check=lambda what: person.refuse(cfg, self.r, self.msgs.append, what))
        fg.assert_not_called()


class UiCallSiteTest(unittest.TestCase):
    """Every place under ui/ that calls a function that moves a session is on this list, each marked as checked (the
    refusal sits in act() or just before it) or as a screen with a picker (a terminal). A new call site fails here."""

    NAMES = {"restore_fn", "stop_fn", "restart_fn", "switch_fn", "move_fn", "forget_fn", "retire_fn", "set_state_fn",
             "cmd_profile_forget", "cmd_restore", "cmd_stop", "cmd_move", "cmd_switch", "cmd_forget", "cmd_retire",
             "cmd_restart", "restart_profiles", "cmd_switch_many", "cmd_set_state"}
    KNOWN = {
        # file, function that holds the call
        ("actions.py", "_stop"): "act() refuses first",
        ("actions.py", "_restart"): "act() refuses first",
        ("actions.py", "_move"): "act() refuses first",
        ("actions.py", "_switch"): "act() refuses first",
        ("actions.py", "_switch_batch"): "act() refuses first",
        ("actions.py", "_retire"): "act() refuses first",
        ("actions.py", "_forget"): "act() refuses first",
        ("actions.py", "_attach_row"): "checked at the stopped branch",
        ("actions.py", "_restore"): "act() refuses first",
        ("actions.py", "restart_fn"): "default: cmd_restart, reached through _restart",
        ("actions.py", "<lambda>"): "act() refuses first (active/retired handlers)",
        ("actions.py", "cmd_ui"): "default arguments",
        ("plugin_actions.py", "restart_offer"): "checked after R through person_check",
        ("profile_actions.py", "forget_flow"): "checked through person_check",
    }

    def calls(self):
        found = set()
        root = Path(__file__).resolve().parents[1] / "src" / "sampan" / "ui"
        for path in sorted(root.glob("*.py")):
            tree = ast.parse(path.read_text())
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    continue
                holder = fn.name if not isinstance(fn, ast.Lambda) else "<lambda>"
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call):
                        f = node.func
                        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                        if name in self.NAMES and node.lineno >= fn.lineno:
                            found.add((path.name, holder, name))
        return found

    def test_every_call_site_is_on_the_list(self):
        holders = {(f, h) for f, h, _ in self.calls()}
        # a Lambda or nested def inside cmd_ui shows up under both its own name and cmd_ui: the outer one is listed too
        unknown = sorted(h for h in holders if h not in self.KNOWN)
        self.assertEqual(unknown, [], "a call that moves a session is not on the list: refuse an agent there, then add it")
