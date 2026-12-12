#!/bin/sh
# Drill: two people with machines of the same names register, are approved, cannot see each other, and one is revoked.
#   person.sh --self-test        a throwaway hub (--dev) with the person flow on, all in a temp folder
#   person.sh --self-test --unix the same with the hub on a Unix socket and a small forwarder in place of a tunnel
# Standard library and sh only. It never prints a key, a token, a client secret or a message text.
. "$(dirname "$0")/common.sh"

usage() { say "usage: person.sh --self-test [--unix]" >&2; exit 2; }

device() {  # device <folder> <command...>
    d=$1; shift
    "$PY" -P -s "$DRILL_DIR/device.py" "$tmp/$d" "http://127.0.0.1:$hub_port" "$@"
}

field() { printf '%s' "$1" | sed -n "s/.* $2=\([^ ]*\).*/\1/p"; }

ref_of() {  # ref_of <owner/name or pending, name>: the newest pending machine's #ref with that name
    hub_admin machines | grep " $1　pending" | tail -n 1 | sed -n 's/^#\([0-9]*\) .*/\1/p'
}

enroll() {  # enroll <folder> <handle>: the person and that machine, with the code "the user sent"
    r=$(result "$(device "$1" hello)")
    expect_in "$2 登記後是等核准的人" "$r" "state=person-pending"
    expect_in "$2 的 hello 回應不帶機器碼" "$r" "sent=False"
    pref=$(hub_admin people | grep "　$2　pending\|　-　pending　$2　" | tail -n 1 | sed -n 's/^#\([0-9]*\)　.*/\1/p')
    mref=$(ref_of "pending/laptop")
    out=$(hub_admin people approve "#$pref" --code "$(field "$r" pcode)" --handle "$2" --and-first-machine "#$mref" \
        --machine-code 0000-0000-0000-0000)
    expect_in "$2 的機器碼打錯：不核准" "$out" "碼不符"
    hub_admin people approve "#$pref" --code "$(field "$r" pcode)" --handle "$2" --and-first-machine "#$mref" \
        --machine-code "$(field "$r" code)" >/dev/null
    r=$(result "$(device "$1" hello)")
    expect_in "$2 核准後 active" "$r" "state=active"
}

self_test() {
    DRILL_PERSON=1
    selftest_world
    for d in alice-laptop alice-desktop bob-laptop; do
        mkdir -p "$tmp/$d"; chmod 700 "$tmp/$d"
        printf '%s %s\n' "${d%-*}" "${d#*-}" > "$tmp/$d/who"
    done

    step "兩個人各登記一台同名的機器"
    enroll alice-laptop alice
    enroll bob-laptop bob

    step "alice 的第二台"
    r=$(result "$(device alice-desktop hello)")
    expect_in "已核准的人的新機器仍要核准" "$r" "state=pending"
    mref=$(hub_admin machines | grep "/desktop　pending" | sed -n 's/^#\([0-9]*\) .*/\1/p')
    hub_admin approve "#$mref" --code "$(field "$r" code)" >/dev/null
    expect_in "核准後 active" "$(result "$(device alice-desktop hello)")" "state=active"

    step "隔離"
    r=$(result "$(device alice-laptop peers)")
    expect_in "alice 看得到自己的另一台" "$r" "id-alice-desktop"
    expect_not_in "alice 看不到 bob" "$r" "id-bob"
    r=$(result "$(device bob-laptop peers)")
    expect_not_in "bob 看不到 alice" "$r" "id-alice"
    expect_in "alice 送不到 bob 的機器" "$(result "$(device alice-laptop send id-bob-laptop)")" "error=unknown-target"
    expect_in "alice 送得到自己的另一台" "$(result "$(device alice-laptop send id-alice-desktop)")" "status=202"
    out=$(hub_admin revoke laptop)
    expect_in "同名的兩台：只給名稱不會撤銷任何一台" "$out" "不只一台"

    step "撤銷 alice"
    hub_admin people revoke alice >/dev/null
    for d in alice-laptop alice-desktop; do
        expect_in "$d 被拒" "$(result "$(device $d peers)")" "error=revoked"
    done
    expect_in "bob 不受影響" "$(result "$(device bob-laptop peers)")" "status=200"
    audit=$(hub_admin audit)
    expect_in "稽核有同意記錄" "$audit" "consent-accepted"
    expect_in "稽核有撤銷人" "$audit" "person-revoked"
    real_client
    finish
}

