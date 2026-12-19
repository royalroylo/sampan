"""The usage notice and the sign-in (0.34.3): declining it is exit 3 with the sign-in kept, a logout keeps the agreement for
the same account only, and none of it leaves a consent-mismatch entry at the hub (the one case that still does is a
machine waiting for approval that has no notice version kept)."""
import tempfile
import tomllib
from pathlib import Path
from unittest import mock

from sampan import hubproto as hp
from sampan import login
from tests.loopback import needs_loopback
from tests.test_login import Case, Ui  # noqa: F401


def mismatches(hub):
    return [a for a in hub.audit_log(limit=1000) if a["action"] == "consent-mismatch"]


class Base(Case):
    def new_version(self, label="v2"):
        path = Path(tempfile.mkdtemp()) / f"{label}.txt"
        path.write_text(f"{label} words\n")
        self.hub.set_notice(str(path), label)

    def kept(self):
        path = self.dir / login.KEPT_FILE
        return tomllib.loads(path.read_text()) if path.exists() else None


class DeclineTest(Base):
    @needs_loopback
    def test_declining_keeps_the_sign_in_and_the_way_out_is_consent_which_leaves_no_mismatch(self):
        rc, ui = self.log_in(Ui(["no"]))
        self.assertEqual(rc, 3)
        self.assertTrue((self.dir / "login.toml").exists())
        for needle in ("帳號已登入", "還沒同意使用須知", "sampan connect consent", "sampan connect logout"):
            self.assertIn(needle, ui.text)
        self.assertEqual(self.hub.people(), [])  # nothing was registered
        self.assertEqual(login.consent(self.cfg, Ui(["同意"])), 0)
        self.assertEqual(mismatches(self.hub), [])
        self.assertEqual(len(self.hub.machines()), 1)
        self.assertIsNone(self.read("login.toml").get("consent_pending"))  # the flag is gone once agreed

    @needs_loopback
    def test_no_terminal_is_declining_too_and_consent_says_3_when_it_has_to_ask(self):
        rc, _ui = self.log_in(Ui(tty=False))
        self.assertEqual(rc, 3)
        ui = Ui(tty=False)
        self.assertEqual(login.consent(self.cfg, ui), 3)
        self.assertEqual(ui.asked, [])
        self.assertEqual(login.consent(self.cfg, Ui(["no"])), 3)

    @needs_loopback
    def test_other_errors_after_the_sign_in_stay_2(self):
        self.configure()
        with mock.patch("sampan.login._hello", side_effect=hp.ProtoError("unauthorized")):
            rc, ui = self.log_in()
        self.assertEqual(rc, 2)
        self.assertIn("401", ui.text)
        self.assertIsNone(self.read("login.toml").get("consent_pending"))

    def test_a_notice_that_cannot_be_shown_is_still_an_error_2(self):
        self.configure()
        with mock.patch("sampan.login.checked_notice", return_value=None):
            rc, _ui = self.log_in()
        self.assertEqual(rc, 2)

    def test_a_flag_is_cleared_by_leaving_it_out_not_by_writing_false(self):
        text = login._toml({"a": "x", "consent_pending": None}).decode()
        self.assertEqual(tomllib.loads(text), {"a": "x"})
        self.assertEqual(tomllib.loads(login._toml({"flag": False}).decode()), {"flag": "False"})  # why None is used


class PendingFlagTest(Base):
    @needs_loopback
    def test_the_flag_goes_as_soon_as_a_hello_succeeds_even_when_the_agreement_was_given_elsewhere(self):
        self.assertEqual(self.log_in(Ui(["no"]))[0], 3)
        self.assertEqual(self.read("login.toml").get("consent_pending"), "1")
        with mock.patch("sampan.login._hello", return_value={"state": "active"}):  # the hub knows this person agreed
            self.assertEqual(login.consent(self.cfg, Ui([])), 0)
        self.assertNotIn("consent_pending", self.read("login.toml"))
        self.assertFalse(any("還沒同意使用須知" in t for _l, t, _h in self.hubcheck_lines()))

    def hubcheck_lines(self):
        from sampan import hubcheck
        with mock.patch("sampan.hubcheck._running", return_value=False), mock.patch("sampan.login.logged_in", return_value=True):
            return hubcheck.client_checks(self.cfg, self.runner(), now=login_now(), platform="linux", sampan_path="/x/sampan")

    def runner(self):
        from tests.fakes import FakeRunner
        return FakeRunner()


