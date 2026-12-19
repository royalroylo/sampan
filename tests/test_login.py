"""0.32, the client side: configure, the device flow, the usage notice, the daemon's tokens and states."""
import errno
import os
import tempfile
import threading
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import hubcheck, hubcmd, login, machine, remote
from sampan import hubproto as hp
from sampan.connect import TransportError, write_key
from sampan.hub.auth import StubVerifier
from sampan.hub.core import HubCore
from sampan.hub.server import HubServer
from tests.fakes import FakeRunner
from tests.helpers import make_env
from tests.hub_idp import CLIENT, FakeIdp
from tests.loopback import needs_loopback


class Ui(login.Ui):
    """A person at a terminal who answers from a list; time moves when sleeping."""

    def __init__(self, answers=(), *, tty=True, env=None, platform="linux", opener_ok=True):
        self.lines, self.answers, self.asked, self.slept, self.opened = [], list(answers), [], [], []
        self.t = 0.0

        def ask(prompt):
            self.asked.append(prompt)
            return self.answers.pop(0)

        def sleep(seconds):
            self.slept.append(seconds)
            self.t += seconds

        def open_url(url):
            self.opened.append(url)
            return opener_ok
        super().__init__(out=self.lines.append, ask=ask, tty=tty, sleep=sleep, monotonic=lambda: self.t,
                         clock=lambda: datetime.now(timezone.utc), env=env if env is not None else {}, platform=platform,
                         open_url=open_url, version="0.32.0")

    @property
    def text(self):
        return "\n".join(self.lines)


class Case(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp())
        self.cfg = make_env(root)
        self.idp = FakeIdp()
        self.addCleanup(self.idp.close)
        self.hub = HubCore(root / "hubdata.db")
        self.addCleanup(self.hub.close)
        self.server = HubServer(("127.0.0.1", 0), self.hub, StubVerifier(device_client=CLIENT), max_poll_wait=0.2)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.hub.set_public_origin(self.server.url)
        self.hub.set_notice(None, None)
        self.dir = remote.hub_dir(self.cfg)

    def configure(self, ui=None, *, hub=None, yes=False, scope=None, client=CLIENT):
        ui = ui or Ui(["y"])
        rc = login.configure(self.cfg, ui, hub=hub or self.server.url, issuer=self.idp.url, client_id=client, scope=scope, yes=yes)
        return rc, ui

    def log_in(self, ui=None, **kw):
        if not (self.dir / "idp.toml").exists():
            self.assertEqual(self.configure()[0], 0)
        ui = ui or Ui(["同意"])
        return login.log_in(self.cfg, ui, **kw), ui

    def own(self):
        return machine.load_or_create(self.cfg.path)

    def code(self):
        return login.machine_code(self.cfg, self.own().id)

    def approve(self):
        [person] = self.hub.people()
        [m] = self.hub.machines()
        self.hub.approve_person(f"#{person['ref']}", person["pcode"], "alice", first_machine=f"#{m['ref']}", machine_code=self.code())

    def files(self):
        return {p.name: p.read_bytes() for p in self.dir.iterdir() if p.is_file()} if self.dir.exists() else {}

    def read(self, name):
        return tomllib.loads((self.dir / name).read_text())