real_client() {  # the real `sampan connect login` on a terminal, against the same hub (a checkout's tests/hub_idp.FakeIdp)
    step "真的 client：不同意（exit 3）、用 connect consent 同意並核准、登出再登入；稽核沒有 consent-mismatch"
    if ! "$PY" -P -s "$DRILL_DIR/fakeidp.py" --check 2>/dev/null; then
        say "  （略過：找不到 tests/hub_idp，只有 checkout 才有）"; return
    fi
    "$PY" -P -s "$DRILL_DIR/fakeidp.py" "$tmp/fakeidp.ports" sub-carol & pids="$pids $!"; idp2=$!
    wait_for 60 "假的身分提供者" "$idp2" test -s "$tmp/fakeidp.ports" || { bad "身分提供者沒有起來"; return; }
    carol_port=$(sed -n 's/^sub-carol //p' "$tmp/fakeidp.ports")
    mkdir -p "$tmp/carol/hub" "$tmp/carol/state"; chmod 700 "$tmp/carol" "$tmp/carol/hub" "$tmp/carol/state"
    printf 'version = 1\n\n[profiles.drill]\nconfig_dir = "%s/carol/claude"\ndefault = true\n\n[codex]\nenabled = false\n\n[mcp]\nconfirm = false\n' \
        "$tmp" > "$tmp/carol/config.toml"
    mach carol "$SAMPAN" machine --name carol-laptop >/dev/null
    carol_login() {  # carol_login <what to type at the notice>; each login waits for the provider's 5 s poll
        mach carol "$PY" -P -s "$DRILL_DIR/ptyrun.py" "$tmp/carol/login.log" --on 'y/N' y --on 'I agree）>' "$1" -- \
            "$SAMPAN" connect login --hub "http://127.0.0.1:$hub_port" --issuer "http://127.0.0.1:$carol_port" \
            --client-id sampan-device --no-open
    }
    carol_login no; rc=$?
    [ "$rc" = 3 ] && ok "不同意：exit 3" || { bad "不同意應該是 exit 3，實際 $rc"; tail -n 12 "$tmp/carol/login.log" >&2; }
    expect_in "不同意：登入留著、說明下一步" "$(cat "$tmp/carol/login.log")" "sampan connect consent"
    mismatch=$(hub_admin audit --event consent-mismatch)
    [ -z "$mismatch" ] && ok "不同意後稽核沒有 consent-mismatch" || bad "不同意後稽核有 consent-mismatch"
    mach carol "$PY" -P -s "$DRILL_DIR/ptyrun.py" "$tmp/carol/consent.log" --on 'I agree）>' 同意 -- "$SAMPAN" connect consent; rc=$?
    [ "$rc" = 0 ] && ok "之後用 connect consent 同意：登記完成" || bad "connect consent 同意應該是 exit 0，實際 $rc"
    mismatch=$(hub_admin audit --event consent-mismatch)
    [ -z "$mismatch" ] && ok "connect consent 之後稽核沒有 consent-mismatch" || bad "connect consent 之後稽核有 consent-mismatch"
    set -- $(hub_admin people --json | "$PY" -I -c 'import json,sys; p=[x for x in json.load(sys.stdin) if x["state"]=="pending"][0]; print("#%d %s"%(p["ref"],p["pcode"]))')
    pref=$1; pcode=$2
    mref=$(hub_admin machines --json | "$PY" -I -c 'import json,sys; print("#%d"%[m["ref"] for m in json.load(sys.stdin) if m["name"]=="carol-laptop"][0])')
    mcode=$(grep -oE '[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}' "$tmp/carol/consent.log" | tail -n 1)
    hub_admin people approve "$pref" --code "$pcode" --handle carol --and-first-machine "$mref" --machine-code "$mcode" >/dev/null \
        && ok "管理者核准 carol 和她的機器" || bad "核准失敗"
    expect_in "核准後機器是 active" "$(hub_admin machines)" "carol-laptop　active"
    out=$(mach carol "$SAMPAN" connect logout 2>&1)
    expect_in "登出時提醒同一個人的其他機器" "$out" "其他機器"
    carol_login 同意; rc=$?
    [ "$rc" = 0 ] && ok "登出再登入同一個帳號：登入完成" || bad "再登入應該是 exit 0，實際 $rc"
    expect_not_in "同一個帳號再登入不用再輸入同意" "$(cat "$tmp/carol/login.log")" "I agree）>"
    expect_in "再登入後這台機器還是已核准" "$(cat "$tmp/carol/login.log")" "已核准"
    expect_in "再登入後機器仍是 active" "$(hub_admin machines)" "carol-laptop　active"
    mismatch=$(hub_admin audit --event consent-mismatch)
    [ -z "$mismatch" ] && ok "整段下來（含登出再登入）稽核沒有 consent-mismatch" || bad "稽核有 consent-mismatch"
}

case "${1:-}" in
    --self-test) [ "${2:-}" = "--unix" ] && DRILL_UNIX=1; self_test ;;
    *) usage ;;
esac