def login_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


class KeptTest(Base):
    @needs_loopback
    def test_the_same_account_signing_in_again_agrees_to_nothing_and_leaves_no_mismatch(self):
        self.assertEqual(self.log_in()[0], 0)
        notice = self.read("login.toml")["notice"]
        login.logout(self.cfg, Ui())
        self.assertEqual(self.kept()["notice"], notice)
        self.assertEqual(oct((self.dir / login.KEPT_FILE).stat().st_mode & 0o777), "0o600")
        rc, ui = self.log_in(Ui([]))  # nobody to ask
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(ui.asked, [])
        self.assertEqual(self.read("login.toml")["notice"], notice)
        self.assertIsNone(self.kept())  # used: gone
        self.assertEqual(mismatches(self.hub), [])
        self.assertEqual(len([a for a in self.hub.audit_log(limit=1000) if a["action"] == "consent-accepted"]), 1)

    @needs_loopback
    def test_another_account_never_gets_the_kept_notice(self):
        self.assertEqual(self.log_in()[0], 0)
        login.logout(self.cfg, Ui())
        self.idp.sub = "sub-bob"
        rc, ui = self.log_in(Ui(["同意"]))  # (this hub then refuses bob on alice's machine id: not what is tested)
        self.assertTrue(ui.asked)  # the notice was put in front of bob, not carried over from alice
        self.assertEqual(self.read("login.toml")["account_label"], "bob")
        self.assertIsNone(self.kept())

    @needs_loopback
    def test_signing_in_as_another_account_without_a_logout_does_not_carry_the_notice_either(self):
        self.assertEqual(self.log_in()[0], 0)
        self.idp.sub = "sub-bob"
        with mock.patch("sampan.login.register", side_effect=login.ConsentDeclined("x")):
            rc, _ui = self.log_in(Ui())
        self.assertEqual(rc, 3)
        now = self.read("login.toml")
        self.assertEqual(now["account_label"], "bob")
        self.assertNotIn("notice", now)  # alice's agreement stays alice's
        self.assertNotIn("consented_at", now)

    @needs_loopback
    def test_the_same_account_without_a_logout_keeps_its_notice(self):
        self.assertEqual(self.log_in()[0], 0)
        notice = self.read("login.toml")["notice"]
        rc, ui = self.log_in(Ui([]))
        self.assertEqual((rc, ui.asked), (0, []))
        self.assertEqual(self.read("login.toml")["notice"], notice)
        self.assertEqual(mismatches(self.hub), [])

    @needs_loopback
    def test_a_kept_notice_of_another_hub_is_dropped_and_not_used(self):
        self.assertEqual(self.log_in()[0], 0)
        login.logout(self.cfg, Ui())
        path = self.dir / login.KEPT_FILE
        path.write_text(path.read_text().replace(self.server.url, "https://other-hub.example.com"))
        rc, ui = self.log_in(Ui(["同意"]))
        self.assertEqual(rc, 0, ui.text)
        self.assertTrue(ui.asked)
        self.assertIsNone(self.kept())

    @needs_loopback
    def test_a_new_version_after_a_logout_is_asked_not_carried(self):
        self.assertEqual(self.log_in()[0], 0)
        login.logout(self.cfg, Ui())
        self.new_version()
        rc, ui = self.log_in(Ui(["同意"]))
        self.assertEqual(rc, 0, ui.text)
        self.assertIn("v2 words", ui.text)
        self.assertEqual(mismatches(self.hub), [])  # the hub asked (consent-required), nobody guessed

    def test_a_logout_of_a_sign_in_that_agreed_to_nothing_keeps_nothing(self):
        self.log_in(Ui(["no"]))
        login.logout(self.cfg, Ui())
        self.assertIsNone(self.kept())

    def test_the_account_test(self):
        a = {"hub_url": "https://hub.example.com/x", "sub": "s1", "account_label": "alice"}
        same = login.same_account
        self.assertTrue(same(a, "https://hub.example.com", "s1", "other-name"))  # both have a subject: it decides
        self.assertFalse(same(a, "https://hub.example.com", "s2", "alice"))
        self.assertTrue(same({**a, "sub": None}, "https://hub.example.com", "s9", "alice"))  # no subject kept: the label
        self.assertFalse(same({**a, "sub": None, "account_label": "bob"}, "https://hub.example.com", "s9", "alice"))
        self.assertFalse(same({**a, "sub": None, "account_label": ""}, "https://hub.example.com", "", ""))  # nothing to compare
        self.assertFalse(same(a, "https://another.example.com", "s1", "alice"))  # another hub
        self.assertFalse(same(None, "https://hub.example.com", "s1", "alice"))