class ConfigureTest(Case):
    def test_writes_a_private_file_without_touching_the_network(self):
        rc, ui = self.configure()
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(os.stat(self.dir / "idp.toml").st_mode & 0o777, 0o600)
        self.assertEqual(self.read("idp.toml"), {"hub_url": self.server.url, "issuer": self.idp.url, "client_id": CLIENT, "scope": "openid"})
        self.assertEqual(self.idp.requests, [])
        self.assertIn(hp.origin(self.server.url), ui.asked[0] + ui.text)
        self.assertIn("使用須知", ui.text)

    def test_needs_a_yes(self):
        self.assertEqual(self.configure(Ui(["n"]))[0], 2)
        self.assertEqual(self.configure(Ui(tty=False))[0], 2)
        self.assertFalse((self.dir / "idp.toml").exists())
        self.assertEqual(self.configure(Ui(tty=False), yes=True)[0], 0)

    def test_bad_values_are_refused(self):
        for kw in ({"hub": "http://hub.example.com"}, {"hub": "https://u@hub.example.com"}, {"client": ""}, {"client": "a\nb"}):
            self.assertEqual(self.configure(**kw)[0], 2, kw)
        self.assertFalse((self.dir / "idp.toml").exists())

    @needs_loopback
    def test_once_logged_in_nothing_changes_without_logging_out(self):
        self.assertEqual(self.log_in()[0], 0)
        before = self.files()
        for kw in ({"hub": "https://hub.example.com"}, {"scope": "openid offline_access"}, {"client": "other"}):
            rc, ui = self.configure(**kw)
            self.assertEqual(rc, 2, kw)
            self.assertIn("logout", ui.text)
            ui = Ui(["y"])
            self.assertEqual(login.log_in(self.cfg, ui, hub=kw.get("hub", self.server.url), issuer=self.idp.url,
                                          client_id=kw.get("client", CLIENT), scope=kw.get("scope")), 2, kw)
        self.assertEqual(self.files(), before)
        rc, ui = self.configure(Ui())  # the same values again: nothing to do, nothing asked
        self.assertEqual((rc, ui.asked, self.files()), (0, [], before))
        self.assertEqual(login.logout(self.cfg, Ui()), 0)
        self.assertEqual(self.configure(hub="https://hub.example.com")[0], 0)

    def test_login_with_flags_asks_the_same_question(self):
        ui = Ui(["n"])
        self.assertEqual(login.log_in(self.cfg, ui, hub=self.server.url, issuer=self.idp.url, client_id=CLIENT), 2)
        ui = Ui(tty=False)
        self.assertEqual(login.log_in(self.cfg, ui, hub=self.server.url, issuer=self.idp.url, client_id=CLIENT), 2)
        self.assertEqual((self.files(), self.idp.requests), ({}, []))

    def test_login_without_configure_says_to_configure(self):
        ui = Ui()
        self.assertEqual(login.log_in(self.cfg, ui), 2)
        self.assertIn("configure", ui.text)


