"""How fast the connect daemon notices a message another process queued, or a reply that is ready (0.31.3).

The daemon is blocked inside a poll while it waits, so a message queued in the outbox waits for that poll to return. The
loop shortens the poll for a while after anything happened and lengthens it as it stays quiet. These tests run the real
run_loop on a fake clock: each poll advances the clock by the time it was asked to wait, so a minute of "requests" is
counted without sleeping."""
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from sampan import hubcmd, remote
from tests.hub_helpers import hub_with_machines
from tests.test_connect import Node

IDLE = hubcmd.IDLE_WAIT


class Stop:
    """A stop event on the fake clock: set once `end` has passed; a wait (the backoff between failed passes) moves the clock."""

    def __init__(self, clock, end):
        self.clock, self.end = clock, end

    def is_set(self):
        return self.clock() >= self.end

    def wait(self, step):
        self.clock.advance(seconds=step)
        return self.is_set()


class Sim:
    """One machine's daemon over a fake clock, with what other processes do (queue a message) scheduled by time."""

    def __init__(self, test, *, seconds):
        self.hub, self.clock, _ = hub_with_machines()
        self.node = Node(self.hub, self.clock, "laptop")
        self.t0 = self.clock()
        self.polls, self.sends, self.queued, self.todo = [], [], {}, []  # polls: (seconds since start, wait asked)
        transport = self.node.transport
        real_poll, real_send = transport.poll, transport.send

        def poll(wait=0):
            self.polls.append((self.elapsed(), wait))
            items = real_poll(wait)  # may raise: a failed request takes no time here, the loop's backoff does
            if not items:
                self.clock.advance(seconds=wait)  # the request stayed open for the whole wait
            self._run_due()
            return items

        def send(env):
            self.sends.append((self.elapsed(), env["id"]))
            return real_send(env)
        transport.poll, transport.send = poll, send
        self.end = seconds

    def elapsed(self):
        return (self.clock() - self.t0).total_seconds()

    def at(self, seconds, fn=None, **kw):
        """Another process queues a message `seconds` after the start (it happens while the daemon sits in a poll)."""
        self.todo.append((seconds, fn or (lambda: self.node.send("desktop", **kw))))

    def _run_due(self):
        for item in [x for x in self.todo if x[0] <= self.elapsed()]:
            self.todo.remove(item)
            env = item[1]()
            if env is not None:
                self.queued[env["id"]] = item[0]  # it was queued at the scheduled time, not when the poll returned

    def run(self):
        stop = Stop(self.clock, self.t0 + timedelta(seconds=self.end))
        hubcmd.run_loop(None, None, self.node.conn, self.node.store, stop=stop, clock=self.clock, rng=lambda: 0.5,
                        sleep=lambda s: None)
        return self

    def latency(self, env_id):
        """Seconds from the moment the message was queued to the request that sent it."""
        sent = next(t for t, i in self.sends if i == env_id)
        return sent - self.queued[env_id]

    def waits_between(self, lo, hi):
        return [w for t, w in self.polls if lo <= t < hi]


class PaceTest(unittest.TestCase):
    def test_the_wait_follows_the_time_since_the_last_event(self):
        now = {"t": datetime(2026, 12, 5, tzinfo=timezone.utc)}
        pace = hubcmd.Pace(lambda: now["t"])
        self.assertEqual(pace.wait(), IDLE)  # nothing has happened yet
        pace.poke()
        for age, want in ((0, 2), (59, 2), (60, 5), (299, 5), (300, IDLE), (5000, IDLE)):
            now["t"] = datetime(2026, 12, 5, tzinfo=timezone.utc) + timedelta(seconds=age)
            self.assertEqual(pace.wait(), want, age)
        pace.poke()  # a new event starts it over
        self.assertEqual(pace.wait(), 2)

    def test_the_idle_wait_is_the_ceiling(self):
        pace = hubcmd.Pace(lambda: datetime(2026, 12, 5, tzinfo=timezone.utc), idle=1)
        pace.poke()
        self.assertEqual(pace.wait(), 1)  # a caller that asked for a shorter wait is never made to wait longer


