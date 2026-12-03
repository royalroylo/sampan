"""What the drills ask of a machine, through sampan's own code (run with the Python sampan is installed in).

  probe.py hello          say hello as this machine and print `RESULT hello state=<state> ms=<n>` (what the hub answered and
                          how long that one call took)
  probe.py ping TO_DIR    send one signed message from this machine to the machine in TO_DIR, take it there, and print
                          `RESULT ping delivered kid=<kid>` or `RESULT ping rejected reason=<code>` or
                          `RESULT ping undelivered state=<state of the receiver>`

This machine is the one the environment names (SAMPAN_CONFIG, SAMPAN_STATE_DIR) as for any sampan command; TO_DIR is the
folder that holds the other machine's config.toml and `state`. Nothing secret is printed: no key, no token, no message text.
"""
import os
import sys
import time
from datetime import datetime, timezone


def load(folder=None):
    """This machine's config (folder None: the one the environment names, as for any sampan command), or the machine kept
    in `folder` (config.toml and state/ inside it)."""
    from sampan import paths
    from sampan.config import load_config
    env = os.environ if folder is None else {"SAMPAN_CONFIG": os.path.join(folder, "config.toml"),
                                             "SAMPAN_STATE_DIR": os.path.join(folder, "state")}
    return load_config(paths.config_path(env), state_dir=paths.state_dir(env))


def build(cfg, log):
    from sampan import machine, remote
    from sampan.connect import Connector, Hooks, load_keys
    from sampan.hubhttp import load_credentials, transport_from_credentials
    got = []
    hooks = Hooks(deliver_local=lambda env: got.append(env) or "drill", apply_receipt=lambda e: None, apply_reply=lambda e: None,
                  published_status=lambda: [{"session": "drill", "alias": "", "status": "idle"}], log=log.append)
    creds = load_credentials(remote.credentials_path(cfg))
    if isinstance(creds, str):
        raise SystemExit(f"credentials: {creds}")
    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    store = remote.open_store(cfg)
    own = machine.load_or_create(cfg.path)
    keys = load_keys(remote.key_path(cfg))
    conn = Connector(store, transport_from_credentials(creds, clock=clock, version="drill"), hooks, machine_id=own.id,
                     machine_name=own.name, version="drill", keys=keys, kid=sorted(keys)[0] if keys else "k1", clock=clock,
                     key_path=remote.key_path(cfg))
    if "k1" in keys:
        conn.kid = "k1"
    return conn, store, got, own


def hello():
    cfg, log = load(), []
    conn, store, _, _ = build(cfg, log)
    start = time.monotonic()
    try:
        conn.hello()
    except Exception:  # noqa: BLE001  a refusal still tells the state (revoked, pending)
        pass
    ms = int((time.monotonic() - start) * 1000)
    code = f" code={conn.code}" if conn.state == "pending" and conn.code else ""
    print(f"RESULT hello state={conn.state} ms={ms}{code}")
    store.close()


def ping(to_dir):
    from sampan import hubproto as hp
    sender_log, receiver_log = [], []
    a, astore, _, _ = build(load(), sender_log)
    b, bstore, got, bown = build(load(to_dir), receiver_log)
    a.tick()
    b.tick()  # hello at the receiver, so the hub knows it
    if a.state != "active":
        print(f"RESULT ping undelivered state={a.state}")
    elif b.state != "active":
        print(f"RESULT ping undelivered state={b.state}")
    else:
        env = a.sign(hp.new_envelope("message", bown.id, "drill", "drill", now=a.clock(), from_session="drill"))
        astore.outbox_add(env, "")
        a.tick()
        out = b.tick()
        reasons = [line.rsplit("：", 1)[-1] for line in receiver_log if "拒收信封" in line]
        if got:
            print(f"RESULT ping delivered kid={got[-1]['sig']['kid']}")
        elif reasons:
            print(f"RESULT ping rejected reason={reasons[-1]}")
        else:
            print(f"RESULT ping undelivered state={out.get('state')}")
    astore.close()
    bstore.close()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "hello":
        hello()
    elif len(sys.argv) == 3 and sys.argv[1] == "ping":
        ping(sys.argv[2])
    else:
        raise SystemExit(__doc__)
