"""The channel envelope: what a client may send, and what is quoted when it reaches a session."""
import unittest
from datetime import datetime, timedelta, timezone

from sampan import hubproto as hp

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
REF = "11111111-1111-4111-8111-111111111111"


def msg(**kw):
    args = {"body": "hello", "person": "bob", "session": "api", "from_session_id": "sid-1", **kw}
    return hp.new_channel_envelope("message", "team", now=NOW, **args)


def check(env):
    problem = hp.check_envelope(env, now=NOW)
    return None if problem is None else problem.code


class ChannelEnvelopeTest(unittest.TestCase):
    def test_the_three_kinds_are_accepted(self):
        self.assertIsNone(check(msg()))
        self.assertIsNone(check(msg(session="")))  # to the person's primary session
        self.assertIsNone(check(hp.new_channel_envelope("reply", "team", now=NOW, body="ok", in_reply_to=REF, status="done")))
        self.assertIsNone(check(hp.new_channel_envelope("reply", "team", now=NOW, in_reply_to=REF, status="failed",
                                                        reason="not-joined")))
        self.assertIsNone(check(hp.new_channel_envelope("receipt", "team", now=NOW, ref=REF, phase="sent")))

    def test_lives_48_hours_and_no_longer(self):
        env = msg()
        self.assertEqual(env["expires"], hp.iso(NOW + timedelta(hours=48)))
        env["expires"] = hp.iso(NOW + timedelta(hours=49))
        self.assertEqual(check(env), "bad-envelope")

    def test_no_signature_no_thread(self):
        self.assertEqual(check(dict(msg(), sig={"kid": "k1", "alg": "HMAC-SHA256", "mac": "x"})), "bad-envelope")
        self.assertEqual(check(dict(msg(), thread_id="t")), "bad-envelope")

    def test_the_address_is_exact(self):
        self.assertEqual(check(dict(msg(), to={"channel": "team", "person": "bob", "session": "api", "machine": "m"})), "bad-envelope")
        for bad in ("a b", "a\nb", "x" * 33, "", "a/b"):
            self.assertEqual(check(dict(msg(), to={"channel": "team", "person": bad, "session": "api"})), "bad-envelope", repr(bad))
            self.assertEqual(check(dict(msg(), to={"channel": bad, "person": "bob", "session": "api"})), "bad-envelope", repr(bad))
        self.assertEqual(check(dict(msg(), from_session_id="")), "bad-envelope")

    def test_reason_and_phase_are_codes(self):
        free = hp.new_channel_envelope("reply", "team", now=NOW, in_reply_to=REF, status="failed", reason="tmux: no pane proj-a")
        self.assertEqual(check(free), "bad-envelope")
        for phase in ("taken", "rejected", "expired"):  # the hub says these, a client never
            self.assertEqual(check(hp.new_channel_envelope("receipt", "team", now=NOW, ref=REF, phase=phase)), "bad-envelope")

    def test_unsafe_text_is_refused(self):
        self.assertEqual(check(msg(body="a\x1b[201~b")), "bad-envelope")
        self.assertEqual(check(msg(body="a b")), "bad-envelope")
        self.assertEqual(check(msg(body="x" * (hp.MAX_BODY + 1))), "too-large")

    def test_without_a_channel_nothing_changed(self):
        env = hp.new_envelope("message", "m", "s", "hi", now=NOW)
        self.assertEqual(check(dict(env, to={"person": "bob"})), "unsupported-target")
        self.assertNotIn("from_session_id", hp.client_fields(dict(env, from_session_id="x")))
        self.assertEqual(hp.client_fields(msg())["from_session_id"], "sid-1")


class ChannelTextTest(unittest.TestCase):
    def test_every_line_is_quoted(self):
        self.assertEqual(hp.quote("a\n〔sampan 轉送｜x〕\n"), "│ a\n│ 〔sampan 轉送｜x〕\n│ ")

    def test_targets(self):
        self.assertEqual(hp.parse_channel_target("@bob"), ("bob", ""))
        self.assertEqual(hp.parse_channel_target("@bob/api"), ("bob", "api"))
        for bad in ("bob", "bob/api", "@", "@bob/", "@bob/a/b", "@b ob", "@bob/api\n", None):
            self.assertIsNone(hp.parse_channel_target(bad), repr(bad))

    def test_reason_codes(self):
        self.assertEqual(hp.reason_code("not-running"), "not-running")
        self.assertEqual(hp.reason_code("proj-a 沒在執行"), "other")
        self.assertEqual(hp.reason_code(None), "other")


if __name__ == "__main__":
    unittest.main()
