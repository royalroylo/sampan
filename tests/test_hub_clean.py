"""What a machine on the allow list can make the hub keep or print (0.31.2): the version it reports, names with unusual spaces,
and the machine-readable output of `hub machines` / `hub audit`."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sampan import hubcmd
from sampan import hubproto as hp
from sampan.hub.core import HubCore, Principal
from tests.hub_helpers import Clock, hello_payload

ESC = "\x1b[2J\x1b]0;pwned\x07"


def version_of(hub, name):
    return next(m["version"] for m in hub.machines() if m["name"] == name)


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.hub = HubCore(Path(tempfile.mkdtemp()) / "hub.db", clock=Clock())
        self.addCleanup(self.hub.close)

    def hello(self, version, name="laptop"):
        self.hub.hello(Principal(f"client-{name}", "s"), {**hello_payload(name), "version": version})
        return version_of(self.hub, name)

    def test_a_real_version_is_kept(self):
        for v in ("0.31.1", "0.31.2+g1a2b3c", "1.0.0rc1", "0.32.0.dev3", "v0.31.1"):
            self.assertEqual(self.hello(v), v)

    def test_newline_escape_spaces_long_and_odd_types_are_dropped(self):
        for bad in ("0.31.1\nfake　active", "0.31.1\r", ESC, "0.31.1　", "0.31.1 x", "0.31.1​", "9" * 65, "", None, 5,
                    ["0.31.1"], {"a": 1}, "١.0", "0.31.1 x", "-1"):
            self.assertEqual(self.hello(bad), "", repr(bad))

    def test_64_characters_is_the_limit(self):
        self.assertEqual(self.hello("1" * 64), "1" * 64)
        self.assertEqual(self.hello("1" * 65), "")

    def test_a_refresh_cleans_too(self):
        self.assertEqual(self.hello("0.31.1"), "0.31.1")
        self.assertEqual(self.hello("0.31.1\nx"), "")

    def test_the_other_machines_row_is_untouched_by_a_bad_version(self):
        self.hello("0.31.1", "desktop")
        self.hello("1\nfake", "laptop")
        self.assertEqual(len(self.hub.machines()), 2)
        self.assertEqual(version_of(self.hub, "desktop"), "0.31.1")


class NameTest(unittest.TestCase):
    def test_spaces_other_than_the_plain_one_are_refused(self):
        for ch in ("　", " ", " ", " ", " ", " "):
            self.assertFalse(hp.valid_name(f"a{ch}b"), repr(ch))
            self.assertIsNotNone(hp.unsafe_name(f"a{ch}b"), repr(ch))
            self.assertFalse(hp.valid_machine_id(f"id{ch}1"), repr(ch))

    def test_the_plain_space_and_ordinary_names_still_work(self):
        for name in ("laptop", "Alice's Mac", "work-1", "辦公室 電腦", "m_2"):
            self.assertTrue(hp.valid_name(name), name)

    def test_the_other_refusals_are_unchanged(self):
        for name in ("a\nb", "a\x1bb", "a​b", "a/b", "a~b", " a", "a ", "", "x" * 65):
            self.assertFalse(hp.valid_name(name), repr(name))

    def test_a_new_machine_with_such_a_name_is_refused_by_the_hub(self):
        hub = HubCore(Path(tempfile.mkdtemp()) / "hub.db", clock=Clock())
        self.addCleanup(hub.close)
        with self.assertRaises(hp.ProtoError) as e:
            hub.hello(Principal("client-x", "s"), hello_payload("a　b"))
        self.assertEqual(e.exception.code, "bad-request")
        self.assertEqual(hub.machines(), [])

    def test_a_machine_registered_with_one_before_keeps_working_and_prints_unambiguously(self):
        hub = HubCore(Path(tempfile.mkdtemp()) / "hub.db", clock=Clock())
        self.addCleanup(hub.close)
        hub.hello(Principal("client-old", "s"), hello_payload("laptop"))
        hub.db.execute("UPDATE machines SET name=?, machine_id=? WHERE client_id='client-old'", ("a　b", "id-a　b"))
        hub.db.commit()
        hub.hello(Principal("client-old", "s"), {**hello_payload("a　b"), "machine_id": "id-a　b"})  # no refusal
        self.assertEqual(hub.machines()[0]["name"], "a　b")


class OldNameStillWorksTest(unittest.TestCase):
    """A machine registered before 0.31.2 with a no-break or ideographic space keeps sending and receiving."""

    def test_it_can_be_addressed_and_its_messages_are_accepted(self):
        self.assertEqual(hp.parse_target("a\u3000b/proj"), ("device", "a\u3000b", "proj"))
        self.assertEqual(hp.parse_target("@a\u3000b"), ("person", "a\u3000b"))
        self.assertIsNone(hp.unsafe_name("a\u3000b", strict=False))

    def test_a_sessions_name_typed_with_such_a_space_is_still_a_valid_from_session(self):
        env = hp.new_envelope("message", "id-x", "proj", "hi", now=Clock()(), from_session="my\u3000session")
        self.assertIsNone(hp.check_envelope(env, now=Clock()()))

    def test_renaming_the_machine_to_one_is_refused_locally(self):
        from sampan import machine
        cfg = Path(tempfile.mkdtemp()) / "config.toml"
        self.assertIn("空白", machine.rename(cfg, "a\u3000b"))
        self.assertIn("空白", machine.rename(cfg, "a\u200bb"))


class HostCase(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "hub.db"
        self.hub = HubCore(self.path, clock=Clock())
        self.addCleanup(self.hub.close)
        self.args = SimpleNamespace(db=str(self.path), limit=50, since=None, event=None, json=False, name="laptop", code=None)

    def run_cmd(self, fn, **kw):
        out = []
        for k, v in kw.items():
            setattr(self.args, k, v)
        return fn(self.args, out.append), out


class PrintableTest(unittest.TestCase):
    def test_what_could_act_on_a_terminal_is_shown_as_an_escape(self):
        self.assertEqual(hp.printable("a\nb"), "a\\u000ab")
        self.assertEqual(hp.printable("\x1b[2J"), "\\u001b[2J")
        self.assertEqual(hp.printable("a　b"), "a\\u3000b")
        self.assertEqual(hp.printable("a‮b"), "a\\u202eb")  # bidi override
        self.assertEqual(hp.printable("\U000e0041"), "\\U000e0041")  # a tag character (format)
        self.assertEqual(hp.printable("a\x7fb"), "a\\u007fb")
        self.assertEqual(hp.printable(None), "")

    def test_a_backslash_is_doubled_so_an_escape_is_unambiguous(self):
        self.assertEqual(hp.printable("a\\u3000b"), "a\\\\u3000b")
        self.assertNotEqual(hp.printable("a\\u3000b"), hp.printable("a\u3000b"))

    def test_blank_fillers_and_variation_selectors_are_shown(self):
        for ch in ("\u3164", "\u115f", "\u2800", "\u034f", "\ufe0f", "\U000e0100", "\uffa0"):
            self.assertIn("\\u", hp.printable(f"laptop{ch}").replace("\\U", "\\u"), repr(ch))
            self.assertNotEqual(hp.printable(f"laptop{ch}"), "laptop")

    def test_ordinary_text_is_left_alone(self):
        for t in ("laptop 1", "辦公室", "0.31.1", "2026-12-04T08:00:00Z", "café ✔"):
            self.assertEqual(hp.printable(t), t)


class OutputTest(HostCase):
    def setUp(self):
        super().setUp()
        self.hub.hello(Principal("client-laptop", "s"), hello_payload("laptop"))

    def plant(self, version=None, name=None):
        """What an older hub (or a hand edit) may have stored: bypass the entry check."""
        if version is not None:
            self.hub.db.execute("UPDATE machines SET version=?", (version,))
        if name is not None:
            self.hub.db.execute("UPDATE machines SET name=?", (name,))
        self.hub.db.commit()

    def test_a_stored_newline_or_escape_cannot_add_a_row_or_move_the_cursor(self):
        self.plant(version="0.1\nfake-machine　active　x" + ESC, name="a　b")
        rc, out = self.run_cmd(hubcmd.cmd_machines)
        self.assertEqual(rc, 0)
        self.assertEqual(len(out), 1)
        text = out[0]
        for ch in ("\n", "\x1b", "\x07", "　b"):
            self.assertNotIn(ch, text)
        self.assertIn("a\\u3000b", text)
        self.assertEqual(text.count("　"), 4)  # only the command's own separators remain

    def test_audit_lines_are_escaped_too(self):
        self.hub.db.execute("INSERT INTO audit(at,actor,action,subject,detail) VALUES('2026-12-04T00:00:00Z','x','e','a　b','d\x1b[2J\nnew')")
        self.hub.db.commit()
        rc, out = self.run_cmd(hubcmd.cmd_audit)
        text = "\n".join(out)
        self.assertNotIn("\x1b", text)
        self.assertIn("a\\u3000b", text)
        self.assertTrue(all(line.count("　") == 4 for line in out if "a\\u3000b" in line), out)

    def test_a_version_stored_before_0_31_2_is_cleaned_on_output(self):
        self.plant(version="0.1\nfake")
        rc, out = self.run_cmd(hubcmd.cmd_machines, json=True)
        self.assertEqual(json.loads(out[0])[0]["version"], "")

    def test_hub_status_checks_escape_names(self):
        out = []
        hubcmd._print_checks(out.append, [("warn", "機器 a　b\x1b[2J", "x\ny")])
        self.assertNotIn("\x1b", "".join(out))
        self.assertNotIn("\n", "".join(out))
        self.assertIn("\\u3000", "".join(out))


class ClientOutputTest(unittest.TestCase):
    def test_peers_escape_what_the_hub_handed_over(self):
        from sampan import remote
        from tests.helpers import make_env
        cfg = make_env(Path(tempfile.mkdtemp()))
        store = remote.open_store(cfg)
        store.peers_set([{"machine_id": "id-p", "name": "p\x1b[2Jq", "sessions": [{"session": "s\nfake/x", "alias": "a\u3000b", "status": "\x07"}]}])
        store.close()
        out = []
        hubcmd.cmd_peers(cfg, out.append)
        text = "\n".join(out)
        for ch in ("\x1b", "\x07", "b\u3000"):
            self.assertNotIn(ch, text)
        self.assertEqual(len(out), 2)  # the newline in the session name did not add a line

    def test_a_machine_state_the_hub_invents_is_stored_as_unknown(self):
        from sampan.connect import Connector
        calls = []
        fake = SimpleNamespace(state="pending", hooks=SimpleNamespace(log=calls.append), store=SimpleNamespace(put=lambda *a: calls.append(a)),
                               STATES=Connector.STATES)
        Connector._set_state(fake, "active\x1b[2J")
        self.assertEqual(fake.state, "unknown")
        Connector._set_state(fake, "active")
        self.assertEqual(fake.state, "active")

    def test_the_code_in_a_check_is_letters_digits_and_dashes(self):
        from sampan import hubcheck
        self.assertEqual(hubcheck._code_text("AB-12\x1b[2J\n"), "AB-12??2J?")
        self.assertEqual(hubcheck._code_text(None), "（還沒有）")
        self.assertEqual(hubcheck._code_text(""), "（還沒有）")
        self.assertLessEqual(len(hubcheck._code_text("A" * 500)), 40)


class JsonTest(HostCase):
    def setUp(self):
        super().setUp()
        self.hub.hello(Principal("client-laptop", "s"), hello_payload("laptop"))
        self.hub.hello(Principal("client-desk", "s"), hello_payload("desk"))
        self.hub.approve("desk")

    def test_machines_json_has_the_fixed_fields_and_no_secret(self):
        rc, out = self.run_cmd(hubcmd.cmd_machines, json=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(out), 1)
        rows = json.loads(out[0])
        self.assertEqual([r["name"] for r in rows], ["laptop", "desk"])
        for r in rows:
            self.assertEqual(list(r), ["ref", "owner", "name", "kind", "state", "tombstone", "first_seen", "last_seen", "version", "proto_min", "proto_max", "online", "code"])
        laptop, desk = rows
        self.assertEqual(laptop["state"], "pending")
        self.assertEqual(laptop["code"], self.hub.machines()[0]["code"])  # the code a person is shown for a pending machine
        self.assertIsNone(laptop["online"])
        self.assertIsNone(laptop["tombstone"])
        self.assertEqual(desk["state"], "active")
        self.assertIsNone(desk["code"])
        self.assertIn(desk["online"], (True, False))
        self.assertEqual(laptop["version"], "0.26.0")
        for word in ("client-", "sub-", "machine_id", "id-laptop", "token"):
            self.assertNotIn(word, out[0])

    def test_machines_json_is_a_plain_ascii_line_whatever_is_stored(self):
        self.hub.db.execute("UPDATE machines SET name=?, version=? WHERE name='desk'", ("d　‮\x1b\n", "v\n"))
        self.hub.db.commit()
        rc, out = self.run_cmd(hubcmd.cmd_machines, json=True)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].isascii())
        self.assertNotIn("\x1b", out[0])
        self.assertEqual(json.loads(out[0])[1]["name"], "d　‮\x1b\n")  # the data itself, unchanged

    def test_a_revoked_machine_and_a_new_one_with_the_same_name_can_be_told_apart(self):
        self.hub.revoke("desk")
        self.hub.hello(Principal("client-desk2", "s"), {**hello_payload("desk"), "machine_id": "id-desk-2"})
        rows = json.loads(self.run_cmd(hubcmd.cmd_machines, json=True)[1][0])
        desks = [r for r in rows if r["name"] == "desk"]
        self.assertEqual(sorted(r["state"] for r in desks), ["pending", "revoked"])
        self.assertEqual(len({r["tombstone"] or r["state"] for r in desks}), 2)

    def test_machines_json_with_nothing_is_an_empty_list(self):
        self.hub.db.execute("DELETE FROM machines")
        self.hub.db.commit()
        self.assertEqual(self.run_cmd(hubcmd.cmd_machines, json=True)[1], ["[]"])

    def test_audit_json_matches_the_lines_oldest_first_and_filters_apply(self):
        rc, out = self.run_cmd(hubcmd.cmd_audit, json=True)
        rows = json.loads(out[0])
        self.assertEqual(list(rows[0]), ["at", "actor", "action", "subject", "detail"])
        self.assertEqual([r["at"] for r in rows], sorted(r["at"] for r in rows))
        actions = [r["action"] for r in rows]
        self.assertIn("machine-registered", actions)
        self.assertIn("machine-approved", actions)
        rc, out = self.run_cmd(hubcmd.cmd_audit, json=True, event="machine-approved", limit=5)
        self.assertEqual({r["action"] for r in json.loads(out[0])}, {"machine-approved"})
        rc, out = self.run_cmd(hubcmd.cmd_audit, json=True, event="nothing-like-it")
        self.assertEqual(out, ["[]"])

    def test_the_human_output_is_the_same_with_the_flag_off(self):
        rc, out = self.run_cmd(hubcmd.cmd_machines)
        self.assertTrue(out[0].startswith("#1 self/laptop　pending　最後連線 "))
        self.assertIn("版本 0.26.0", out[0])

    def test_json_errors_stay_text_with_a_failing_code(self):
        self.args.db = str(self.path.parent / "none.db")
        rc, out = self.run_cmd(hubcmd.cmd_machines, json=True)
        self.assertEqual(rc, 2)
        self.assertIn("找不到 hub 資料庫", out[0])

    def test_since_error_with_json_is_text(self):
        rc, out = self.run_cmd(hubcmd.cmd_audit, json=True, since="yesterday")
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
