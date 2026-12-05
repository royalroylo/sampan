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
    finish
}

case "${1:-}" in
    --self-test) [ "${2:-}" = "--unix" ] && DRILL_UNIX=1; self_test ;;
    *) usage ;;
esac
