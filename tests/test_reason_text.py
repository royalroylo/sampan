"""Fixed reason codes are shown in Chinese; what is sent and stored stays the code."""
import unittest

from sampan import hubproto as hp
from sampan import send
from sampan.dispatch import Dispatch


def failed(reason):
    return Dispatch("d1", "a", "", "", "b", "claude", "alice", "t", "failed", "2026-12-01T00:00:00+00:00", reason=reason)


class ReasonTextTest(unittest.TestCase):
    def test_every_code_a_dispatch_can_fail_with_has_a_chinese_text(self):
        codes = (*hp.REASON_CODES, "unknown-target", "channel-paused", "channel-limit", "identity-changed",
                 "profile-changed", "reconsent")
        for code in codes:
            self.assertNotEqual(hp.reason_text(code), code, code)
        self.assertEqual(hp.reason_text("not-running"), "對方 session 沒在執行")
        self.assertEqual(hp.reason_text("not-joined"), "對方沒接上這個頻道")
        self.assertEqual(hp.reason_text("permission-mode"), "對方的權限模式不能接頻道")
        self.assertEqual(hp.reason_text("expired"), "已過期")
        self.assertEqual(hp.reason_text("other"), "其他原因")

    def test_an_older_record_already_in_chinese_or_an_unknown_code_is_shown_as_it_is(self):
        self.assertEqual(hp.reason_text("對方 session 沒在執行"), "對方 session 沒在執行")
        self.assertEqual(hp.reason_text("some-new-code"), "some-new-code")
        self.assertEqual(hp.reason_text(""), "")

    def test_the_codes_themselves_do_not_change(self):
        self.assertEqual(hp.REASON_CODES, ("not-running", "not-joined", "permission-mode", "expired", "other"))
        self.assertEqual(hp.reason_code("not-running"), "not-running")

    def test_the_notice_pasted_to_the_sender_is_in_chinese(self):
        self.assertIn("對方沒接上這個頻道", send.notice_text(failed("not-joined")))
        self.assertNotIn("not-joined", send.notice_text(failed("not-joined")))
        self.assertIn("沒有這個東西", send.notice_text(failed("沒有這個東西")))


if __name__ == "__main__":
    unittest.main()
