#!/bin/bash
# Host-side driver of the channel smoke: two people (alice, bob) in two containers, one hub in a third whose loopback
# they share (a --dev hub and plain http only ever listen there). Real tmux, `sampan connect`, `sampan mcp serve`,
# join at a terminal; the agent is fake-channel/claude. Nothing of the host is mounted.
# Walks: message and reply both ways; a session with permissions off; envelopes a taken-over hub could forge;
# then (0.34.1) a charter change with and without new consent, and archiving the channel.
# Usage: scripts/linux-smoke/channel.sh [git-ref]      (default: HEAD)
set -uo pipefail
ref="${1:-HEAD}"
repo="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
ctx="$(mktemp -d)"
cleanup() { docker rm -f zz-chan-alice zz-chan-bob zz-chan-hub >/dev/null 2>&1; rm -rf "$ctx"; }
trap cleanup EXIT
git -C "$repo" archive "$ref" | tar -x -C "$ctx"
docker build -q -t zz-sampan-linux-img -f "$ctx/scripts/linux-smoke/Dockerfile" "$ctx" || exit 1
docker rm -f zz-chan-alice zz-chan-bob zz-chan-hub >/dev/null 2>&1
fails=0
step() { printf '\n=== %s\n' "$*"; }
ok() { echo "  ok   $1"; }
bad() { echo "  FAIL $1"; fails=$((fails + 1)); }
expect() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
P='export PATH="$HOME/.local/bin:/usr/local/fake-bin:$PATH";'
in_() { local c="$1"; shift; docker exec "zz-chan-$c" bash -c "$P $*"; }
waitfor() {  # waitfor <seconds> <container> <command>: until the command succeeds
    local n="$1" c="$2"; shift 2
    for _ in $(seq "$n"); do in_ "$c" "$*" >/dev/null 2>&1 && return 0; sleep 1; done
    return 1
}

step "hub and the two machines"
docker run -d --name zz-chan-hub zz-sampan-linux-img sleep 3600 >/dev/null
for c in alice bob; do docker run -d --name "zz-chan-$c" --network container:zz-chan-hub zz-sampan-linux-img sleep 3600 >/dev/null; done
for c in hub alice bob; do
    in_ "$c" 'uv tool install --python 3.12 ~/src >/dev/null 2>&1' || bad "install on $c"
    in_ "$c" 'ln -sf "$(uv python find 3.12)" ~/.local/bin/python3'  # the image has no python3 on PATH
done
docker exec -d zz-chan-hub bash -c "$P bash ~/src/scripts/linux-smoke/channel-hub.sh > ~/hub.log 2>&1"
expect "hub answers" waitfor 60 hub 'curl -fsS http://127.0.0.1:8787/health'
for c in alice bob; do
    port=9001; [ "$c" = bob ] && port=9002
    in_ "$c" 'mkdir -p ~/.claude ~/work && sampan init --yes </dev/null >/dev/null 2>&1'
    in_ "$c" "sampan machine --name box-$c >/dev/null"
    in_ "$c" 'cp ~/src/scripts/linux-smoke/fake-channel/claude ~/.local/bin/claude'
    in_ "$c" "(sleep 3; echo y; sleep 12; echo 同意) | script -qec 'sampan connect login --hub http://127.0.0.1:8787 --issuer http://127.0.0.1:$port --client-id sampan-device --no-open' /dev/null > ~/login.log 2>&1"
done

step "the administrator approves both and makes a channel"
H='sampan hub'; D='--db ~/hub.db'
for c in alice bob; do
    code=$(in_ "$c" "grep -oE '[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}' ~/login.log | tail -1")
    read -r pref pcode < <(in_ hub "$H people --json $D" | python3 -c 'import json,sys; p=[x for x in json.load(sys.stdin) if x["state"]=="pending"][0]; print("#%d %s"%(p["ref"],p["pcode"]))')
    mref=$(in_ hub "$H machines --json $D" | python3 -c "import json,sys; print('#%d'%[m['ref'] for m in json.load(sys.stdin) if m['name']=='box-$c'][0])")
    in_ hub "$H people approve '$pref' --code '$pcode' --handle $c --and-first-machine '$mref' --machine-code '$code' $D" || { bad "approve $c"; in_ "$c" 'cat ~/login.log'; }
