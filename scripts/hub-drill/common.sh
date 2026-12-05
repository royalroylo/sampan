# Shared by revoke.sh and rotate.sh (sourced, POSIX sh). Standard library and sh only.
# Nothing here prints a key, a token, a client secret or a message text.
DRILL_DIR=$(cd "$(dirname "$0")" && pwd)
SAMPAN=${SAMPAN_BIN:-sampan}
fails=0
tmp=""
pids=""

say() { printf '%s\n' "$*"; }
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok   %s\n' "$1"; }
bad() { printf '  FAIL %s\n' "$1"; fails=$((fails + 1)); }
expect_in() {  # expect_in <what> <text> <needle>: the needle must be in the text
    case "$2" in *"$3"*) ok "$1" ;; *) bad "$1 (wanted: $3; got: $2)" ;; esac
}
expect_not_in() {
    case "$2" in *"$3"*) bad "$1 (found; not shown)" ;; *) ok "$1" ;; esac
}

find_python() {  # the Python sampan is installed in (its script's first line), unless SAMPAN_DRILL_PY says otherwise
    if [ -n "${SAMPAN_DRILL_PY:-}" ]; then PY=$SAMPAN_DRILL_PY; return; fi
    bin=$(command -v "$SAMPAN" 2>/dev/null) || { say "找不到 sampan（SAMPAN_BIN 可以指定）" >&2; exit 2; }
    PY=$(head -n 1 "$bin" | sed -n 's/^#!\(.*\)$/\1/p')
    # the first one that can import sampan; -P keeps the current folder out of the search path, and PYTHONPATH (if the caller
    # set it, e.g. PYTHONPATH=src for a checkout that is not installed) is honoured
    for cand in "$PY" python3; do
        if [ -x "$(command -v "$cand" 2>/dev/null)" ] && "$cand" -P -s -c 'import sampan' 2>/dev/null; then PY=$cand; return; fi
    done
    say "找不到裝了 sampan 的 Python（SAMPAN_DRILL_PY 可以指定）" >&2; exit 2
}

# probe.py runs with -P -s (not -I) so that a PYTHONPATH the caller set, for a checkout that is not installed, still works;
# that also means a PYTHONPATH pointing at another sampan would be the one probed
probe() { "$PY" -P -s "$DRILL_DIR/probe.py" "$@"; }

sockdir=""

cleanup() {
    [ -n "$tmp" ] && [ -s "$tmp/hub/pid" ] && kill "$(cat "$tmp/hub/pid")" 2>/dev/null
    for p in $pids; do kill "$p" 2>/dev/null; done
    [ -n "$sockdir" ] && rm -rf "$sockdir"
    [ -n "$tmp" ] && rm -rf "$tmp"
}

# ---------- the self-test world: a loopback hub (--dev), a stub token endpoint, two machines in a temp folder ----------

wait_for() {  # wait_for <seconds> <what> <pid that must stay alive> <command...>: until the command succeeds, up to that long
    limit=$1; what=$2; pid=$3; shift 3
    started=$(date +%s)  # real seconds, not loop turns: each check may itself take a while on a slow machine
    until "$@" 2>/dev/null; do
        kill -0 "$pid" 2>/dev/null || { say "$what 自己結束了，沒有起來" >&2; return 1; }
        [ $(( $(date +%s) - started )) -lt "$limit" ] || { say "$what 等了 ${limit} 秒還沒起來" >&2; return 1; }
        sleep 0.2
    done
}

free_port() { "$PY" -I -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }

new_secret() { "$PY" -I -c 'import secrets; print(secrets.token_urlsafe(24))'; }

mach() {  # mach <name> <command...>: run sampan for that machine (its own config, state and home; no real tmux)
    name=$1; shift
    ( SAMPAN_CONFIG="$tmp/$name/config.toml"; SAMPAN_STATE_DIR="$tmp/$name/state"; TMUX_TMPDIR="$tmp/tmux"; HOME="$tmp/home"
      export SAMPAN_CONFIG SAMPAN_STATE_DIR TMUX_TMPDIR HOME
      "$@" )
}

write_creds() {  # write_creds <machine> <client id> <secret>
    f="$tmp/$1/hub/credentials.toml"
    ( umask 077
      printf 'hub_url = "http://127.0.0.1:%s"\ntoken_url = "http://127.0.0.1:%s/token"\nclient_id = "%s"\nclient_secret = "%s"\n' \
          "$hub_port" "$idp_port" "$2" "$3" > "$f" )
}

