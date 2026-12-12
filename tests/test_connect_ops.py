"""The client side of the operating work (0.29): how long it waits per state, what it records for doctor, new credentials
while it runs, the reason a signature is refused."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from sampan import hubcmd
from sampan import hubproto as hp
from sampan.hub.core import verification_code
from tests.hub_helpers import KEYS, LocalTransport, principal
from tests.test_connect import Node, two_nodes


class RetryDelayTest(unittest.TestCase):
    def test_each_state_waits_its_own_time_growing_to_a_ceiling(self):
        mid = lambda: 0.5  # noqa: E731  no jitter at 0.5
        self.assertEqual([hubcmd.retry_delay("active", n, mid) for n in (1, 2, 3, 7, 20)], [2, 4, 8, 60, 60])
        self.assertEqual([hubcmd.retry_delay("pending", n, mid) for n in (1, 2, 3, 9)], [15, 30, 60, 60])
        self.assertEqual([hubcmd.retry_delay("unsupported", n, mid) for n in (1, 2, 9)], [300, 600, 1800])
        self.assertEqual([hubcmd.retry_delay("revoked", n, mid) for n in (1, 2, 3, 9)], [600, 1200, 2400, 3600])

    def test_jitter_moves_a_wait_by_at_most_a_fifth_either_way(self):
        low, high = hubcmd.retry_delay("revoked", 1, lambda: 0.0), hubcmd.retry_delay("revoked", 1, lambda: 1.0)
        self.assertAlmostEqual(low, 480)
        self.assertAlmostEqual(high, 720)
        self.assertNotEqual(hubcmd.retry_delay("active", 3, lambda: 0.1), hubcmd.retry_delay("active", 3, lambda: 0.9))


class RecordsTest(unittest.TestCase):
    def test_a_pass_that_reaches_the_hub_writes_last_ok_and_clears_down_since(self):
        hub, clock, a, _ = two_nodes()
        a.transport.fail("hello", 1)
        a.conn.tick()
        self.assertTrue(a.store.get("down_since"))
        clock.advance(minutes=5)
        a.conn.tick()
        self.assertEqual(a.store.get("down_since"), "")
        self.assertEqual(a.store.get("last_ok"), hp.iso(clock()))

    def test_down_since_keeps_the_start_of_an_outage_not_its_latest_failure(self):
        hub, clock, a, _ = two_nodes()
        a.transport.fail("hello", 3)
        a.conn.tick()
        first = a.store.get("down_since")
        clock.advance(minutes=3)
        a.conn.tick()
        self.assertEqual(a.store.get("down_since"), first)

    def test_a_refusal_counts_as_reaching_the_hub(self):
        hub, clock, a, _ = two_nodes()
        hub.revoke("laptop")
        a.conn.tick()
        self.assertEqual(a.conn.state, "revoked")
        self.assertEqual(a.store.get("down_since", ""), "")
        self.assertTrue(a.store.get("last_ok"))

    def test_a_401_to_hello_is_not_a_good_pass_and_is_dated_from_the_first_one(self):
        hub, clock, a, _ = two_nodes()
        a.conn.tick()
        good = a.store.get("last_ok")
        self.assertTrue(good)
        clock.advance(minutes=5)
        a.transport.refuse("hello")
        a.conn._last_hello = None
        a.conn.tick()
        first = a.store.get("refused_401_since")
        self.assertEqual(first, hp.iso(clock()))
        self.assertEqual(a.store.get("last_ok"), good)  # not moved by a refusal of who we are
        clock.advance(minutes=3)
        a.conn._last_hello = None
        a.conn.tick()
        self.assertEqual(a.store.get("refused_401_since"), first)  # the start, not the latest
        self.assertEqual(a.store.get("last_ok"), good)

    def test_a_401_clears_down_since_the_hub_is_reachable(self):
        hub, clock, a, _ = two_nodes()
        a.transport.fail("hello", 1)
        a.conn.tick()
        self.assertTrue(a.store.get("down_since"))
        a.transport.refuse("hello")
        a.conn._last_hello = None
        a.conn.tick()
        self.assertEqual(a.store.get("down_since"), "")
        self.assertTrue(a.store.get("refused_401_since"))

    def test_a_pass_that_gets_through_clears_the_401(self):
        hub, clock, a, _ = two_nodes()
        a.transport.refuse("hello", n=1)
        a.conn.tick()
        self.assertTrue(a.store.get("refused_401_since"))
        clock.advance(minutes=1)
        a.conn.tick()
        self.assertEqual(a.store.get("refused_401_since"), "")
        self.assertEqual(a.store.get("last_ok"), hp.iso(clock()))

    def test_other_refusals_still_count_as_reaching_the_hub(self):
        hub, clock, a, _ = two_nodes()
        a.transport.refuse("hello", "revoked", n=1)
        a.conn.tick()
        self.assertEqual(a.store.get("refused_401_since", ""), "")
        self.assertTrue(a.store.get("last_ok"))

    def test_a_401_after_hello_for_a_signed_in_machine_is_the_legitimate_rehello_and_writes_nothing(self):
        hub, clock, a, _ = two_nodes()
        a.conn.commit = lambda: "c" * 8  # signed in: the hub may have forgotten the machine
        a.conn.tick()
        a.transport.refuse("poll", n=1)
        a.conn.tick()
        self.assertEqual(a.store.get("refused_401_since", ""), "")
        self.assertIsNone(a.conn._last_hello)  # the next pass says hello again

    def test_a_401_after_hello_for_a_credentials_toml_machine_is_the_hubs_refusal(self):
        hub, clock, a, _ = two_nodes()
        a.conn.tick()
        good = a.store.get("last_ok")
        clock.advance(seconds=20)  # no new hello is due: the 401 comes on the pull
        a.transport.refuse("poll", n=1)
        a.conn.tick()
        self.assertEqual(a.store.get("refused_401_since"), hp.iso(clock()))
        self.assertEqual(a.store.get("last_ok"), good)

    def test_the_clock_difference_from_the_hub_is_kept_and_sent(self):
        hub, clock, a, _ = two_nodes()
        a.conn.clock = lambda: clock() + timedelta(minutes=7)  # this machine runs 7 minutes ahead
        a.conn.hello()
        self.assertEqual(a.store.get("clock_skew_s"), "420")
        self.assertEqual(hub.skews()[("self", "laptop")], 420)

    def test_the_same_refusal_is_logged_once_not_at_every_retry(self):
        hub, clock, a, _ = two_nodes()
        hub.revoke("laptop")
        for _ in range(5):
            a.conn.tick()
        self.assertEqual(len([ln for ln in a.logs if ln.startswith("hello 被拒")]), 1)


class NewCredentialsTest(unittest.TestCase):
    def test_a_revoked_machine_comes_back_through_a_new_client_without_restarting(self):
        hub, clock, a, _ = two_nodes()
        old_transport = a.transport
        hub.revoke("laptop")
        a.conn.tick()
        self.assertEqual(a.conn.state, "revoked")
        a.conn.use_transport(LocalTransport(hub, principal("laptop2")))
        self.assertEqual(a.conn.state, "unknown")
        a.conn.tick()
        self.assertEqual(a.conn.state, "pending")
        self.assertEqual(a.conn.code, verification_code("id-laptop", "client-laptop2"))
        hub.approve("laptop", code=a.conn.code)
        a.conn.tick()
        self.assertEqual(a.conn.state, "active")
        self.assertIsNot(a.conn.transport, old_transport)
        self.assertTrue(any("憑證檔變了" in ln for ln in a.logs))

    def test_the_watcher_sees_a_changed_file_once_and_ignores_one_it_cannot_use(self):
        d = Path(tempfile.mkdtemp())
        cfg = NS(state_dir=d / "state", path=d / "config.toml", home=d)
        path = hubcmd.remote.credentials_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = 'hub_url = "https://hub.example.com"\ntoken_url = "https://idp.example.com/token"\nclient_id = "alice"\nclient_secret = "s"\n'
        path.write_text(body)
        path.chmod(0o600)
        changed = hubcmd.credentials_watcher(cfg, lambda: None, "0.29.0")
        self.assertIsNone(changed())  # the file the daemon started with
        path.write_text(body.replace("alice", "alice2"))
        self.assertIsNotNone(changed())
        self.assertIsNone(changed())  # once
        path.write_text(body)
        path.chmod(0o644)  # too open: not used, and not retried until it changes again
        self.assertIsNone(changed())
        self.assertIsNone(changed())


class FakeStop:
    """An Event that records how long the loop waited and stops it after `limit` waits."""

    def __init__(self, limit):
        self.waits, self.limit = [], limit

    def is_set(self):
        return len(self.waits) >= self.limit

    def wait(self, t=None):
        self.waits.append(t)
        return self.is_set()


class RunLoopTest(unittest.TestCase):
    def test_a_long_wait_ends_when_the_credentials_change(self):
        hub, clock, a, _ = two_nodes()
        hub.revoke("laptop")
        fresh = LocalTransport(hub, principal("laptop2"))
        calls = {"n": 0}

        def creds_changed():
            calls["n"] += 1
            return fresh if calls["n"] == 3 else None  # the loop's own look, then the second step of the wait
        stop = FakeStop(limit=4)
        cfg = NS(state_dir=Path(tempfile.mkdtemp()))
        with mock.patch.object(hubcmd.remote, "pump_inbound"), mock.patch.object(hubcmd.remote, "process_cancels"):
            hubcmd.run_loop(cfg, None, a.conn, a.store, stop=stop, creds_changed=creds_changed, rng=lambda: 0.5, clock=clock)
        self.assertIs(a.conn.transport, fresh)
        self.assertEqual(stop.waits[0], hubcmd.CREDS_CHECK_EVERY)  # a 10 minute wait is taken in short steps


class VerifyReasonTest(unittest.TestCase):
    def env(self, keys=KEYS, kid="k1"):
        e = hp.new_envelope("message", "id-desktop", "proj-a", "hi", now=hp.parse_time("2026-11-21T12:00:00Z"), from_session="p")
        return hp.sign(e, keys, kid, "id-laptop")

    def test_the_reason_tells_a_missing_key_from_a_wrong_signature(self):
        e = self.env()
        self.assertIsNone(hp.verify_reason(e, KEYS, "id-laptop"))
        self.assertTrue(hp.verify(e, KEYS, "id-laptop"))
        self.assertEqual(hp.verify_reason(e, {"k2": b"x" * 32}, "id-laptop"), "unknown-kid")
        self.assertEqual(hp.verify_reason(e, {"k1": b"z" * 32}, "id-laptop"), "bad-signature")
        self.assertEqual(hp.verify_reason({**e, "sig": None}, KEYS, "id-laptop"), "bad-signature")
        self.assertEqual(hp.verify_reason(e, KEYS, "id-other"), "bad-signature")
        self.assertFalse(hp.verify(e, {"k2": b"x" * 32}, "id-laptop"))

    def test_a_received_envelope_signed_with_an_unknown_key_is_refused_with_that_reason(self):
        hub, clock, a, b = two_nodes()
        other = Node(hub, clock, "desktop", keys={"k1": b"q" * 32})
        stamp_env = a.send("desktop")
        a.conn.tick()
        self.assertEqual(other.conn.tick()["pull"]["taken"], 0)
        self.assertTrue(stamp_env)
        e = a.conn.sign(hp.new_envelope("message", "id-desktop", "proj-a", "x", now=clock(), from_session="p"))
        e["stamp"] = {"sender_machine": "id-laptop"}
        e["sig"]["kid"] = "k9"
        self.assertEqual(b.conn._check_inbound(e), "unknown-kid")


if __name__ == "__main__":
    unittest.main()


class WatcherRobustnessTest(unittest.TestCase):
    def test_a_credentials_file_that_cannot_be_used_keeps_the_daemon_on_its_transport(self):
        d = Path(tempfile.mkdtemp())
        cfg = NS(state_dir=d / "state", path=d / "config.toml", home=d)
        path = hubcmd.remote.credentials_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        good = 'hub_url = "https://hub.example.com"\ntoken_url = "https://idp.example.com/token"\nclient_id = "a"\nclient_secret = "s"\n'
        path.write_text(good)
        path.chmod(0o600)
        changed = hubcmd.credentials_watcher(cfg, lambda: None, "0.29.0")
        changed()
        path.write_text(good.replace("https://hub.example.com", "http://hub.example.com"))  # plain http to a non-loopback host
        self.assertIsNone(changed())
        path.write_bytes(b"\xff\xfe not utf-8")
        path.chmod(0o600)
        self.assertIsNone(changed())
        path.write_text(good)
        path.chmod(0o600)
        self.assertIsNotNone(changed())  # and a good one is picked up after the bad ones

    def test_build_connector_reports_a_bad_credentials_file_instead_of_raising(self):
        d = Path(tempfile.mkdtemp())
        from tests.helpers import make_env
        cfg = make_env(d)
        path = hubcmd.remote.credentials_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe")
        path.chmod(0o600)
        conn, why = hubcmd.build_connector(cfg, None, None)
        self.assertIsNone(conn)
        self.assertIn("credentials.toml", why)