done
in_ hub "printf 'be kind\n' > ~/charter.txt && $H channel create team --charter-file ~/charter.txt $D && $H channel add team alice $D && $H channel add team bob $D"
for c in alice bob; do docker exec -d "zz-chan-$c" bash -c "$P sampan connect > ~/connect.log 2>&1"; done
expect "alice sees the channel" waitfor 90 alice 'sampan channel list | grep -q "^team"'
expect "bob sees the channel" waitfor 90 bob 'sampan channel list | grep -q "^team"'

[ "$fails" = 0 ] || { echo "setup failed, stopping here"; in_ alice 'cat ~/login.log | tail -15; tail -n 5 ~/connect.log ~/.local/state/sampan/actions.log'; in_ hub 'tail -10 ~/hub.log'; exit "$fails"; }

step "one session each, joined by its person at a terminal"
for c in alice bob; do
    s=web; [ "$c" = bob ] && s=api  # (the host's bash may be 3.2: no associative arrays)
    in_ "$c" "cd ~/work && FAKE_NAME=$c sampan new $s claude:$(in_ "$c" "sed -n 's/^\[profiles\.\(.*\)\]/\1/p' ~/.config/sampan/config.toml | head -1") ~/work >/dev/null 2>&1" || bad "new session $c"
    in_ "$c" "tmux set-environment -g FAKE_NAME $c"
    sleep 8
    in_ "$c" "tmux send-keys -t $s 'hello' Enter"; sleep 3
    in_ "$c" "(sleep 3; echo yes) | script -qec 'sampan channel join team $s' /dev/null > ~/join.log 2>&1"
    expect "$c joined" in_ "$c" 'grep -q 已接上 ~/join.log' || in_ "$c" 'cat ~/join.log ~/mcp.err'
    expect "$c was shown the risks and the charter" in_ "$c" 'grep -q "hub 管理者讀得到明文" ~/join.log && grep -q "│ be kind" ~/join.log'
done
expect "alice sees bob's session" waitfor 90 alice 'sampan channel list | grep -q "@bob　api"'
expect "bob sees alice's session" waitfor 90 bob 'sampan channel list | grep -q "@alice　web"'

[ "$fails" = 0 ] || { echo "join failed, stopping here"; for c in alice bob; do in_ "$c" 'cat ~/join.log; tail -n 5 ~/mcp.err ~/.local/state/sampan/actions.log; sampan channel list'; done; exit "$fails"; }

step "1. alice -> bob and the reply back"
in_ alice "tmux send-keys -t web 'CHSEND team @bob/api ping-from-alice' Enter"
expect "bob's agent took it, quoted, with the source line" waitfor 90 bob 'grep -q "│ ping-from-alice" ~/taken.log && grep -q "來自 @alice/web（另一個人的 agent" ~/taken.log'
expect "alice has the reply, quoted, saying who it is from" waitfor 90 alice \
    'id=$(sampan dispatches --all | grep "^[0-9a-f]\{4\} .*頻道 team @bob/api" | head -1 | cut -c1-4); out=$(sampan dispatches show $id); grep -q "@bob/api 的回覆" <<<"$out" && grep -q "│ answer from bob" <<<"$out"'
expect "the text was never pasted into bob's prompt" in_ bob '! grep -rq ping-from-alice ~/.fake-claude-received'
step "1b. bob -> alice and back"
in_ bob "tmux send-keys -t api 'CHSEND team @alice ping-from-bob' Enter"
expect "alice's agent took it" waitfor 90 alice 'grep -q "│ ping-from-bob" ~/taken.log'
expect "bob has the reply" waitfor 90 bob \
    'id=$(sampan dispatches --all | grep "^[0-9a-f]\{4\}  *api .*@alice" | head -1 | cut -c1-4); sampan dispatches show $id | grep -q "│ answer from alice"'