class AskTheHubFirstTest(Base):
    def sent(self):
        """The consent each hello carried, in order (None: no consent field)."""
        out = []
        real = login._hello

        def spy(link, cfg, ui, consent=None):
            out.append(consent)
            return real(link, cfg, ui, consent=consent)
        return out, mock.patch("sampan.login._hello", spy)

    @needs_loopback
    def test_consent_on_a_machine_that_agreed_says_so_and_sends_no_agreement(self):
        self.assertEqual(self.log_in()[0], 0)
        out, patch = self.sent()
        ui = Ui([])
        with patch:
            self.assertEqual(login.consent(self.cfg, ui), 0)
        self.assertEqual(out, [None])
        self.assertIn("已經同意過", ui.text)
        self.assertEqual((ui.asked, mismatches(self.hub)), ([], []))

    @needs_loopback
    def test_a_machine_the_hub_knows_with_no_notice_kept_is_told_it_is_recorded_and_sends_nothing(self):
        self.assertEqual(self.log_in()[0], 0)
        self.approve()
        login.logout(self.cfg, Ui())
        (self.dir / login.KEPT_FILE).unlink()  # a logout of 0.34.2: nothing was kept
        out, patch = self.sent()
        ui = Ui([])
        with patch:
            rc, _ = self.log_in(ui)
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(out, [None])
        self.assertIn("hub 已記錄", ui.text)
        self.assertIn("已核准", ui.text)
        self.assertNotIn("notice", self.read("login.toml"))
        self.assertEqual(mismatches(self.hub), [])
        # and connect consent on it: the same
        ui = Ui([])
        self.assertEqual(login.consent(self.cfg, ui), 0)
        self.assertEqual(mismatches(self.hub), [])

    @needs_loopback
    def test_the_one_case_left_a_machine_waiting_for_approval_with_no_notice_kept_still_asks_for_it(self):
        self.assertEqual(self.log_in()[0], 0)  # registered, not approved
        login.logout(self.cfg, Ui())
        (self.dir / login.KEPT_FILE).unlink()
        out, patch = self.sent()
        ui = Ui(["同意"])
        with patch:
            rc, _ = self.log_in(ui)
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(out[:2], [None, ""])  # the known limit: the notice is asked for with an empty agreement
        self.assertEqual(len(out), 3)  # and then agreed to for real
        self.assertEqual(len(mismatches(self.hub)), 1)
        self.assertTrue(self.read("login.toml")["notice"])
        self.assertIn("機器驗證碼", ui.text)

    @needs_loopback
    def test_a_new_machine_is_asked_to_read_it_and_the_first_hello_carries_no_agreement(self):
        out, patch = self.sent()
        with patch:
            rc, ui = self.log_in(Ui(["同意"]))
        self.assertEqual(rc, 0, ui.text)
        self.assertEqual(out, [None, hp.notice_id(self.hub.current_notice()["text"])])
        self.assertEqual(mismatches(self.hub), [])


class WordsTest(Base):
    @needs_loopback
    def test_logout_warns_that_the_persons_other_machines_may_need_to_sign_in_again(self):
        self.log_in()
        ui = Ui()
        self.assertEqual(login.logout(self.cfg, ui), 0)
        self.assertIn("同一個人的其他機器可能也要重新登入", ui.text)
        ui = Ui()
        login.logout(self.cfg, ui)  # nothing to log out of: no warning for nothing
        self.assertNotIn("其他機器", ui.text)

    @needs_loopback
    def test_the_browser_line_names_no_open_for_machines_without_one(self):
        rc, ui = self.log_in(Ui(["同意"], platform="darwin"))
        self.assertEqual(rc, 0)
        self.assertIn("--no-open", ui.text)
        self.assertIn("WSL", ui.text)
        self.assertIn("SSH", ui.text)
        self.assertIn("已在瀏覽器開啟", ui.text)
