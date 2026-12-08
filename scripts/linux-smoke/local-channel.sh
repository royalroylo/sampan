#!/bin/bash
# Host-side driver of the local channel smoke: ONE machine (one container), two Claude profiles (alice and bob), one
# session in each, a fake agent (fake-channel/claude) with a real `sampan mcp serve`. No hub. Real tmux, join at a terminal.
# Walks: the consent screen; message and reply both ways without any approval; one reply only; a session with
# permissions off; a paused channel; a member that left; join refused without a terminal.
# Usage: scripts/linux-smoke/local-channel.sh [git-ref]      (default: HEAD)
set -uo pipefail
ref="${1:-HEAD}"
repo="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
ctx="$(mktemp -d)"
cleanup() { docker rm -f zz-lchan >/dev/null 2>&1; rm -rf "$ctx"; }
trap cleanup EXIT
git -C "$repo" archive "$ref" | tar -x -C "$ctx"
docker build -q -t zz-sampan-linux-img -f "$ctx/scripts/linux-smoke/Dockerfile" "$ctx" || exit 1
docker rm -f zz-lchan >/dev/null 2>&1
fails=0
step() { printf '\n=== %s\n' "$*"; }
ok() { echo "  ok   $1"; }
bad() { echo "  FAIL $1"; fails=$((fails + 1)); }
expect() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
P='export PATH="$HOME/.local/bin:/usr/local/fake-bin:$PATH";'
in_() { docker exec zz-lchan bash -c "$P $*"; }
waitfor() {  # waitfor <seconds> <command>: until the command succeeds
    local n="$1"; shift
    for _ in $(seq "$n"); do in_ "$*" >/dev/null 2>&1 && return 0; sleep 1; done
    return 1
}
type_() { in_ "tmux send-keys -t $1 '$2' Enter"; }  # type a line into a session's (fake) agent

step "one machine, two profiles"
docker run -d --name zz-lchan zz-sampan-linux-img sleep 3600 >/dev/null
in_ 'uv tool install --python 3.12 ~/src >/dev/null 2>&1' || bad "install"
in_ 'ln -sf "$(uv python find 3.12)" ~/.local/bin/python3'
in_ 'mkdir -p ~/.claude ~/.claude-bob ~/work && sampan init --yes </dev/null >/dev/null 2>&1'
in_ 'printf "\n[profiles.bob]\nconfig_dir = \"~/.claude-bob\"\nlabel = \"bob@example.com\"\n" >> ~/.config/sampan/config.toml'
in_ 'cp ~/src/scripts/linux-smoke/fake-channel/claude ~/.local/bin/claude'
alice_p=$(in_ "sed -n 's/^\[profiles\.\(.*\)\]/\1/p' ~/.config/sampan/config.toml | head -1")
for s in web api; do
    p=$alice_p; [ "$s" = api ] && p=bob
    in_ "cd ~/work && sampan new $s claude:$p ~/work >/dev/null 2>&1" || bad "new session $s"
done
sleep 8
for s in web api; do type_ "$s" hello; done
sleep 3
expect "the two sessions are registered under two profiles" in_ 'sampan status | grep -q web && sampan status | grep -q api'

step "a channel, made and joined at a terminal"
expect "no join without a terminal" in_ '! sampan local-channel create team </dev/null >/dev/null 2>&1'
in_ "script -qec 'sampan local-channel create team' /dev/null > ~/create.log 2>&1"
expect "created" in_ 'grep -q 已建立 ~/create.log'
for s in web api; do
    in_ "(sleep 3; echo yes) | script -qec 'sampan local-channel join team $s' /dev/null > ~/join-$s.log 2>&1"
    expect "$s joined" in_ "grep -q 已接上 ~/join-$s.log" || in_ "cat ~/join-$s.log ~/mcp.err"
done
expect "the screen says consent is only a guard" in_ 'grep -q "同意只是防呆" ~/join-web.log'
expect "the screen has the risks word for word" in_ 'grep -q "頻道內其他成員的 agent 可以把文字送進你的 session，不用你核准" ~/join-web.log'
expect "no join without a terminal" in_ '! sampan local-channel join team web </dev/null >/dev/null 2>&1'
[ "$fails" = 0 ] || { echo "setup failed, stopping here"; in_ 'tail -n 20 ~/mcp.err ~/.local/state/sampan/actions.log; sampan local-channel list'; exit "$fails"; }

step "1. web -> api and the reply back, with no approval"
type_ web 'LSEND team api ping-from-web'
expect "api's agent took it, quoted, with the local source line" waitfor 90 'grep -q "│ ping-from-web" ~/taken.log && grep -q "同一台機器上的另一個 session「web」" ~/taken.log'
expect "web has the reply, with a source line" waitfor 90 \
    'id=$(sampan dispatches --all | grep "^[0-9a-f]\{4\} .*ping-from-web\|^[0-9a-f]\{4\}  *web " | head -1 | cut -c1-4); sampan dispatches show $id | grep -q "│ answer from api"'
expect "the text was never pasted into api's prompt" in_ '! grep -rh ping-from-web ~/.fake-claude-received | grep -v "^LSEND"'
step "1b. api -> web"
type_ api 'LSEND team web ping-from-api'
expect "web's agent took it" waitfor 90 'grep -q "│ ping-from-api" ~/taken.log'

step "2. permissions off"
in_ 'echo bypassPermissions > ~/.fake-claude-mode'
type_ api 'switched'; sleep 3
type_ web 'LSEND team api while-bypassed'
expect "web is refused (permission-mode)" waitfor 60 'grep -q "local_channel_send ERROR.*permission-mode" ~/tools.log'
expect "it never reached api" in_ '! grep -q while-bypassed ~/taken.log'
in_ 'echo auto > ~/.fake-claude-mode'
type_ api 'back'; sleep 3

step "3. a paused channel"
in_ 'sampan local-channel pause team >/dev/null'
type_ web 'LSEND team api while-paused'
expect "refused while paused" waitfor 60 'grep -q "local_channel_send ERROR.*暫停" ~/tools.log'
expect "the members stay paused after the channel is resumed" in_ \
    "(sleep 2; echo yes) | script -qec 'sampan local-channel resume team' /dev/null >/dev/null 2>&1; sampan local-channel list | grep -q 暫停中"
in_ "(sleep 3; echo yes; sleep 2; echo '') | script -qec 'sampan local-channel join team web --resume' /dev/null >/dev/null 2>&1"
in_ "(sleep 3; echo yes; sleep 2; echo '') | script -qec 'sampan local-channel join team api --resume' /dev/null >/dev/null 2>&1"
type_ web 'LSEND team api after-resume'
expect "after each resumed on its own, it goes" waitfor 90 'grep -q "│ after-resume" ~/taken.log'

step "4. a member that left"
in_ 'sampan local-channel leave team api >/dev/null'
type_ web 'LSEND team api after-leave'
expect "web is refused: api is not in the channel" waitfor 60 'grep -q "local_channel_send ERROR.*沒有成員" ~/tools.log'
type_ api 'LSEND team web from-outside'
expect "api is refused: not joined" waitfor 60 'grep -q "local_channel_send ERROR.*not-joined" ~/tools.log'
expect "nothing of either reached a session" in_ '! grep -q "after-leave\|from-outside" ~/taken.log'

echo
if [ "$fails" = 0 ]; then echo "local channel smoke: all passed"; else
    echo "local channel smoke: $fails FAILED"
    in_ 'tail -n 20 ~/tools.log ~/mcp.err; tail -n 30 ~/.local/state/sampan/actions.log; sampan dispatches --all; sampan local-channel list'
fi
exit "$fails"