class DeviceFlowTest(Case):
    @needs_loopback
    def test_success_with_pending_and_slow_down(self):
        self.idp.script = ["pending", "slow_down", "500", "pending"]
        rc, ui = self.log_in()
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(ui.slept, [5, 5, 10, 10, 10])
        data = self.read("login.toml")
        self.assertEqual((data["hub_url"], data["issuer"], data["client_id"]), (self.server.url, self.idp.url, CLIENT))
        self.assertEqual(data["token_endpoint"], self.idp.url + "/token")
        self.assertTrue(data["login_id"] and data["refresh_token"] and data["refresh_expires"])
        self.assertNotIn("access_token", data)
        self.assertEqual(data["account_label"], "alice")
        for name in ("login.toml", "machine.secret"):
            self.assertEqual(os.stat(self.dir / name).st_mode & 0o777, 0o600)
        self.assertTrue(all(agent.startswith("sampan-connect/") for _, _, agent in self.idp.requests))
        self.assertIn("已登入為：alice", ui.text)
        line = f"hub：{hp.origin(self.server.url)}　機器：{self.own().name}　機器驗證碼：{self.code()}"
        self.assertIn(line, ui.text)
        self.assertEqual(self.code(), self.hub.expected_code("#" + str(self.hub.machines()[0]["ref"])))
        self.assertIn(self.hub.people()[0]["pcode"], ui.text)
        for secret in (data["refresh_token"], "stub.", login.bound(self.cfg, data["hub_url"])):
            self.assertNotIn(secret, ui.text)

    @needs_loopback
    def test_denied_and_expired_leave_nothing(self):
        for step in ("access_denied", "expired_token"):
            self.idp.script = [step]
            rc, ui = self.log_in()
            self.assertEqual(rc, 2)
            self.assertIn(step, ui.text)
        self.idp.script = ["pending"] * 100
        self.assertEqual(self.log_in()[0], 2)  # the time the code lives
        self.assertFalse((self.dir / "login.toml").exists())

    @needs_loopback
    def test_ctrl_c_leaves_nothing(self):
        self.configure()
        ui = Ui()

        def interrupt(seconds):
            raise KeyboardInterrupt
        ui.sleep = interrupt
        self.assertEqual(login.log_in(self.cfg, ui), 130)
        self.assertEqual(sorted(n for n in self.files() if n.startswith("login.toml")), [])

    @needs_loopback
    def test_the_metadata_has_to_agree(self):
        self.configure()
        for override in ({"issuer": "https://other.example.com"}, {"token_endpoint": "http://idp.example.com/token"},
                         {"device_authorization_endpoint": None}):
            self.idp.meta_override = override
            ui = Ui()
            self.assertEqual(login.log_in(self.cfg, ui), 2, override)
        self.assertIn("device flow", ui.text)
        self.assertFalse((self.dir / "login.toml").exists())

    @needs_loopback
    def test_the_browser_opens_only_where_there_is_one(self):
        for env, platform, opens in (({}, "darwin", True), ({}, "linux", False), ({"DISPLAY": ":0"}, "linux", True),
                                     ({"SSH_TTY": "/dev/x"}, "darwin", False), ({"SSH_CONNECTION": "a", "DISPLAY": ":0"}, "linux", False)):
            self.assertEqual(login.can_open(Ui(env=env, platform=platform)), opens, (env, platform))
        self.assertFalse(login.can_open(Ui(tty=False, platform="darwin")))
        rc, ui = self.log_in(Ui(["同意"], platform="darwin"))
        self.assertEqual(ui.opened, [self.idp.url + "/activate?c=ABCD-EFGH"])
        self.assertIn("已在瀏覽器開啟", ui.text)
        self.assertIn("ABCD-EFGH", ui.text)
        self.assertNotIn("不要輸入", ui.text)

    @needs_loopback
    def test_a_browser_that_will_not_open_prints_the_whole_screen(self):
        rc, ui = self.log_in(Ui(["同意"], platform="darwin", opener_ok=False))
        self.assertEqual(rc, 0)
        self.assertIn(self.idp.url + "/activate", ui.text)
        self.assertIn("不要輸入", ui.text)
        login.logout(self.cfg, Ui())
        rc, ui = self.log_in(Ui(["同意"], platform="darwin"), browser=False)
        self.assertEqual(ui.opened, [])


