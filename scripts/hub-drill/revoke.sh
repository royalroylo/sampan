#!/bin/sh
# Drill: revoke a machine, check it is refused at once, and register it again with a new OAuth client.
#   revoke.sh --self-test        a throwaway hub (--dev), a stub token endpoint and two machines, all in a temp folder
#   revoke.sh --self-test --unix the same with the hub on a Unix socket and a small forwarder in place of a tunnel
#   revoke.sh --real NAME        you do the steps on the hub host and at the identity provider; this checks what the machine
#                                NAME (a client made for the drill, this machine's config) sees before and after
# Standard library and sh only. It never prints a key, a token, a client secret or a message text.
. "$(dirname "$0")/common.sh"

usage() { say "usage: revoke.sh --self-test | revoke.sh --real <machine name made for the drill>" >&2; exit 2; }

self_test() {
    selftest_world
    step "兩台機器登記並核准"
    mach desktop probe hello >/dev/null; mach laptop probe hello >/dev/null
    approve desktop; approve laptop
    out=$(mach laptop probe ping "$tmp/desktop"); expect_in "撤銷前 laptop → desktop 送得到" "$(result "$out")" "ping delivered"

    step "撤銷 desktop"
    hub_admin revoke desktop >/dev/null
    out=$(mach desktop probe hello); r=$(result "$out")
    expect_in "撤銷後 desktop 的下一次 hello 就被拒（state=revoked）" "$r" "state=revoked"
    ms=$(printf '%s' "$r" | sed -n 's/.* ms=\([0-9]*\).*/\1/p')
    if [ -n "$ms" ] && [ "$ms" -lt 1000 ]; then ok "那一次呼叫 ${ms} ms（1 秒內）"; else bad "那一次呼叫 ${ms:-?} ms（要 1 秒內）"; fi
    out=$(mach laptop probe ping "$tmp/desktop"); expect_in "撤銷後 laptop → desktop 送不到" "$(result "$out")" "ping undelivered"
    out=$(mach desktop "$SAMPAN" connect status 2>&1); rc=$?
    [ "$rc" -eq 1 ] && ok "desktop 的 connect status 結束碼 1" || bad "desktop 的 connect status 結束碼 $rc（要 1）"
    expect_in "connect status 說被撤銷" "$out" "撤銷"
    audit=$(hub_admin audit)
    expect_in "稽核有撤銷事件" "$audit" "machine-revoked"

    step "重新登記：換新的 OAuth client"
    s2=$(new_secret)
    printf 'client-desktop-2 %s\n' "$s2" >> "$tmp/clients"
    write_creds desktop client-desktop-2 "$s2"
    out=$(mach desktop probe hello); expect_in "新 client 先是 pending（要重新核准）" "$(result "$out")" "state=pending"
    approve desktop
    out=$(mach desktop probe hello); expect_in "核准後 active" "$(result "$out")" "state=active"
    out=$(mach laptop probe ping "$tmp/desktop"); expect_in "重新登記後 laptop → desktop 又送得到" "$(result "$out")" "ping delivered"
    audit=$(hub_admin audit)
    expect_in "稽核有重新登記與核准" "$audit" "machine-approved"
    expect_not_in "稽核與輸出沒有金鑰或密碼" "$audit$out" "$secret_desktop"
    finish
}

real() {
    name=$1
    find_python
    own=$("$SAMPAN" machine 2>/dev/null | sed -n 's/^名稱[：:] *//p' | head -n 1)
    say "這是真實演練：只讀。請用「專門建來演練」的機器 client，不要用平常在用的。"
    say "這台機器：${own:-（讀不到）}；要演練的機器：$name"
    [ "$own" = "$name" ] || { say "❌ 這台機器的名稱不是 $name：在演練那台機器上跑，或先 sampan machine --name $name" >&2; exit 2; }
    step "1. 撤銷前"
    r=$(result "$(probe hello)"); say "  $r"
    expect_in "hello 回 active" "$r" "state=active"
    say ""
    say "2. 現在請 hub 管理者在 hub 主機撤銷 $name（sudo -u <hub 使用者> env -i … sampan hub revoke $name），並在身分提供者停用它的 client。"
    say "   做完按 Enter（會從這一刻起計時到下一次 hello）。"
    read -r _
    start=$(date +%s)
    r=$(result "$(probe hello)"); say "  $r（距離你按 Enter ≈ $(( $(date +%s) - start )) 秒）"
    expect_in "撤銷後 hello 回 revoked 或被拒" "$r" "state=revoked"
    out=$("$SAMPAN" connect status 2>&1); rc=$?
    [ "$rc" -eq 1 ] && ok "connect status 結束碼 1" || bad "connect status 結束碼 $rc（要 1）"
    expect_in "connect status 說被撤銷" "$out" "撤銷"
    say ""
    say "3. 請管理者在 hub 主機跑 sampan hub audit --event machine-revoked，確認有 $name 的事件（這邊讀不到 hub 的稽核檔）。"
    say "4. 重新登記：換新的 OAuth client、改 credentials.toml、請管理者把新 client 加進允許清單，再 sampan hub approve $name --code <新的驗證碼>。"
    finish
}

case "${1:-}" in
    --self-test) [ "${2:-}" = "--unix" ] && DRILL_UNIX=1; self_test ;;
    --real) [ -n "${2:-}" ] || usage; real "$2" ;;
    *) usage ;;
esac