step "4. permissions off"
in_ bob 'echo bypassPermissions > ~/.fake-claude-mode'
in_ bob "tmux send-keys -t api 'switched' Enter"; sleep 3
in_ alice "tmux send-keys -t web 'CHSEND team @bob/api while-bypassed' Enter"
expect "alice is told permission-mode" waitfor 90 alice 'sampan dispatches --all | grep while -q; sampan dispatches --all | grep -q 對方的權限模式不能接頻道'
expect "it never reached bob" in_ bob '! grep -q while-bypassed ~/taken.log'
in_ bob "tmux send-keys -t api 'CHSEND team @alice/web from-bypass' Enter"
expect "bob cannot send either" waitfor 30 bob 'grep -q "channel_send ERROR.*bypassPermissions" ~/tools.log'
expect "join is refused" in_ bob "sampan channel leave team api >/dev/null; (echo yes) | script -qec 'sampan channel join team api' /dev/null | grep -q bypassPermissions"
in_ bob 'echo auto > ~/.fake-claude-mode'
in_ bob "tmux send-keys -t api 'back' Enter"; sleep 3
in_ bob "(sleep 3; echo yes) | script -qec 'sampan channel join team api' /dev/null >/dev/null 2>&1"
expect "back to auto: joined again" waitfor 90 alice 'sampan channel list | grep -q "@bob　api"'

step "5. what a taken-over hub could forge"
bob_id=$(in_ bob "sed -n 's/^id = \"\(.*\)\"/\1/p' ~/.config/sampan/machine.toml")
sid=$(in_ bob "python3 -c 'import sqlite3,os; print(sqlite3.connect(os.path.expanduser(\"~/.local/state/sampan/remote.db\")).execute(\"select session_id from channel_bindings\").fetchone()[0])'")
before=$(in_ bob "sampan dispatches --all | wc -l")
docker exec -i zz-chan-hub /home/tester/.local/bin/python3 - "$bob_id" "$sid" <<'PY'
import os, sqlite3, sys, uuid
from datetime import datetime, timedelta, timezone
bob, sid = sys.argv[1:]
db = sqlite3.connect(os.path.expanduser("~/hub.db"), timeout=10)
owner = db.execute("select owner from machines where machine_id=?", (bob,)).fetchone()[0]
now = datetime.now(timezone.utc)
iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
def forge(name, **kw):
    row = {"id": str(uuid.uuid4()), "kind": "message", "from_session": "x", "owner": owner, "sender_owner": owner,
           "to_machine": bob, "to_session": sid, "created": iso(now), "expires": iso(now + timedelta(hours=47)),
           "state": "queued", "body": "FORGED-" + name, "body_len": 10, "size": 10, "stamped_at": iso(now), "hub": 0, **kw}
    db.execute("insert into envelopes(%s) values(%s)" % (",".join(row), ",".join("?" * len(row))), tuple(row.values()))
forge("self", channel="team", sender_person="bob", sender_public="web", to_person="bob", to_public="api")
forge("unjoined", channel="team", sender_person="alice", sender_public="web", to_person="bob", to_public="api",
      to_session="11111111-1111-4111-8111-111111111111")
forge("unsigned", from_machine=bob, from_name="box-bob", to_session="api")
db.commit()
PY
in_ bob 'sampan hub publish api >/dev/null'
expect "all three were refused by bob's machine" waitfor 90 hub 'test "$(python3 -c "import sqlite3,os; print(sqlite3.connect(os.path.expanduser(\"~/hub.db\")).execute(\"select count(*) from envelopes where state=\x27rejected\x27 and from_session=\x27x\x27\").fetchone()[0])")" = 3'
expect "nothing of them became a dispatch" test "$(in_ bob "sampan dispatches --all | wc -l")" = "$before"
expect "nothing of them reached the session" in_ bob '! grep -rq FORGED ~/taken.log ~/.fake-claude-received'
in_ bob 'grep 拒收 ~/.local/state/sampan/actions.log | tail -3'