class NoticeTest(Case):
    @needs_loopback
    def test_only_the_exact_words_agree(self):
        for answer in ("yes", "同意 ", "i agree", ""):
            rc, ui = self.log_in(Ui([answer]))
            self.assertEqual(rc, 3, repr(answer))  # signed in, but this machine has not agreed: not an error of the sign-in
            self.assertEqual(self.hub.people(), [])
            self.assertIn("connect consent", ui.text)
            self.assertEqual(self.read("login.toml").get("consent_pending"), "1")
        self.assertEqual(login.consent(self.cfg, Ui(["I agree"])), 0)
        self.assertEqual(len(self.hub.people()), 1)
        self.assertEqual(self.read("login.toml")["notice"], self.hub.current_notice()["notice_id"])

    @needs_loopback
    def test_needs_a_terminal(self):
        self.configure()
        ui = Ui(tty=False)
        self.assertEqual(login.log_in(self.cfg, ui), 3)
        self.assertEqual((self.hub.people(), ui.asked), ([], []))
        self.assertIn("互動的終端機", ui.text)

    def test_a_notice_that_a_terminal_would_change_is_not_shown(self):
        for bad in ("a\x1b[2Jb", "a\\b", "a\tb", "x" * 9000):
            self.assertIsNone(login.checked_notice(bad))
        self.assertEqual(login.checked_notice("第一行\n　x".replace("　", "")), "第一行\nx")

    @needs_loopback
    def test_a_new_version_halts_the_daemon_until_consent(self):
        self.log_in()
        self.approve()
        conn, store = self.daemon()
        conn.tick()
        self.assertEqual(conn.state, "active")
        path = Path(tempfile.mkdtemp()) / "n.txt"
        path.write_text("v2 words\n")
        self.hub.set_notice(str(path), "v2")
        conn.tick()
        conn.tick()
        self.assertEqual(conn.state, "consent-required")
        before = len(self.hub.audit_log(limit=1000))
        conn.tick()
        self.assertEqual(len(self.hub.audit_log(limit=1000)), before)
        old = self.code()
        ui = Ui(["同意"])
        self.assertEqual(login.consent(self.cfg, ui), 0)
        self.assertIn("v2 words", ui.text)
        self.assertNotEqual(self.code(), old)
        self.assertIn(self.code(), ui.text)
        fresh = self.watcher_result
        self.assertIsNotNone(fresh())
        store.close()

    @needs_loopback
    def test_a_new_label_for_the_same_words_still_wakes_the_daemon(self):
        self.log_in()
        self.approve()
        conn, store = self.daemon()
        path = Path(tempfile.mkdtemp()) / "n.txt"
        path.write_text(hp.default_notice())
        self.hub.set_notice(str(path), "v2")
        conn.tick()
        self.assertEqual(conn.state, "consent-required")
        stop = threading.Event()
        asked = []
        self.hub.fetch, real = (lambda *a, **k: asked.append(1)), self.hub.fetch
        hubcmd.run_loop(self.cfg, FakeRunner(), conn, store, stop=stop, once=True)
        self.hub.fetch = real
        self.assertEqual(asked, [])
        self.assertEqual(login.consent(self.cfg, Ui(["同意"])), 0)
        self.assertIsNotNone(self.watcher_result())
        store.close()

    def daemon(self):
        write_key_once(self.cfg)
        store = remote.open_store(self.cfg)
        self.watcher_result = hubcmd.credentials_watcher(self.cfg, lambda: datetime.now(timezone.utc), "0.32.0")
        conn, problem = hubcmd.build_connector(self.cfg, FakeRunner(), store, version="0.32.0", status_fn=lambda: [])
        self.assertIsNone(problem)
        return conn, store


def write_key_once(cfg):
    path = remote.key_path(cfg)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        write_key(path)


