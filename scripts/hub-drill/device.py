"""A signed-in person's machine, for the person drill (self-test only: stub tokens). Until `sampan connect login` exists
this speaks the hub's HTTP itself, with sampan's own functions for everything both sides must compute the same way.

  device.py DIR HUB_URL hello      register or check in, agreeing to the notice when asked; prints
                                   `RESULT hello status=<n> state=<s> error=<code> pcode=<p> code=<machine code> sent=<a code came back>`
  device.py DIR HUB_URL peers      `RESULT peers status=<n> error=<code> names=<a,b>`
  device.py DIR HUB_URL send ID    a message to the machine id ID: `RESULT send status=<n> error=<code>`

DIR is this machine's folder: `who` (two words: sub and machine name), `secret` and `notice` are kept there.
"""
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from sampan import hubproto as hp

DEVICE_CLIENT = "sampan-device"


class Machine:
    def __init__(self, folder, hub):
        self.folder, self.hub = Path(folder), hub
        self.sub, self.name = (self.folder / "who").read_text().split()
        self.id = f"id-{self.sub}-{self.name}"
        path = self.folder / "secret"
        if not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
                fh.write(secrets.token_bytes(32))
        self.key = hp.bound_key(path.read_bytes(), hub)
        seen = self.folder / "notice"
        self.notice = seen.read_text() if seen.exists() else ""

    def call(self, path, body=None):
        headers = {"User-Agent": hp.user_agent("drill"), "Authorization": f"Bearer stub.{DEVICE_CLIENT}.{self.sub}",
                   "X-Sampan-Machine": self.id, "X-Sampan-Machine-Key": self.key}
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.hub + path, data=data, headers=headers, method="GET" if data is None else "POST")
        try:
            with urllib.request.urlopen(request, timeout=15) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def hello(self):
        body = {"machine_id": self.id, "name": self.name, "version": "drill", "proto_min": hp.PROTO, "proto_max": hp.PROTO,
                "commit": hp.commit_of(self.key), "published": [{"session": "drill", "alias": "", "status": "idle"}]}
        status, answer = self.call("/v1/hello", body)
        if answer.get("error") == "consent-required" and "notice_text" in answer:
            self.notice = hp.notice_id(answer["notice_text"])  # the drill's user always agrees
            (self.folder / "notice").write_text(self.notice)
            status, answer = self.call("/v1/hello", {**body, "consent": {"notice": self.notice}})
        code = hp.mcode(hp.origin(self.hub), self.id, hp.commit_of(self.key), self.notice)
        print(f"RESULT hello status={status} state={answer.get('state', '-')} error={answer.get('error', '-')}"
              f" pcode={answer.get('pcode', '-')} code={code} sent={'code' in answer}")


def main(argv):
    machine = Machine(argv[0], argv[1])
    if argv[2] == "hello":
        machine.hello()
    elif argv[2] == "peers":
        status, answer = machine.call("/v1/peers")
        names = ",".join(f"{p['machine_id']}" for p in answer.get("peers", []))
        print(f"RESULT peers status={status} error={answer.get('error', '-')} names={names}")
    elif argv[2] == "send":
        env = hp.new_envelope("message", argv[3], "drill", "drill", now=datetime.now(timezone.utc), from_session="drill")
        status, answer = machine.call("/v1/send", env)
        print(f"RESULT send status={status} error={answer.get('error', '-')}")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