step "6a. the charter changes (members agree again)"
in_ hub "printf 'second charter\n' > ~/charter2.txt"
out=$(in_ hub "$H channel charter team --charter-file ~/charter2.txt $D"); grep -q 重新同意 <<<"$out" && ok "the administrator was told members must agree again" || bad "charter output"
expect "the hub shows no joined session for either member" in_ hub "$H channel show team $D | grep -c 還沒接上 | grep -qx 2"
expect "the hub shows the new charter" in_ hub "$H channel show team $D | grep -q 'second charter'"
for c in alice bob; do
    expect "$c's machine dropped the old join" waitfor 90 "$c" '! sampan channel list | grep -q "本機"'
done
in_ alice "tmux send-keys -t web 'CHSEND team @bob/api after-charter' Enter"; sleep 5
expect "an old session sends nothing through" in_ bob '! grep -q after-charter ~/taken.log'
for c in alice bob; do
    s=web; [ "$c" = bob ] && s=api
    in_ "$c" "(sleep 3; echo yes) | script -qec 'sampan channel join team $s' /dev/null > ~/join.log 2>&1"
    expect "$c was shown the new charter and joined again" in_ "$c" 'grep -q "│ second charter" ~/join.log && grep -q 已接上 ~/join.log'
done
expect "alice sees bob's session again" waitfor 90 alice 'sampan channel list | grep -q "@bob　api"'
out=$(in_ hub "$H audit $D"); grep -q channel-charter-changed <<<"$out" && ok "the audit trail has the change" || bad "audit line"
expect "the audit trail does not hold the charter text" in_ hub "! $H audit $D | grep -q 'second charter'"

step "6b. a typo fix without new consent"
in_ hub "printf 'second charter!\n' > ~/charter3.txt"
out=$(in_ hub "$H channel charter team --charter-file ~/charter3.txt --no-reconsent $D"); grep -q 不會重新同意 <<<"$out" && ok "the administrator was told" || bad "no-reconsent output"
sleep 20
expect "the joins stand" in_ alice 'sampan channel list | grep -q "本機.*已接上"'
in_ alice "tmux send-keys -t web 'CHSEND team @bob/api after-typo' Enter"
expect "and a message still goes through" waitfor 90 bob 'grep -q "│ after-typo" ~/taken.log'

step "6c. the channel is archived"
out=$(in_ hub "$H channel archive team $D"); grep -q 已封存 <<<"$out" && ok "archived" || bad "archive output"
expect "list leaves it out" in_ hub "! $H channel list $D | grep -q '^team'"
expect "list --all marks it" in_ hub "$H channel list --all $D | grep -q 'team（已封存）'"
expect "show still works" in_ hub "$H channel show team $D | grep -q 'second charter'"
expect "archiving twice is no error" in_ hub "$H channel archive team $D | grep -q 已經封存"
expect "add is refused" in_ hub "! $H channel add team alice $D"
expect "the name cannot be created again" in_ hub "! $H channel create team $D"
for c in alice bob; do
    expect "$c's machine no longer has the channel" waitfor 90 "$c" '! sampan channel list | grep -q "^team"'
done
in_ alice "tmux send-keys -t web 'CHSEND team @bob/api after-archive' Enter"; sleep 5
expect "nothing goes through an archived channel" in_ bob '! grep -q after-archive ~/taken.log'

echo
if [ "$fails" = 0 ]; then echo "channel smoke: all passed"; else
    echo "channel smoke: $fails FAILED"
    for c in alice bob; do echo "--- $c"; in_ "$c" 'tail -n 20 ~/connect.log ~/tools.log ~/mcp.err; tail -n 30 ~/.local/state/sampan/actions.log; sampan dispatches --all; sampan channel list'; done
    echo "--- hub"; in_ hub 'tail -20 ~/hub.log'
fi
exit "$fails"