class DaemonTest(NoticeTest.__bases__[0]):
    daemon = NoticeTest.daemon

    def setUp(self):
        super().setUp()
        self.log_in()

    def source(self):
        return login.RefreshTokenSource(self.cfg, clock=lambda: datetime.now(timezone.utc), version="0.32.0")

    @needs_loopback
    def test_the_states_of_a_person_machine(self):
        conn, store = self.daemon()
        conn.tick()
        self.assertEqual(conn.state, "person-pending")
        self.assertEqual(store.get("verification_code"), self.code())
        self.approve()
        conn.tick()
        self.assertEqual(conn.state, "active")
        self.assertEqual(store.get("owner"), self.hub.people()[0]["owner"])
        store.close()

    @needs_loopback
    def test_a_rotated_refresh_token_is_stored_and_does_not_restart_the_daemon(self):
        conn, store = self.daemon()
        first = self.read("login.toml")["refresh_token"]
        conn.tick()
        self.assertNotEqual(self.read("login.toml")["refresh_token"], first)
        self.assertEqual(os.stat(self.dir / "login.toml").st_mode & 0o777, 0o600)
        self.assertIsNone(self.watcher_result())
        store.close()

    @needs_loopback
    def test_a_login_made_meanwhile_is_never_overwritten(self):
        source = self.source()
        old = self.read("login.toml")
        real = login.token_request

        def meanwhile(*a, **kw):
            answer = real(*a, **kw)
            login._write_private(self.dir / "login.toml", login._toml({**old, "login_id": "newer", "refresh_token": "the-new-one"}))
            self.idp.refresh_tokens.add("the-new-one")
            login.token_request = real
            return answer
        login.token_request = meanwhile
        self.addCleanup(setattr, login, "token_request", real)
        with self.assertRaises(TransportError):
            source()  # what came back belongs to the old sign-in
        self.assertEqual((self.read("login.toml")["login_id"], self.read("login.toml")["refresh_token"]), ("newer", "the-new-one"))
        self.assertTrue(source())  # the next pass uses the new one
        self.assertEqual(self.read("login.toml")["login_id"], "newer")

    @needs_loopback
    def test_invalid_grant_means_log_in_again_and_a_server_error_does_not(self):
        conn, store = self.daemon()
        self.idp.refresh_mode = "500"
        out = conn.tick()
        self.assertIn("error", out)
        self.assertNotEqual(conn.state, "login-required")
        self.idp.refresh_mode = "invalid_grant"
        conn.tick()
        self.assertEqual(conn.state, "login-required")
        asked = len(self.idp.requests)
        conn.tick()
        self.assertEqual(len(self.idp.requests), asked)
        store.close()

    @needs_loopback
    def test_files_that_disagree_send_nothing(self):
        conn, store = self.daemon()
        text = (self.dir / "login.toml").read_text().replace(self.server.url, "https://hub.example.com")
        (self.dir / "login.toml").write_text(text)
        asked = len(self.idp.requests)
        conn.tick()
        self.assertEqual(conn.state, "config-mismatch")
        self.assertEqual((len(self.idp.requests), self.hub.machines()[0]["last_seen"] is not None), (asked, True))
        self.assertIn("不一致", login.problem(self.cfg))
        store.close()

    @needs_loopback
    def test_two_kinds_of_credentials_are_refused(self):
        write_key_once(self.cfg)
        (self.dir / "credentials.toml").write_text('hub_url="https://h"\ntoken_url="https://t"\nclient_id="a"\nclient_secret="b"\n')
        os.chmod(self.dir / "credentials.toml", 0o600)
        store = remote.open_store(self.cfg)
        conn, problem = hubcmd.build_connector(self.cfg, FakeRunner(), store)
        store.close()
        self.assertIsNone(conn)
        self.assertIn("credentials.toml", problem)
        titles = [c[1] for c in self.checks()]
        self.assertTrue(any("同時" in t for t in titles), titles)

    def checks(self):
        return hubcheck.client_checks(self.cfg, FakeRunner(), now=datetime.now(timezone.utc), platform="linux", sampan_path="/x/sampan")

    @needs_loopback
    def test_doctor_speaks_of_expiry_and_never_of_secrets(self):
        data = self.read("login.toml")
        soon = hp.iso(datetime.now(timezone.utc) + timedelta(hours=5))
        login.write_login(self.cfg, {**data, "refresh_expires": soon})
        checks = self.checks()
        self.assertTrue(any(level == "fail" and "登入" in title for level, title, _ in checks), checks)
        key = login.bound(self.cfg, data["hub_url"])
        os.chmod(self.dir / "machine.secret", 0o644)
        self.assertTrue(any(level == "fail" and "machine.secret" in title for level, title, _ in self.checks()))
        text = str(self.checks())
        for secret in (data["refresh_token"], key):
            self.assertNotIn(secret, text)

    @needs_loopback
    def test_logout_revokes_and_keeps_the_machine_secret(self):
        token = self.read("login.toml")["refresh_token"]
        secret = (self.dir / "machine.secret").read_bytes()
        self.assertEqual(login.logout(self.cfg, Ui()), 0)
        self.assertEqual(self.idp.revoked, [token])
        self.assertFalse((self.dir / "login.toml").exists())
        self.assertEqual(self.log_in()[0], 0)
        self.assertEqual((self.dir / "machine.secret").read_bytes(), secret)
        self.assertEqual(self.code(), self.hub.expected_code("#" + str(self.hub.machines()[0]["ref"])))  # shown again

    @needs_loopback
    def test_a_lost_secret_says_what_to_do(self):
        self.approve()
        login.logout(self.cfg, Ui())
        os.unlink(self.dir / "machine.secret")
        rc, ui = self.log_in()
        self.assertEqual(rc, 2)
        self.assertIn("hub 網址", ui.text)
        self.assertIn("hub revoke", ui.text)

    # ---- the review of PR-B

    def _hold_and_rotate(self, work):
        """Someone else (the daemon refreshing) holds login.lock and writes a rotated token while `work` waits for it."""
        held, go = threading.Event(), threading.Event()

        def rotator():
            with login._locked(self.cfg):
                held.set()
                go.wait(5)
                data = self.read("login.toml")
                login._write_private(self.dir / "login.toml", login._toml({**data, "refresh_token": "rotated-meanwhile"}))
        t = threading.Thread(target=rotator)
        t.start()
        held.wait(5)
        w = threading.Thread(target=work)
        w.start()
        import time
        time.sleep(0.3)
        go.set()
        t.join(5)
        w.join(5)

    @needs_loopback
    def test_consent_never_puts_back_a_token_the_daemon_rotated(self):
        ui = Ui(["同意"])
        link = mock.Mock()
        link.hello.return_value = {"state": "active"}
        refusal = hp.ProtoError("consent-required", extra={"notice_text": "words", "notice_id": "x"})
        self._hold_and_rotate(lambda: login._agree(self.cfg, ui, link, refusal))
        self.assertEqual(self.read("login.toml")["refresh_token"], "rotated-meanwhile")
        self.assertTrue(self.read("login.toml")["notice"])

    @needs_loopback
    def test_logout_revokes_the_token_that_is_in_the_file_now(self):
        self._hold_and_rotate(lambda: login.logout(self.cfg, Ui()))
        self.assertEqual(self.idp.revoked[-1:], ["rotated-meanwhile"])

    @needs_loopback
    def test_a_first_sign_in_leaves_no_consent_mismatch_in_the_audit(self):
        actions = [a["action"] for a in self.hub.audit_log(limit=1000)]
        self.assertNotIn("consent-mismatch", actions)
        self.assertIn("consent-accepted", actions)

    @needs_loopback
    def test_the_daemon_of_a_stopped_machine_is_told_what_to_run(self):
        self.approve()
        conn, store = self.daemon()
        conn.tick()
        self.assertEqual(conn.state, "active")
        self.hub.revoke("#" + str(self.hub.machines()[0]["ref"]))
        outs = [conn.tick() for _ in range(3)]
        self.assertEqual(conn.state, "consent-required", outs)  # the hub forgot the machine: it registers again, with consent
        self.assertIn("sampan connect consent", "\n".join(c[2] for c in self.checks() if c[0] == "fail"))
        self.assertEqual(login.consent(self.cfg, Ui(["同意"])), 0)
        store.close()

    @needs_loopback
    def test_a_pass_that_raises_does_not_end_the_daemon(self):
        conn, store = self.daemon()
        os.chmod(self.dir / "machine.secret", 0o644)
        out = hubcmd.run_loop(self.cfg, None, conn, store, stop=threading.Event(), once=True)
        self.assertIn("error", out)
        store.close()

    @needs_loopback
    def test_a_crash_while_writing_login_toml_leaves_the_old_file_whole(self):
        before = (self.dir / "login.toml").read_bytes()
        with mock.patch("os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            login.write_login(self.cfg, {**self.read("login.toml"), "refresh_token": "half"})
        self.assertEqual((self.dir / "login.toml").read_bytes(), before)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".")], [])

    def test_a_lifetime_that_is_not_a_number_is_not_trusted(self):
        for bad in ("soon", None, [], {}, True, -5, 0, float("nan"), float("inf")):
            self.assertEqual(login._seconds(bad), 0, bad)
        self.assertEqual(login._seconds("300"), 300)
        self.assertEqual(login._seconds(60), 60)

    @needs_loopback
    def test_a_rotation_with_a_strange_lifetime_still_stores_the_new_token(self):
        self.idp.refresh_extra = {"expires_in": "soon", "refresh_expires_in": "never"}
        old = self.read("login.toml")["refresh_token"]
        self.assertTrue(self.source()())
        self.assertNotEqual(self.read("login.toml")["refresh_token"], old)

    def new_version(self, label="v2"):
        path = Path(tempfile.mkdtemp()) / f"{label}.txt"
        path.write_text(f"{label} words\n")
        self.hub.set_notice(str(path), label)

    @needs_loopback
    def test_ctrl_c_at_the_consent_prompt_records_nothing(self):
        self.log_in()
        self.new_version()  # a notice that has to be read: only then is there a prompt
        ui = Ui()
        ui.ask = mock.Mock(side_effect=KeyboardInterrupt)
        before = self.read("login.toml")
        self.assertEqual(login.consent(self.cfg, ui), 130)
        after = self.read("login.toml")
        self.assertEqual((after.get("notice"), after.get("consented_at")), (before.get("notice"), before.get("consented_at")))

    @needs_loopback
    def test_doctor_for_a_machine_that_is_configured_but_not_logged_in(self):
        os.unlink(self.dir / "login.toml")
        titles = [(c[1], c[2]) for c in self.checks()]
        self.assertTrue(any("還沒登入" in t and "connect login" in h for t, h in titles), titles)
        self.assertFalse(any("沒有 credentials" in t for t, _ in titles), titles)

    @needs_loopback
    def test_the_daemon_log_holds_no_secret(self):
        conn, store = self.daemon()
        conn.tick()
        conn.tick()
        data = self.read("login.toml")
        text = "".join(p.read_text(errors="replace") for p in Path(self.cfg.state_dir).glob("actions.log*"))
        for secret in (data["refresh_token"], login.bound(self.cfg, data["hub_url"])):
            self.assertNotIn(secret, text)
        store.close()

    @needs_loopback
    def test_a_notice_that_is_not_ready_is_said_in_words(self):
        import http.server

        from sampan import hubhttp

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = b'{"error":"notice-unavailable"}'
                self.send_response(503)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with self.assertRaises(TransportError) as cm:
            hubhttp.request_json(f"http://127.0.0.1:{srv.server_port}/x", method="POST", body={})
        self.assertIn("使用須知", str(cm.exception))

    # ---- the second review

    @needs_loopback
    def test_the_wait_and_the_poll_interval_have_a_ceiling(self):
        self.configure()
        self.idp.device_override = {"expires_in": 10**9, "interval": 10**6}
        self.idp.script = ["500"] * 100000  # the identity provider never answers properly
        ui = Ui(["同意"])
        self.assertEqual(login.log_in(self.cfg, ui), 2)
        self.assertLessEqual(max(ui.slept), login.MAX_INTERVAL)
        self.assertLessEqual(sum(ui.slept), login.MAX_LIFE + login.MAX_INTERVAL)
        self.assertIn("過期", ui.text)

    @needs_loopback
    def test_the_domain_line_is_the_origin_and_an_at_sign_is_refused(self):
        rc, ui = self.log_in(Ui(["同意"], opener_ok=False))
        self.assertIn(f"登入網域：{hp.origin(self.idp.url + '/activate')}", ui.text)
        login.logout(self.cfg, Ui())
        self.idp.device_override = {"verification_uri": "https://accounts.example.com@evil.example/activate"}
        rc, ui = self.log_in(Ui(["同意"]))
        self.assertEqual(rc, 2)
        self.assertIn("@", ui.text)
        self.assertEqual(ui.opened, [])

    def test_a_del_character_in_what_the_provider_sent_still_reads_back(self):
        text = login._toml({"refresh_token": "a\x7fb", "x": "ü"}).decode()
        self.assertEqual(tomllib.loads(text), {"refresh_token": "a\x7fb", "x": "ü"})

    def test_a_file_system_without_hard_links_still_gets_its_secret(self):
        os.unlink(self.dir / "machine.secret")
        with mock.patch("os.link", side_effect=OSError(errno.EPERM, "no")):
            value = login.secret(self.cfg, create=True)
        self.assertEqual((self.dir / "machine.secret").read_bytes(), value)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".machine")], [])
        os.unlink(self.dir / "machine.secret")
        with mock.patch("os.link", side_effect=OSError(errno.EIO, "disk")), self.assertRaises(login.LoginError):
            login.secret(self.cfg, create=True)

    @needs_loopback
    def test_a_mismatch_is_told_by_its_type_not_its_words(self):
        text = (self.dir / "login.toml").read_text().replace(self.server.url, "https://hub.example.com")
        (self.dir / "login.toml").write_text(text)
        self.assertIsInstance(login.problem(self.cfg), login.Mismatch)
        store = remote.open_store(self.cfg)
        write_key_once(self.cfg)
        conn, why = hubcmd.build_connector(self.cfg, FakeRunner(), store)
        store.close()
        self.assertIsNotNone(conn, why)

    @needs_loopback
    def test_declining_the_notice_says_the_sign_in_stays_and_what_to_do(self):
        login.logout(self.cfg, Ui())
        self.new_version()  # what the logout kept is of the old version: the notice has to be read again
        rc, ui = self.log_in(Ui(["no"]))
        self.assertEqual(rc, 3)
        self.assertTrue((self.dir / "login.toml").exists())
        self.assertIn("已登入", ui.text)
        self.assertIn("connect consent", ui.text)
        self.assertIn("connect logout", ui.text)