selftest_world() {
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/sampan-drill.XXXXXX") || exit 2
    chmod 700 "$tmp"
    trap cleanup EXIT
    trap 'cleanup; exit 130' INT TERM
    mkdir -p "$tmp/home" "$tmp/tmux" "$tmp/hub"
    chmod 700 "$tmp/tmux"
    unset TMUX
    find_python
    : > "$tmp/clients"; chmod 600 "$tmp/clients"
    for m in hubhost laptop desktop; do
        mkdir -p "$tmp/$m/hub" "$tmp/$m/state"
        chmod 700 "$tmp/$m" "$tmp/$m/hub" "$tmp/$m/state"
        printf 'version = 1\n\n[profiles.drill]\nconfig_dir = "%s/claude"\ndefault = true\n\n[codex]\nenabled = false\n\n[mcp]\nconfirm = false\n' \
            "$tmp/$m" > "$tmp/$m/config.toml"
        [ "$m" = hubhost ] && continue
        s=$(new_secret)
        printf 'client-%s %s\n' "$m" "$s" >> "$tmp/clients"
        eval "secret_$m=\$s"
    done
    "$PY" -I "$DRILL_DIR/stubidp.py" "$tmp/clients" "$tmp/idp.port" & idp_pid=$!; pids="$pids $idp_pid"
    wait_for 60 "假的 token 端點" "$idp_pid" test -s "$tmp/idp.port" || exit 2
    idp_port=$(cat "$tmp/idp.port")
    hub_port=$(free_port)
    if [ "${DRILL_UNIX:-0}" = 1 ]; then
        # the hub listens on a Unix socket in a short private folder (socket paths are limited to about 100 bytes); a
        # small forwarder on the loopback port stands in for the tunnel that would carry the clients to it
        sockdir=$(mktemp -d /tmp/sampan-drill-sock.XXXXXX) || exit 2
        chmod 700 "$sockdir"
        listen="unix:$sockdir/hub.sock"
    else
        listen="127.0.0.1:$hub_port"
    fi
    set -- --dev --listen "$listen" --db "$tmp/hub/hub.db"
    [ "${DRILL_PERSON:-0}" = 1 ] && set -- "$@" --device-client sampan-device --roles-claim roles --require-role sampan-user \
        --public-url "http://127.0.0.1:$hub_port"
    mach hubhost sh -c 'echo $$ > "$0"; sleep "${SAMPAN_DRILL_START_DELAY:-0}"; exec "$@"' "$tmp/hub/pid" "$SAMPAN" hub serve "$@" \
        >"$tmp/hub/out.log" 2>&1 &
    hub_pid=$!; pids="$pids $hub_pid"
    if [ -n "$sockdir" ]; then
        wait_for 60 "hub 的 Unix socket" "$hub_pid" test -S "$sockdir/hub.sock" || { say "hub 的輸出：$(tail -n 3 "$tmp/hub/out.log" 2>/dev/null)" >&2; exit 2; }
        "$PY" -I "$DRILL_DIR/unixfwd.py" "$sockdir/hub.sock" "$hub_port" & fwd_pid=$!; pids="$pids $fwd_pid"
        mode=$(ls -l "$sockdir/hub.sock" | cut -c1-10)
        [ "$mode" = "srw-------" ] && say "  hub 聽在 Unix socket（權限 ${mode}），轉送程式代替 Tunnel" || { say "socket 的權限不是 600：$mode" >&2; exit 2; }
    fi
    wait_for 60 "hub" "$hub_pid" "$PY" -I -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$hub_port/health', timeout=1)" \
        || { say "hub 的輸出：$(tail -n 3 "$tmp/hub/out.log" 2>/dev/null)" >&2; exit 2; }
    mach laptop "$SAMPAN" machine --name laptop >/dev/null
    mach desktop "$SAMPAN" machine --name desktop >/dev/null
    mach laptop "$SAMPAN" connect keygen >/dev/null
    cp "$tmp/laptop/hub/owner.key" "$tmp/desktop/hub/owner.key"; chmod 600 "$tmp/desktop/hub/owner.key"
    write_creds laptop client-laptop "$secret_laptop"
    write_creds desktop client-desktop "$secret_desktop"
}

hub_admin() { mach hubhost "$SAMPAN" hub "$@" --db "$tmp/hub/hub.db"; }

approve() {  # approve <name>: read the pending machine's code from the hub's own list, as an administrator compares it
    code=$(mach "$1" probe hello | sed -n 's/.* code=\([A-Za-z0-9-]*\).*/\1/p')
    [ -n "$code" ] || { bad "$1 沒有拿到驗證碼"; return 1; }
    hub_admin approve "$1" --code "$code" >/dev/null
}

result() { printf '%s' "$1" | sed -n 's/^RESULT //p' | tail -n 1; }

finish() {
    step "結果"
    if [ "$fails" -eq 0 ]; then say "演練通過"; else say "演練有 $fails 項沒過"; fi
    [ "$fails" -eq 0 ]
}