class WakeTest(unittest.TestCase):
    def test_idle_is_six_requests_a_minute(self):
        sim = Sim(self, seconds=600).run()
        self.assertEqual(set(w for _, w in sim.polls), {IDLE})
        self.assertTrue(58 <= len(sim.polls) <= 62, len(sim.polls))  # 6 a minute (the old 30 s wait made 2)

    def test_a_message_queued_while_idle_leaves_within_the_idle_wait(self):
        sim = Sim(self, seconds=200)
        sim.at(125.5)
        sim.run()
        [env_id] = sim.queued
        self.assertTrue(0 <= sim.latency(env_id) <= IDLE, sim.latency(env_id))

    def test_after_an_event_the_waits_shorten_then_decay(self):
        sim = Sim(self, seconds=700)
        sim.at(120)
        sim.run()
        [env_id] = sim.queued
        e = next(t for t, i in sim.sends if i == env_id)  # the pass that sent it is the event
        self.assertEqual(set(sim.waits_between(e, e + 60)), {2})
        self.assertEqual(set(sim.waits_between(e + 60, e + 300)), {5})
        self.assertEqual(set(sim.waits_between(e + 300, 700)), {IDLE})
        burst = len(sim.waits_between(e, e + 300))
        self.assertTrue(76 <= burst <= 80, burst)  # 30 at 2 s, then 48 at 5 s: about 78 requests for one event
        quiet = len(sim.waits_between(e + 300, e + 600))
        self.assertTrue(28 <= quiet <= 32, quiet)  # back to 6 a minute

    def test_a_message_leaves_sooner_the_more_recent_the_last_event(self):
        sim = Sim(self, seconds=1200)
        sim.at(100.5)   # idle: the longest wait
        sim.at(130.5)   # 30 s after the last event: 2 s
        sim.at(260.5)   # a bit over 2 min after: 5 s
        sim.at(700.5)   # 7 min after: idle again
        sim.run()
        by_time = sorted(sim.queued.items(), key=lambda kv: kv[1])
        limits = [IDLE, 2, 5, IDLE]
        for (env_id, at), limit in zip(by_time, limits):
            self.assertLessEqual(sim.latency(env_id), limit + 0.001, (at, sim.latency(env_id)))
        self.assertEqual(len(by_time), 4)

    def test_a_list_of_messages_nobody_answered_does_not_keep_the_polls_at_two_seconds(self):
        sim = Sim(self, seconds=900)
        sim.node.store.put(remote.OPEN, ["d1", "d2"])  # owed an answer from the start, and it never comes
        with mock.patch.object(remote, "pump_inbound", return_value=0):
            sim.run()
        self.assertEqual(set(w for _, w in sim.polls), {IDLE})

    def test_a_message_waiting_for_its_retry_does_not_pin_the_polls_either(self):
        sim = Sim(self, seconds=3600)
        sim.at(60)
        sim.node.transport.fail("send", 10 ** 6)  # every try fails; each one is a retry with a longer delay
        sim.run()
        waits = [w for _, w in sim.polls]
        run = longest = 0
        for w in waits:
            run = run + 1 if w == 2 else 0
            longest = max(longest, run)
        self.assertLessEqual(longest, 31)  # one attempt buys at most a minute at 2 s
        self.assertGreater(waits.count(IDLE), len(waits) / 2)

    def test_a_failing_pass_keeps_its_backoff_not_the_short_wait(self):
        sim = Sim(self, seconds=120)
        sim.at(30)
        sim.node.transport.fail("poll", 0)

        def break_polls():
            sim.node.transport.fail("poll", 3)
        sim.at(40, break_polls)
        sim.run()
        times = [t for t, _ in sim.polls if t >= 40]
        gaps = [round(b - a) for a, b in zip(times, times[1:4])]
        self.assertEqual(gaps[:3], [2, 4, 8])  # the daemon's own growing backoff, not a flat 2 s

    def test_a_message_that_came_in_is_an_event(self):
        sim = Sim(self, seconds=400)
        peer = Node(sim.hub, sim.clock, "desktop")

        def other_machine_sends():
            peer.send("laptop")
            peer.conn.tick()  # it reaches the hub; this machine's next poll takes it
        sim.at(100.5, other_machine_sends)
        sim.run()
        waits = [w for t, w in sim.polls if 100.5 <= t < 160]
        self.assertEqual(waits[0], IDLE)  # the poll that fetched it
        self.assertEqual(set(waits[1:]), {2})
        self.assertEqual(len(peer.store.outbox_pending()), 0)

    def test_a_receipt_or_reply_queued_by_the_pump_is_an_event(self):
        sim = Sim(self, seconds=400)
        fired = []

        def pump(*a, **kw):
            if sim.elapsed() >= 100 and not fired:
                fired.append(sim.elapsed())
                return 1
            return 0
        with mock.patch.object(remote, "pump_inbound", side_effect=pump):
            sim.run()
        t0 = fired[0]
        self.assertEqual(set(sim.waits_between(t0, t0 + 60)), {2})
        self.assertEqual(set(sim.waits_between(t0 + 60, t0 + 300)), {5})

    def test_the_list_of_open_messages_changing_is_an_event(self):
        sim = Sim(self, seconds=600)
        sim.at(100.5, lambda: sim.node.store.put(remote.OPEN, ["d1"]))
        with mock.patch.object(remote, "pump_inbound", return_value=0):
            sim.run()
        e = min(t for t, _ in sim.polls if t >= 100.5)  # the pass that saw the list change
        self.assertEqual(set(sim.waits_between(e, e + 60)), {2})
        self.assertEqual(set(sim.waits_between(e + 300, 600)), {IDLE})  # it decays although d1 stays open

    def test_a_backlog_at_start_is_sent_at_once_and_the_polls_start_short(self):
        sim = Sim(self, seconds=200)
        env = sim.node.send("desktop")
        sim.queued[env["id"]] = 0
        sim.run()
        self.assertLessEqual(sim.latency(env["id"]), 1)
        self.assertEqual(set(sim.waits_between(1, 60)), {2})  # (the very first poll was asked for before anything was sent)

    def test_a_retry_that_is_not_due_does_not_make_the_loop_send_again(self):
        sim = Sim(self, seconds=0)
        sim.node.send("desktop")
        sim.node.transport.fail("send", 1)
        with mock.patch.object(sim.node.conn, "send_outbox", wraps=sim.node.conn.send_outbox) as sending:
            hubcmd.run_loop(None, None, sim.node.conn, sim.node.store, stop=threading.Event(), once=True,
                            clock=sim.clock, rng=lambda: 0.5, sleep=lambda s: None)
        self.assertEqual(sending.call_count, 1)  # the pass's own; the one after the pump only runs for what is due
        self.assertEqual(len(sim.node.store.outbox_pending()), 1)  # still waiting for its retry


if __name__ == "__main__":
    unittest.main()