class OwnerGuardTest(unittest.TestCase):
    def pair(self):
        from tests.test_connect import two_nodes
        hub, clock, a, b = two_nodes()
        self.addCleanup(hub.close)
        b.conn.tick()
        a.send("desktop")
        a.conn.tick()
        from tests.hub_helpers import principal
        [item] = hub.fetch(principal("desktop"))
        return hub, b, item

    def test_an_envelope_of_another_owner_is_refused_after_one_more_hello(self):
        hub, b, item = self.pair()
        self.assertEqual(b.store.get("owner"), "self")
        for owner in ("o-other", None):
            item = {**item, "id": hp.new_id(), "stamp": {**item["stamp"], "owner": owner}}
            b.transport.extra_poll = [item]
            self.assertEqual(b.conn.pull()["rejected"], 0)
            self.assertTrue(b.conn.hello_due())
            b.conn.hello()
            b.transport.extra_poll = [item]
            self.assertEqual(b.conn.pull()["rejected"], 1)
        self.assertEqual(b.delivered, [])
        self.assertTrue(any("owner-mismatch" in line for line in b.logs))

    def test_the_owner_follows_each_hello_and_an_older_hub_without_one_is_not_checked(self):
        hub, b, item = self.pair()
        b.store.put("owner", "o-stale")
        b.transport.extra_poll = [item]
        b.conn.pull()
        b.conn.tick()
        self.assertEqual(b.store.get("owner"), "self")
        b.store.put("owner", "")
        b.transport.extra_poll = [item]
        self.assertEqual(b.conn.pull()["taken"], 1)


if __name__ == "__main__":
    unittest.main()
