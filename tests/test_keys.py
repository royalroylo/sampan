"""Owner key rotation (0.30.0): the key file with dates, `keygen --rotate`, `connect keys [use|retire]`, two keys side by side,
the reason an envelope is refused, reminders about age and expiry, and that none of it puts a key anywhere but the file."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sampan import actionlog, hubcheck, hubcmd, keyring, remote
from sampan import hubproto as hp
from sampan.connect import Connector, Hooks, file_problem, load_keys, write_key
from sampan.remote_store import RemoteStore
from tests.helpers import make_env, no_systemd
from tests.hub_helpers import LocalTransport, hub_with_machines, principal

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
TODAY = NOW.date()
KEY_A, KEY_B = "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE", "QkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkI"


class Case(unittest.TestCase):
    def setUp(self):
        no_systemd(self)
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.path = remote.key_path(self.cfg)
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.lines = []

    def out(self, line):
        self.lines.append(line)

    def text(self):
        return "\n".join(self.lines)

    def store(self):
        store = remote.open_store(self.cfg, clock=lambda: NOW)
        self.addCleanup(store.close)  # closing twice is harmless
        return store


class FileTest(Case):
    def test_a_new_key_file_has_a_created_date_and_stays_private(self):
        line = write_key(self.path, KEY_A, created=date(2026, 6, 1))
        self.assertEqual(line, f"k1:{KEY_A}")
        self.assertEqual(self.path.read_text(), f"# created=2026-06-01\nk1:{KEY_A}\n")
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertEqual(keyring.entries(self.path), [("k1", date(2026, 6, 1))])
        self.assertEqual(set(load_keys(self.path)), {"k1"})

    def test_an_old_file_without_dates_or_comments_still_works(self):
        self.path.write_text(f"{KEY_A}\n")  # a bare line is k1
        self.assertEqual(keyring.entries(self.path), [("k1", None)])
        self.path.write_text(f"k1:{KEY_A}\n")
        self.assertEqual(keyring.entries(self.path), [("k1", None)])
        self.assertEqual(set(load_keys(self.path)), {"k1"})

    def test_add_key_appends_the_next_kid_atomically_and_keeps_the_mode(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        kid, block = keyring.add_key(self.path, TODAY, KEY_B)
        self.assertEqual(kid, "k2")
        self.assertEqual(block, f"# created=2026-12-03\nk2:{KEY_B}")
        self.assertEqual(set(load_keys(self.path)), {"k1", "k2"})
        self.assertEqual(keyring.entries(self.path), [("k1", date(2026, 6, 1)), ("k2", TODAY)])
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertFalse(Path(f"{self.path}.new").exists())
        self.assertEqual(keyring.add_key(self.path, TODAY)[0], "k3")

    def test_add_key_to_a_file_with_no_final_newline(self):
        self.path.write_text(f"k1:{KEY_A}")
        os.chmod(self.path, 0o600)
        keyring.add_key(self.path, TODAY, KEY_B)
        self.assertEqual(set(load_keys(self.path)), {"k1", "k2"})

    def test_rotation_under_a_loose_umask_still_leaves_a_private_file_and_no_temp_file(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        keyring.add_key(self.path, TODAY, KEY_B)
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        keyring.remove_key(self.path, "k1")
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["owner.key"])

    def test_next_kid_goes_past_the_highest_number_and_ignores_other_names(self):
        self.assertEqual(keyring.next_kid(["k1"]), "k2")
        self.assertEqual(keyring.next_kid(["k1", "k5", "old"]), "k6")
        self.assertEqual(keyring.next_kid(["home"]), "k1")

    def test_remove_key_drops_the_line_and_its_date_and_nothing_else(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        keyring.add_key(self.path, TODAY, KEY_B)
        keyring.remove_key(self.path, "k1")
        self.assertEqual(self.path.read_text(), f"# created=2026-12-03\nk2:{KEY_B}\n")
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")


class SigningTest(unittest.TestCase):
    """Two keys in one file: both verify; which one signs is the machine's choice."""

    def setUp(self):
        self.hub, self.clock, _ = hub_with_machines()
        self.addCleanup(self.hub.close)
        self.keys = {"k1": b"1" * 32, "k2": b"2" * 32}
        self.nodes = {n: self.node(n) for n in ("laptop", "desktop")}

    def node(self, name, keys=None):
        store = RemoteStore(Path(tempfile.mkdtemp()) / "remote.db", clock=self.clock, rng=lambda: 0.5)
        self.addCleanup(store.close)
        logs, got = [], []
        hooks = Hooks(deliver_local=lambda env: got.append(env) or "m", apply_receipt=lambda e: None, apply_reply=lambda e: None,
                      published_status=lambda: [], log=logs.append)
        conn = Connector(store, LocalTransport(self.hub, principal(name)), hooks, machine_id=f"id-{name}", machine_name=name,
                         version="0.30.0", keys=dict(keys or self.keys), clock=self.clock)
        return conn, store, logs, got

    def message(self, conn, to="desktop"):
        """A signed envelope as the hub hands it out: it adds who sent it (not part of what is signed)."""
        env = conn.sign(hp.new_envelope("message", f"id-{to}", "proj-a", "hello", now=self.clock(), from_session="proj-b"))
        env["stamp"] = {"sender_machine": conn.machine_id}
        return env

    def test_signing_uses_k1_until_the_machine_chooses_another(self):
        conn, store, _, _ = self.nodes["laptop"]
        self.assertEqual(self.message(conn)["sig"]["kid"], "k1")
        store.put(keyring.SIGN_KEY, "k2")
        self.assertEqual(self.message(conn)["sig"]["kid"], "k2")  # a running daemon sees the choice at once
        store.put(keyring.SIGN_KEY, "gone")
        self.assertEqual(self.message(conn)["sig"]["kid"], "k1")  # a choice the file cannot back falls back to the default

    def test_a_peer_with_both_keys_accepts_either_signature(self):
        sender, sstore, _, _ = self.nodes["laptop"]
        peer, _, _, got = self.nodes["desktop"]
        for kid in ("k1", "k2"):
            sstore.put(keyring.SIGN_KEY, kid)
            env = self.message(sender)
            self.assertIsNone(peer._check_inbound(env), kid)

    def test_a_peer_that_does_not_have_the_new_key_says_unknown_kid_not_bad_signature(self):
        sender, sstore, _, _ = self.nodes["laptop"]
        peer, _, _, _ = self.node("desktop", keys={"k1": b"1" * 32})
        sstore.put(keyring.SIGN_KEY, "k2")
        self.assertEqual(peer._check_inbound(self.message(sender)), "unknown-kid")
        tampered = self.message(sender)
        tampered["body"] = "other"
        peer2, _, _, _ = self.nodes["desktop"]
        self.assertEqual(peer2._check_inbound(tampered), "bad-signature")

    def test_a_signature_with_the_wrong_key_under_a_known_kid_is_a_bad_signature(self):
        sender, _, _, _ = self.node("laptop", keys={"k1": b"X" * 32})
        peer, _, _, _ = self.nodes["desktop"]
        self.assertEqual(peer._check_inbound(self.message(sender)), "bad-signature")

    def test_the_old_verify_still_answers_true_or_false(self):
        env = hp.sign(hp.new_envelope("message", "id-desktop", "proj-a", "x", now=self.clock()), self.keys, "k2", "id-laptop")
        self.assertTrue(hp.verify(env, self.keys, "id-laptop"))
        self.assertFalse(hp.verify(env, {"k1": self.keys["k1"]}, "id-laptop"))

    def test_the_last_time_each_key_was_used_is_kept_and_not_written_every_time(self):
        sender, sstore, _, _ = self.nodes["laptop"]
        peer, pstore, _, _ = self.nodes["desktop"]
        env = self.message(sender)
        self.assertEqual(keyring.last_used(sstore, "k1", "signed"), self.clock())
        self.assertIsNone(keyring.last_used(sstore, "k2", "signed"))
        self.assertIsNone(peer._check_inbound(env))
        self.assertEqual(keyring.last_used(pstore, "k1", "verified"), self.clock())
        first = keyring.last_used(sstore, "k1", "signed")
        self.clock.advance(seconds=10)
        self.message(sender)
        self.assertEqual(keyring.last_used(sstore, "k1", "signed"), first)  # within a minute: not written again
        self.clock.advance(seconds=61)
        self.message(sender)
        self.assertEqual(keyring.last_used(sstore, "k1", "signed"), self.clock())

    def test_a_running_connector_reads_the_key_file_again_when_it_changes(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "owner.key"
        write_key(path, KEY_A, created=date(2026, 6, 1))
        conn, _, logs, _ = self.node("laptop", keys=load_keys(path))
        conn.key_path, conn._key_sig = path, conn._key_file_sig()
        conn.reload_keys()
        self.assertEqual(set(conn.keys), {"k1"})
        keyring.add_key(path, TODAY, KEY_B)
        conn.reload_keys()
        self.assertEqual(set(conn.keys), {"k1", "k2"})
        self.assertTrue(any("重新讀取" in line and "k2" in line for line in logs))
        self.assertFalse(any(KEY_B in line or KEY_A in line for line in logs))
        keyring.remove_key(path, "k2")
        os.chmod(path, 0o644)  # changed and too open: not used, the keys already loaded stay, and it is said once
        conn.reload_keys()
        conn.reload_keys()
        self.assertEqual(set(conn.keys), {"k1", "k2"})
        self.assertEqual(sum("不能用" in line for line in logs), 1)
        os.chmod(path, 0o600)  # made private again, content unchanged: now it is read (a chmod alone counts)
        conn.reload_keys()
        self.assertEqual(set(conn.keys), {"k1"})
        path.unlink()
        conn.reload_keys()
        self.assertEqual(set(conn.keys), {"k1"})


class CommandTest(Case):
    def keys(self, *args, **kw):
        self.lines.clear()
        return hubcmd.cmd_keys(self.cfg, self.out, *args, now=NOW, **kw)

    def two(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        keyring.add_key(self.path, date(2026, 11, 1), KEY_B)

    def test_rotate_adds_the_next_key_prints_it_and_changes_nothing_else(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, rotate=True, today=TODAY), 0)
        keys = load_keys(self.path)
        self.assertEqual(set(keys), {"k1", "k2"})
        new_line = self.path.read_text().splitlines()[-1]
        self.assertTrue(new_line.startswith("k2:"))
        self.assertIn(new_line, self.lines)
        self.assertIn("# created=2026-12-03", self.lines)
        self.assertNotIn(KEY_A, self.text())  # the old key is not printed again
        store = self.store()
        self.assertEqual(keyring.current_kid(self.path, store), "k1")  # signing is unchanged
        store.close()
        self.assertIn("keys use k2", self.text())

    def test_rotate_needs_a_key_to_start_from_and_a_private_file(self):
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, rotate=True, today=TODAY), 2)
        self.assertFalse(self.path.exists())
        write_key(self.path, KEY_A)
        os.chmod(self.path, 0o644)
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, rotate=True, today=TODAY), 2)
        self.assertEqual(set(load_keys(self.path)), {"k1"})

    def test_keygen_without_rotate_still_never_overwrites_and_says_how_to_rotate(self):
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, today=TODAY), 0)
        self.assertTrue(self.path.read_text().startswith("# created=2026-12-03\nk1:"))
        before = self.path.read_text()
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, today=TODAY), 2)
        self.assertIn("--rotate", self.text())
        self.assertEqual(self.path.read_text(), before)

    def test_the_list_shows_dates_and_the_current_key_and_never_a_key(self):
        self.two()
        store = self.store()
        keyring.note_use(store, "k1", "signed", NOW - timedelta(hours=2), {})
        store.close()
        self.assertEqual(self.keys(), 0)
        text = self.text()
        self.assertIn("k1（簽章用）", text)
        self.assertIn("建立 2026-06-01（185 天前）", text)
        self.assertIn("k2　建立 2026-11-01", text)
        self.assertIn("2026-12-03T10:00:00Z", text)
        self.assertNotIn(KEY_A, text)
        self.assertNotIn(KEY_B, text)

    def test_a_key_without_a_date_says_how_to_add_one(self):
        write_key(self.path, KEY_A)
        self.keys()
        self.assertIn("建立日期不明", self.text())

    def test_use_asks_first_and_then_every_signature_uses_it(self):
        self.two()
        self.assertEqual(self.keys("use", "k2", stdin_tty=False), 2)  # no terminal, no --yes: nothing changes
        store = self.store()
        self.assertEqual(keyring.current_kid(self.path, store), "k1")
        store.close()
        self.assertEqual(self.keys("use", "k2", yes=True), 0)
        store = self.store()
        self.assertEqual(keyring.current_kid(self.path, store), "k2")
        store.close()
        self.assertEqual(self.keys("use", "k2", yes=True), 0)
        self.assertIn("已經是", self.text())
        self.assertEqual(self.keys("use", "k9", yes=True), 2)

    def test_use_in_a_terminal_needs_a_yes_answer(self):
        self.two()
        from unittest import mock
        with mock.patch("builtins.input", return_value="n"):
            self.assertEqual(self.keys("use", "k2", stdin_tty=True), 0)
        self.assertIn("已取消", self.text())
        store = self.store()
        self.assertEqual(keyring.current_kid(self.path, store), "k1")
        store.close()
        with mock.patch("builtins.input", return_value="y"):
            self.assertEqual(self.keys("use", "k2", stdin_tty=True), 0)
        store = self.store()
        self.assertEqual(keyring.current_kid(self.path, store), "k2")
        store.close()

    def test_retire_refuses_the_current_key_the_last_key_and_a_key_seen_lately(self):
        self.two()
        self.assertEqual(self.keys("retire", "k1"), 2)  # the key this machine signs with
        self.assertIn("簽章用", self.text())
        self.assertEqual(self.keys("retire", "k9"), 2)
        store = self.store()
        keyring.note_use(store, "k2", "verified", NOW - timedelta(days=3), {})
        store.close()
        self.assertEqual(self.keys("retire", "k2"), 2)  # the other key is verified lately; and k2 is not current
        self.assertIn("--force", self.text())
        self.assertEqual(set(load_keys(self.path)), {"k1", "k2"})
        self.assertEqual(self.keys("retire", "k2", force=True), 0)
        self.assertEqual(set(load_keys(self.path)), {"k1"})
        self.assertEqual(self.keys("retire", "k1", force=True), 2)  # the last one (and the current one)

    def test_retire_works_after_the_safe_time_and_the_file_keeps_the_other_key(self):
        self.two()
        self.assertEqual(self.keys("use", "k2", yes=True), 0)
        store = self.store()
        keyring.note_use(store, "k1", "verified", NOW - timedelta(days=keyring.RETIRE_SAFE_DAYS, seconds=1), {})
        self.assertEqual(self.keys("retire", "k1"), 2)  # it only just stopped signing with k1: its envelopes may be in flight
        self.assertIn("才換了簽章用的金鑰", self.text())
        store.put(keyring.SWITCHED_KEY, hp.iso(NOW - timedelta(days=keyring.RETIRE_SAFE_DAYS, seconds=1)))
        store.close()
        self.assertEqual(self.keys("retire", "k1"), 0)
        self.assertEqual(set(load_keys(self.path)), {"k2"})
        self.assertNotIn("k1:", self.path.read_text())
        self.assertIsNone(file_problem(self.path))

    def test_the_commands_need_a_private_key_file(self):
        self.assertEqual(self.keys(), 2)  # none
        write_key(self.path, KEY_A)
        os.chmod(self.path, 0o640)
        self.assertEqual(self.keys(), 2)
        self.assertEqual(self.keys("use", "k1", yes=True), 2)

    def test_a_symlinked_key_file_is_not_rewritten(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        real = self.path.parent / "real.key"
        self.path.rename(real)
        self.path.symlink_to(real)
        before = real.read_text()
        self.assertEqual(hubcmd.cmd_keygen(self.cfg, self.out, rotate=True, today=TODAY), 2)
        self.assertIn("符號連結", self.text())
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(real.read_text(), before)

    def test_a_wrong_usage_is_refused(self):
        self.two()
        self.assertEqual(self.keys("use"), 2)
        self.assertEqual(self.keys("burn", "k1"), 2)

    def test_no_key_reaches_the_action_log_or_any_output(self):
        write_key(self.path, KEY_A, created=date(2026, 6, 1))
        hubcmd.cmd_keygen(self.cfg, self.out, rotate=True, today=TODAY)
        printed_for_copy = self.path.read_text().splitlines()[-1].partition(":")[2]
        self.lines.clear()
        self.keys()
        self.keys("use", "k2", yes=True)
        store = self.store()
        keyring.note_use(store, "k1", "verified", NOW - timedelta(days=40), {})
        store.close()
        self.keys("retire", "k1")
        log = (Path(self.cfg.state_dir) / actionlog.LOG_NAME).read_text() if (Path(self.cfg.state_dir) / actionlog.LOG_NAME).exists() else ""
        for secret in (KEY_A, printed_for_copy):
            self.assertNotIn(secret, log)
            self.assertNotIn(secret, self.text())
        self.assertIn("簽章金鑰改用 k2", log)


class ExpiryTest(Case):
    def setUp(self):
        super().setUp()
        self.state = Path(self.cfg.state_dir)
        self.state.mkdir(parents=True, exist_ok=True)

    def checks(self, now=NOW, **state):
        return hubcheck.expiry_checks(self.cfg, state, now)

    def levels(self, checks):
        return [c[0] for c in checks]

    def test_the_owner_keys_age_warns_at_150_days_and_fails_at_180(self):
        write_key(self.path, KEY_A, created=TODAY - timedelta(days=149))
        self.assertEqual(self.levels(self.checks()), ["ok"])
        for days, level in ((150, "warn"), (179, "warn"), (180, "fail"), (400, "fail")):
            self.path.unlink()
            write_key(self.path, KEY_A, created=TODAY - timedelta(days=days))
            self.assertEqual(self.levels(self.checks()), [level], days)

    def test_the_age_is_of_the_key_this_machine_signs_with(self):
        write_key(self.path, KEY_A, created=TODAY - timedelta(days=200))
        keyring.add_key(self.path, TODAY, KEY_B)
        self.assertEqual(self.levels(self.checks()), ["fail"])  # k1 is current
        self.assertEqual(self.levels(self.checks(sign_kid="k2")), ["ok"])

    def test_a_key_without_a_date_is_an_info_line_not_a_guess(self):
        write_key(self.path, KEY_A)
        [(level, title, detail)] = self.checks()
        self.assertEqual(level, "info")
        self.assertIn("created=", detail)

    def test_no_key_file_says_nothing(self):
        self.assertEqual(self.checks(), [])

    def creds(self, extra):
        path = remote.credentials_path(self.cfg)
        path.write_text('hub_url = "https://hub.example.com"\ntoken_url = "https://idp.example.com/t"\nclient_id = "c"\n'
                        'client_secret = "SECRET-VALUE"\n' + extra)
        os.chmod(path, 0o600)

    def test_a_secret_date_warns_within_30_days_and_fails_once_past(self):
        write_key(self.path, KEY_A, created=TODAY)
        for delta, level in ((31, "ok"), (30, "warn"), (1, "warn"), (0, "warn"), (-1, "fail")):
            self.creds(f'client_secret_expires = "{(TODAY + timedelta(days=delta)).isoformat()}"\n')
            self.assertEqual(self.levels(self.checks()), ["ok", level], delta)

    def test_both_dates_are_checked_and_a_toml_date_works_too(self):
        write_key(self.path, KEY_A, created=TODAY)
        self.creds(f'client_secret_expires = {(TODAY + timedelta(days=100)).isoformat()}\n'
                   f'access_secret_expires = "{(TODAY + timedelta(days=5)).isoformat()}"\n')
        checks = self.checks()
        self.assertEqual(self.levels(checks), ["ok", "ok", "warn"])
        self.assertIn("Access service token 還有 5 天到期", [c[1] for c in checks][2])

    def test_no_date_means_no_check_and_a_bad_date_is_a_warning(self):
        write_key(self.path, KEY_A, created=TODAY)
        self.creds("")
        self.assertEqual(self.levels(self.checks()), ["ok"])
        self.creds('client_secret_expires = "soon"\n')
        self.assertEqual(self.levels(self.checks()), ["ok", "warn"])

    def test_the_secret_is_never_in_what_is_printed(self):
        write_key(self.path, KEY_A, created=TODAY)
        self.creds(f'client_secret_expires = "{(TODAY - timedelta(days=3)).isoformat()}"\naccess_client_secret = "ACCESS-VALUE"\n')
        text = repr(self.checks())
        for secret in ("SECRET-VALUE", "ACCESS-VALUE", KEY_A):
            self.assertNotIn(secret, text)

    def test_client_checks_include_them(self):
        from tests.fakes import FakeRunner
        write_key(self.path, KEY_A, created=TODAY - timedelta(days=200))
        os.chmod(self.state, 0o700)
        os.chmod(self.path.parent, 0o700)
        checks = hubcheck.client_checks(self.cfg, FakeRunner(strict=True), now=NOW, platform="linux", sampan_path=Path("/x/sampan"))
        self.assertTrue(any(c[0] == "fail" and "owner key k1" in c[1] for c in checks))
