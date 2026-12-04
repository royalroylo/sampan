#!/bin/sh
# Drill: rotate the owner key (k1 → k2) across two machines, including the mistake (using k2 before the other machine has it).
#   rotate.sh --self-test        a throwaway hub (--dev), a stub token endpoint and two machines, all in a temp folder
#   rotate.sh --self-test --unix the same with the hub on a Unix socket and a small forwarder in place of a tunnel
#   rotate.sh --real             step by step on your own machines (a pair made for the drill): you copy the new key by hand;
#                                this machine's `connect keys` is checked at each step
# Standard library and sh only. It never prints a key, a token, a client secret or a message text.
. "$(dirname "$0")/common.sh"

usage() { say "usage: rotate.sh --self-test | rotate.sh --real" >&2; exit 2; }

kids() {  # the kids a machine's `connect keys` lists, e.g. "k1 k2"
    mach "$1" "$SAMPAN" connect keys | sed -n 's/^  \(k[0-9]*\).*/\1/p' | tr '\n' ' ' | sed 's/ $//'
}

self_test() {
    selftest_world
    step "兩台機器登記並核准，用 k1 互通"
    mach desktop probe hello >/dev/null; mach laptop probe hello >/dev/null
    approve desktop; approve laptop
    expect_in "laptop → desktop，k1" "$(result "$(mach laptop probe ping "$tmp/desktop")")" "delivered kid=k1"
    expect_in "desktop → laptop，k1" "$(result "$(mach desktop probe ping "$tmp/laptop")")" "delivered kid=k1"

    step "① laptop 上 keygen --rotate 取得 k2（金鑰不顯示在這裡）"
    block=$(mach laptop "$SAMPAN" connect keygen --rotate | grep -E '^(# created=|k[0-9]+:)')
    [ -n "$block" ] && ok "取得新的兩行（# created 與 k2）" || bad "沒有拿到新金鑰"
    expect_in "laptop 的金鑰檔有 k1 k2" "$(kids laptop)" "k1 k2"

    step "（錯誤示範）desktop 還沒有 k2，laptop 就先改用 k2"
    mach laptop "$SAMPAN" connect keys use k2 --yes >/dev/null
    expect_in "desktop 丟掉它：unknown-kid" "$(result "$(mach laptop probe ping "$tmp/desktop")")" "rejected reason=unknown-kid"

    step "② 用自己的方式把 k2 放到 desktop（這裡用複製檔案，兩把都收）"
    ( umask 077; printf '%s\n' "$block" >> "$tmp/desktop/hub/owner.key" )
    chmod 600 "$tmp/desktop/hub/owner.key"
    expect_in "desktop 的金鑰檔有 k1 k2" "$(kids desktop)" "k1 k2"
    expect_in "laptop（用 k2）→ desktop 通了" "$(result "$(mach laptop probe ping "$tmp/desktop")")" "delivered kid=k2"
    expect_in "desktop（仍用 k1）→ laptop 也通（兩把並存）" "$(result "$(mach desktop probe ping "$tmp/laptop")")" "delivered kid=k1"

    step "③ desktop 也改用 k2"
    mach desktop "$SAMPAN" connect keys use k2 --yes >/dev/null
    expect_in "desktop → laptop，k2" "$(result "$(mach desktop probe ping "$tmp/laptop")")" "delivered kid=k2"
    expect_in "laptop → desktop，k2" "$(result "$(mach laptop probe ping "$tmp/desktop")")" "delivered kid=k2"

    step "④ 退役 k1"
    out=$(mach desktop "$SAMPAN" connect keys retire k1 2>&1); rc=$?
    [ "$rc" -eq 2 ] && ok "desktop 剛驗過 k1：拒絕退役" || bad "desktop 退役 k1 結束碼 $rc（要 2）"
    expect_in "拒絕的原因提到 --force" "$out" "--force"
    # the real wait is 16 days: the drill cannot wait, so it uses --force, as an emergency rotation does
    mach desktop "$SAMPAN" connect keys retire k1 --force >/dev/null
    mach laptop "$SAMPAN" connect keys retire k1 --force >/dev/null
    expect_in "兩台都只剩 k2" "$(kids desktop)|$(kids laptop)" "k2|k2"
    expect_in "退役後 laptop → desktop 仍通" "$(result "$(mach laptop probe ping "$tmp/desktop")")" "delivered kid=k2"
    expect_in "退役後 desktop → laptop 仍通" "$(result "$(mach desktop probe ping "$tmp/laptop")")" "delivered kid=k2"
    expect_not_in "輸出沒有金鑰" "$out" "$(printf '%s' "$block" | sed -n 's/^k[0-9]*://p')"
    finish
}

ask() { say "$1"; say "   做完按 Enter。"; read -r _; }

real() {
    find_python
    say "這是真實演練，請用專門建來演練的一對機器（不要用平常互傳訊息的那一對）。這個腳本只看這台機器的 connect keys，不碰別台。"
    step "0. 現況"
    say "$("$SAMPAN" connect keys)"
    start=$(kids_here)
    ask "1. 在「一台」機器上：sampan connect keygen --rotate；把印出的兩行用你自己的方式（不要經過 hub 或對話）放到每台機器同一個檔案（權限 600）。"
    now=$(kids_here)
    case "$now" in *k2*) ok "這台的金鑰檔有 k2（$now）" ;; *) bad "這台的金鑰檔沒有 k2（$now）：把新的兩行放進來" ;; esac
    ask "2. 每台機器都放好之後，每台跑 sampan connect keys use k2。"
    out=$("$SAMPAN" connect keys)
    expect_in "這台現在用 k2 簽章" "$out" "k2（簽章用）"
    say ""
    say "   請互相送一則訊息確認兩個方向都通（sampan send <機器>/<session> …，用演練的 session）。"
    ask "3. 等舊信封過期（16 天；緊急輪替才不等）之後，每台跑 sampan connect keys retire k1。"
    now=$(kids_here)
    case "$now" in *k1*) bad "這台還有 k1（$now）" ;; *) ok "這台只剩：$now" ;; esac
    say "   起點是：$start"
    finish
}

kids_here() { "$SAMPAN" connect keys | sed -n 's/^  \(k[0-9]*\).*/\1/p' | tr '\n' ' ' | sed 's/ $//'; }

case "${1:-}" in
    --self-test) [ "${2:-}" = "--unix" ] && DRILL_UNIX=1; self_test ;;
    --real) real ;;
    *) usage ;;
esac
