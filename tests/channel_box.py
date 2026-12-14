"""Two people's machines and one hub, all in process: real dispatches, remote.db, connector, doorbell and inbox; tmux,
ps and the clock are fakes. alice's session is "web", bob's is "api"."""
import dataclasses
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sampan import channel, channel_remote, dispatch, inbox, remote, send
from sampan import hubproto as hp
from sampan.connect import Connector
from sampan.send import Caller
from sampan.status import State
from tests import test_send as ts
from tests.fakes import cp
from tests.helpers import make_env, status_row
from tests.hub_helpers import Clock, LocalTransport
from tests.hub_person import Device, enroll, person_hub

STARTED = "2026-10-26T08:00:00"
PS_LSTART = "Mon Oct 26 08:00:00 2026\n"


class Box:
    def __init__(self, case, hub, clock, who, session, n):
        self.hub, self.clock, self.who, self.session = hub, clock, who, session
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        self.cfg = make_env(Path(tmp.name))
        self.device = enroll(hub, Device(who), who)
        self.id = f"{n * 8}-0000-4000-8000-00000000000{n}"
        self.sid = f"{n * 8}-2222-3333-4444-555555555555"
        self.row = status_row(session, sid=self.sid, pane="%2", id=self.id)
        self.args = "claude --resume x"
        self.run = ts.tmux_runner()
        self.run.on(["tmux", "-u", "list-panes"], lambda a: cp(0, f"{session}\t%2\t100\tclaude\t/w\n"))
        self.run.on(["ps", "-A"], lambda a: cp(0, f"  100     1 S    zsh zsh\n  200   100 S    claude {self.args}\n"))
        self.run.on(["ps", "-o", "lstart="], cp(0, PS_LSTART))
        self.records = []
        self.mode("auto")
        self.store = remote.open_store(self.cfg, clock=clock)
        case.addCleanup(self.store.close)
        self.transport = LocalTransport(hub, self.device.who())
        self.logs = []
        hooks = remote.make_hooks(self.cfg, self.run, self.store, log=self.logs.append, now_fn=clock, status_fn=self.status_fn)
        self.conn = Connector(self.store, self.transport, hooks, machine_id=self.device.machine_id, machine_name=self.device.name,
                              version="0.33.0", keys={}, clock=clock, commit=lambda: hp.commit_of(self.device.key))
        self.beat()

    # ---------- the session ----------

    @property
    def caller(self):
        return Caller(self.session, "alice", "claude", "%2", id=self.id)

    def status_fn(self, cfg, run, snapshot_fn=None):
        return [self.row]

    def set_row(self, **changes):
        self.row = dataclasses.replace(self.row, **changes)

    def record(self, *recs):
        self.records += recs
        folder = self.cfg.profiles["alice"].projects_dir / "-w"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{self.sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in self.records))

    def mode(self, mode):
        self.record({"type": "user", "permissionMode": mode, "message": {"role": "user", "content": "hi"}})

    def beat(self, version="0.32.1.dev5;channel"):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.conn.execute("INSERT OR REPLACE INTO inboxes (session_id, nonce, agent, conversation, pid, started, version, at) "
                               "VALUES (?, 'n', 'claude', ?, ?, ?, ?, ?)",
                               (self.id, self.sid, os.getpid(), STARTED, version, self.clock().isoformat(timespec="seconds")))

    # ---------- the machine ----------

    def tick(self):
        return self.conn.tick()

    def refresh(self):
        """A hello and the channel list, whether or not they are due."""
        self.conn._last_hello = None
        return self.tick()

    def join(self, public=None, name="team", primary=""):
        self.refresh()  # the channel list a join reads its seat from
        seat = channel.cached(self.store, self.clock())["channels"][name]["seat"]
        self.store.bind(name, self.id, public or self.session, self.who, primary, seat=seat)
        self.refresh()

    def advance(self, cfg, run, did, *, sleep, restore=True, **kw):
        return send.advance(cfg, run, did, sleep=sleep, status_fn=self.status_fn, now=self.clock(), restore=restore)

    def pump(self):
        remote.pump_inbound(self.cfg, self.run, self.store, self.conn, sleep=lambda s: None, advance=self.advance, now_fn=self.clock)

    def send(self, to, message="hello", name="team"):
        return channel_remote.submit(self.cfg, self.run, self.caller, name, to, message, now=self.clock(), status_fn=self.status_fn)

    def take(self):
        return inbox.take(self.cfg, self.caller, rows=[self.row], now=self.clock(), run=self.run)

    def reply(self, did, text):
        return inbox.reply(self.cfg, self.caller, did, text, now=self.clock(), run=self.run, rows=[self.row])

    def end_turn(self, did, last_text="done for my owner only"):
        """The turn after the take ends: the receipt in the transcript, a last text, and two idle looks."""
        receipt = send.history(self.cfg, did)["deliveries"][-1]["id"]
        self.record({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": f"收據 {receipt}"}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": last_text}]}})
        self.clock.advance(seconds=20)
        self.beat()
        self.advance(self.cfg, self.run, did, sleep=lambda s: None)
        return self.advance(self.cfg, self.run, did, sleep=lambda s: None)

    def dispatches(self):
        return dispatch.load(self.cfg.state_dir)

    def get(self, did):
        return next(d for d in dispatch.load(self.cfg.state_dir, ids=[did]) if d.id == did)

    def inbound(self):
        return [d for d in self.dispatches() if channel.incoming(d)]

    def pasted(self):
        """Everything ever put into the session's prompt (what load-buffer read)."""
        out = []
        for c in self.run.calls:
            a = c["args"]
            if "load-buffer" in a:
                out.append(Path(a[-1]).read_text(encoding="utf-8"))
        return out


class Pair:
    def __init__(self, case):
        hub, clock, _ = person_hub(clock=Clock(datetime.now(timezone.utc).replace(microsecond=0)))
        case.addCleanup(hub.close)
        self.hub, self.clock = hub, clock
        self.alice = Box(case, hub, clock, "alice", "web", "a")
        self.bob = Box(case, hub, clock, "bob", "api", "b")
        hub.channel_create("team")
        hub.channel_add("team", "alice")
        hub.channel_add("team", "bob")
        self.alice.join()
        self.bob.join()
        self.alice.refresh()
        self.status = State

    def message(self, text="please check the build", to="@bob/api"):
        """alice sends; both machines move until bob has it queued and rung. The sender's dispatch."""
        d = self.alice.send(to, text)
        self.alice.tick()
        self.bob.tick()
        self.bob.pump()
        return d

    def settle(self):
        """What is owed goes both ways."""
        for _ in range(2):
            self.bob.pump()
            self.bob.tick()
            self.alice.tick()
