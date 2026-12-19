import argparse
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from . import paths
from . import person as person_check
from .config import ConfigError, bare_config, load_config
from .fsutil import atomic_write
from .update import current_version as version  # the single implementation, shared with doctor and ui


def out(msg=""):
    print(msg, flush=True)


def _err(msg=""):
    """out() for `mcp serve`, whose stdout carries only protocol messages."""
    print(msg, file=sys.stderr, flush=True)


def build_parser():
    p = argparse.ArgumentParser(prog="sampan", description="Claude Code／Codex 的 tmux session 與 plugin 管理（不帶指令 = ui）")
    p.add_argument("--version", action="version", version=f"sampan {version()}")
    sub = p.add_subparsers(dest="cmd", metavar="<command>")

    ui = sub.add_parser("ui", help="互動選單：選 session 接上、停掉、接回、接手、retire/activate、開新的")
    ui.add_argument("--plain", action="store_true", help="用輸入編號的純文字選單（不用方向鍵）")
    cl = sub.add_parser("claude", help="以指定 profile 啟動 Claude Code（不給 profile 時列選單）")
    cl.add_argument("rest", nargs=argparse.REMAINDER, help="[profile] [claude 參數…]")
    cx = sub.add_parser("codex", help="啟動 Codex")
    cx.add_argument("rest", nargs=argparse.REMAINDER, help="[codex 參數…]")
    nw = sub.add_parser("new", help="開一個新 session 並登記")
    nw.add_argument("name")
    nw.add_argument("target", help="claude:<profile>、<profile>（當成 claude）或 codex")
    nw.add_argument("cwd")
    nw.add_argument("--dry-run", action="store_true")
    nw.add_argument("--over-limit", action="store_true", help=OVER_LIMIT_HELP)
    nw.add_argument("--folder", help="放進這個資料夾（沒有就建；用 / 分層）；開成功才記")
    nw.add_argument("--message", help="開場訊息，當作 agent 啟動時的第一個 prompt（會建一筆派工）；- 從 stdin 讀")
    nw.add_argument("--model", help="這個 Claude session 用的模型（--model 的值，例如 opus[1m]、sonnet）；記在登記表，之後每次啟動都帶；只影響這個 session")
    rs = sub.add_parser("restore", help="挑選並逐一接回登記表裡的原對話（不開新對話、不送訊息）")
    rs.add_argument("names", nargs="*", help="只看這些 session（有終端機時會先確認）")
    rs.add_argument("--all", action="store_true", help="勾選所有可接回的（要有終端機確認）")
    rs.add_argument("--dry-run", action="store_true")
    rs.add_argument("--over-limit", action="store_true", help=OVER_LIMIT_HELP)
    ad = sub.add_parser("adopt", help="接手 tmux 外的終端機（例如 iTerm、Terminal）裡的 claude／codex：你自己 /exit 後在 tmux 接回同一段對話")
    ad.add_argument("--dry-run", action="store_true", help="只列出會接手哪些、用什麼指令；不等待、不改任何東西")
    sp = sub.add_parser("stop", help="存檔後讓閒置的 claude／codex 正常結束")
    sp.add_argument("names", nargs="*")
    sp.add_argument("--profile")
    sp.add_argument("--force", action="store_true", help="逾時未結束的送 SIGTERM")
    sp.add_argument("--timeout", type=int, default=90, help="等待秒數（預設 90）")
    sp.add_argument("--keep-tmux", action="store_true", help="agent 結束後保留 tmux session（預設：只剩那個 pane 就關掉）")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("-v", "--verbose", action="store_true", help="停之前的存檔列出每個已停止的 session（預設只給數量）")
    lm = sub.add_parser("limits", help="session 數量上限與記憶體燈號（唯讀）；calibrate 多印校正用的讀數")
    lm.add_argument("action", nargs="?", choices=["calibrate"])
    rt = sub.add_parser("restart", help="重開這些 session：閒置的先停再背景接回原對話，已停止的直接接回，忙的略過")
    rt.add_argument("names", nargs="+", help="session 名稱")
    rt.add_argument("--over-limit", action="store_true", help=OVER_LIMIT_HELP)
    rc = sub.add_parser("rc", help="校正執行中 Claude session 的 Remote Control 名稱（不重開；忙的、已停止的、Codex 的略過）")
    rc.add_argument("names", nargs="*", help="session 名稱")
    rc.add_argument("--all", action="store_true", help="這台機器上登記的全部 session")
    rc.add_argument("--profile", help="登記在這個 profile 的 session")
    rc.add_argument("--dry-run", action="store_true", help="只列出會校正與略過的，不按任何鍵")
    rc.add_argument("--yes", action="store_true", help="--all／--profile 時不問確認")
    cn = sub.add_parser("connect", help="這台機器連 hub，跟自己其他機器的 session 互傳訊息（常駐；也有 keygen、status）")
    cn.add_argument("action", nargs="?", choices=("keygen", "keys", "status", "install", "uninstall", "restart", "configure", "login", "logout", "consent"),
                    help="keygen：建立 owner key（--rotate：加下一把）；keys：列金鑰，keys use／retire <kid> 換簽章用的或移除舊的；"
                         "status：看這台機器的 hub 狀態；install／uninstall：裝上或移除常駐服務；restart：升級後讓常駐服務改用新版；不給＝連 hub 常駐")
    cn.add_argument("keys_args", nargs="*", help="keys：use <kid> 或 retire <kid>")
    cn.add_argument("--hub", help="configure／login：hub 的網址（管理者給的）")
    cn.add_argument("--issuer", help="configure／login：身分提供者的 issuer")
    cn.add_argument("--client-id", dest="client_id", help="configure／login：device flow 的 client id")
    cn.add_argument("--scope", help="configure／login：要求的 scope（預設 openid）")
    cn.add_argument("--open", dest="browser", action="store_const", const=True, default=None, help="login：一定試著開瀏覽器")
    cn.add_argument("--no-open", dest="browser", action="store_const", const=False, help="login：不開瀏覽器")
    cn.add_argument("--rotate", action="store_true", help="keygen：在現有的 owner key 檔加下一把（k2…），不改現在簽章用的")
    cn.add_argument("--force", action="store_true", help="keys retire：最近還驗過用它簽的信封也移除")
    cn.add_argument("--once", action="store_true", help="只做一輪（除錯用）")
    cn.add_argument("--service", action="store_true", help="給 launchd／systemd 啟動用：常駐連 hub（不查是誰在執行；其他情況請不帶）")
    cn.add_argument("--print", dest="print_only", action="store_true", help="install：只印出會寫的檔與會跑的指令，什麼都不做")
    cn.add_argument("--yes", action="store_true", help="install／uninstall：不問確認（只有使用者自己要求時才加）")
    ch = sub.add_parser("channel", help="頻道：把這台機器的 session 接上／離開（本人在終端機執行），跟其他人的 agent 傳訊")
    ch.add_argument("action", choices=("join", "leave", "list"))
    ch.add_argument("name", nargs="?", help="頻道名稱")
    ch.add_argument("session", nargs="?", help="session 名稱")
    ch.add_argument("--as", dest="public", help="join：別人看到的名字（預設 session 名稱）")
    ch.add_argument("--primary", action="store_true", help="join：別人只寫 @你 時送到這個 session")
    lc = sub.add_parser("local-channel", usage="sampan local-channel create <頻道> | list | join <頻道> <session> [--resume] | "
                        "leave <頻道> <session> | remove <頻道> [session] | pause <頻道> [session] | resume <頻道>",
                        help="本機頻道：這台機器上的 session 互傳，不用逐則核准（create、join、resume 要你本人在終端機）")
    lc.add_argument("action", choices=("create", "list", "join", "leave", "remove", "pause", "resume"))
    lc.add_argument("name", nargs="?", help="頻道名稱")
    lc.add_argument("session", nargs="?", help="session 名稱")
    lc.add_argument("--resume", action="store_true", help="join：恢復暫停的成員（重新同意；排隊中的訊息預設丟棄）")
    hb = sub.add_parser("hub", help="hub：這台機器發布 session（publish）、看對方（peers）；hub 主機上 serve、machines、approve、revoke")
    hb.add_argument("action", choices=("publish", "unpublish", "peers", "status", "serve", "machines", "people", "approve", "revoke", "audit", "install", "channel"))
    hb.add_argument("name", nargs="?", help="session 名稱（publish、unpublish）、機器（approve、revoke：#ref、owner/名稱或名稱），或 people 的 approve／revoke")
    hb.add_argument("person", nargs="?", help="people approve／revoke：#ref 或名稱；channel：頻道名稱")
    hb.add_argument("member", nargs="?", help="channel add／remove：成員的名稱（handle）")
    hb.add_argument("--charter-file", dest="charter_file", help="channel create、charter：頻道公約的檔（UTF-8，8 KiB 內）")
    hb.add_argument("--no-reconsent", dest="no_reconsent", action="store_true", help="channel charter：只換文字，成員不用重新同意")
    hb.add_argument("--all", action="store_true", help="channel list：連已封存的頻道一起列")
    hb.add_argument("--handle", help="people approve：這個人的名稱（核准時指定，撤銷也不釋出）")
    hb.add_argument("--join-owner", dest="join_owner", help="people approve：併入既有的 owner（看得到它所有機器；要加 --confirm-join）")
    hb.add_argument("--confirm-join", dest="confirm_join", action="store_true", help="people approve：已確認現有成員同意併入")
    hb.add_argument("--and-first-machine", dest="first_machine", help="people approve：同時核准這台機器（#ref）")
    hb.add_argument("--machine-code", dest="machine_code", help="people approve：使用者傳來的機器驗證碼")
    hb.add_argument("--note", default="", help="people approve：管理者備註（寫進稽核）")
    hb.add_argument("--owner", help="approve：機器憑證的機器放到哪個 owner（預設 self）")
    hb.add_argument("--device-client", dest="device_client", help="serve：人用 device flow 登入的 OAuth client id")
    hb.add_argument("--roles-claim", dest="roles_claim", help="serve：token 裡放角色的 claim 路徑（巢狀用 .）")
    hb.add_argument("--require-role", dest="require_role", help="serve：人要有這個角色才能登入")
    hb.add_argument("--public-url", dest="public_url", help="serve：客戶端用的 hub 公開網址（機器驗證碼用）")
    hb.add_argument("--notice-file", dest="notice_file", help="serve：使用須知的檔（UTF-8，8 KiB 內）；不給＝內建的")
    hb.add_argument("--notice-version", dest="notice_version", help="serve：須知的版本標籤；標籤變了大家要重新同意")
    hb.add_argument("--notice-edit", dest="notice_edit", action="store_true", help="serve：標籤不變、只修錯字（一次性）")
    hb.add_argument("--as", dest="alias", default="", help="publish：用這個別名被找到（避免專案名稱上 hub）")
    hb.add_argument("--db", help="hub 資料庫（hub 主機上的指令；預設 ~/.local/state/sampan-hub/hub.db）")
    hb.add_argument("--code", help="approve：那台機器 sampan connect 印的驗證碼（給了才核准）")
    hb.add_argument("--listen", help="serve／status：位址，只能是本機（預設 127.0.0.1:8787），或 unix:<socket 路徑>")
    hb.add_argument("--socket", nargs="?", const="", help="install --print：用 Unix socket（不給路徑＝hub 資料夾裡的 hub.sock）")
    hb.add_argument("--program", help="install --print：hub 要執行的 sampan（預設 <hub 使用者的家目錄>/.local/bin/sampan，也就是它自己裝的那份）")
    hb.add_argument("--socket-mode", dest="socket_mode", default="600", help="serve：Unix socket 的權限（預設 600；反向代理或 Tunnel 的程式用不同使用者時才放寬，見 docs/hub.md）")
    hb.add_argument("--log-file", dest="log_file", help="serve：日誌寫到這個檔（5 MB 換檔、留 3 份、權限 600）；不給＝印到標準輸出")
    hb.add_argument("--max-unauth", dest="max_unauth", type=int, default=16, help="serve：還沒認證的連線同時最多幾條（預設 16）")
    hb.add_argument("--dev", action="store_true", help="serve：用測試用 token（只給開發）")
    hb.add_argument("--issuer")
    hb.add_argument("--audience")
    hb.add_argument("--jwks-url", dest="jwks_url")
    hb.add_argument("--client", action="append", help="serve：允許連 hub 的 OAuth client id（每台機器一個，可重複給）")
    hb.add_argument("--clients-file", dest="clients_file", help="serve：允許連 hub 的 OAuth client id 清單檔（一行一個，改了就生效，不用重啟）")
    hb.add_argument("--reason", default="", help="revoke：原因（寫進稽核，會先遮掉憑證格式、去控制字元、最多 200 字）")
    hb.add_argument("--since", help="audit：只看這個時間之後的（ISO，例如 2026-12-01 或 2026-12-01T08:00）")
    hb.add_argument("--event", help="audit：只看這種事件（例如 machine-revoked）")
    hb.add_argument("--user", help="install：hub 專屬 OS 使用者名稱")
    hb.add_argument("--print", dest="print_only", action="store_true", help="install：印出 LaunchDaemon 與要跑的指令（不寫檔）")
    hb.add_argument("--limit", type=int, default=50, help="audit：最近幾筆")
    hb.add_argument("--json", action="store_true", help="machines／audit：一份 JSON（機器可讀、欄位固定），不印人讀的行")
    hb.add_argument("--host", action="store_true", help="status：看 hub 主機的資料庫，不是這台機器的連線狀態")
    rn = sub.add_parser("rename", help="改 session 名稱（tmux 與登記表一起改，agent 照常執行）")
    rn.add_argument("name")
    rn.add_argument("new")
    al = sub.add_parser("alias", help="設別名（人認得的名稱，可含空白與中文；不動 tmux session 名稱，下次啟動套用）")
    al.add_argument("name")
    al.add_argument("alias", nargs="?")
    al.add_argument("--clear", action="store_true", help="清掉別名")
    md = sub.add_parser("model", help="設定 Claude session 的模型（只影響這個 session，不改 profile 的設定；下次啟動才套用）；不帶模型就列出")
    md.add_argument("name", nargs="?", help="session 名稱；不給就列出所有設了模型的")
    md.add_argument("model", nargs="?", help="模型（--model 的值，例如 opus[1m]、sonnet、claude-sonnet-5-5）；不給就只列出")
    md.add_argument("--clear", action="store_true", help="清掉，之後用 profile 的預設")
    mv = sub.add_parser("move", help="換到另一個目錄繼續同一段對話（自動信任新目錄、更新登記表）")
    mv.add_argument("name")
    mv.add_argument("dest", help="新的工作目錄；不存在會建立")
    mv.add_argument("--timeout", type=int, default=60, help="等 agent 結束／接回的秒數（預設 60）")
    mv.add_argument("--dry-run", action="store_true")
    mv.add_argument("--over-limit", action="store_true", help=OVER_LIMIT_HELP)
    sw = sub.add_parser("switch", help="換 profile（換帳號）繼續同一段對話，例如額度用完時；已停止的直接用新 profile 接回")
    sw.add_argument("words", nargs="+", metavar="NAME... PROFILE", help="session 名稱（可多個）或 id，最後一個是 profile；用 --folder 時只給 profile")
    sw.add_argument("--folder", help="換這個資料夾裡（含子資料夾）的所有 session")
    sw.add_argument("--from", dest="from_profile", metavar="PROFILE", help="只換目前在這個 profile 的（別人的會跳過）")
    sw.add_argument("--yes", action="store_true", help="多個一起換時不再問「開始？」")
    sw.add_argument("--timeout", type=int, default=60, help="等 claude 結束／接回的秒數（預設 60）")
    sw.add_argument("--dry-run", action="store_true")
    sw.add_argument("--over-limit", action="store_true", help=OVER_LIMIT_HELP)
    sw.add_argument("--no-launch", action="store_true",
                    help="只搬已停止的 session：搬逐字稿、改登記表，不啟動（執行中的跳過；一次搬很多個又不想同時接回時用）")
    fg = sub.add_parser("forget", help="從登記表移除沒在跑的 session（可一次多個；對話紀錄不刪，會印出手動接回的指令）")
    fg.add_argument("names", nargs="+", metavar="name")
    fg.add_argument("--dry-run", action="store_true")
    rt = sub.add_parser("retire", help="停放：閒著的先停掉再標成 retired（忙的拒絕）；--no-stop 只標記、不停")
    rt.add_argument("name")
    rt.add_argument("--no-stop", action="store_true",
                    help="只標記，不停它（之後它還在跑，sampan doctor 會提醒；要自己 sampan stop）")
    rt.add_argument("--dry-run", action="store_true")
    rt.add_argument("--force", action="store_true", help="停的時候逾時再送 SIGTERM（同 sampan stop --force）")
    av = sub.add_parser("activate", help="恢復為重開（只改標記；已停止的要再 sampan restore 接回）")
    av.add_argument("name")
    sd = sub.add_parser("send", help="傳訊息給一個執行中的 session（對方閒著才送，忙就排隊）")
    sd.add_argument("name")
    sd.add_argument("message", help="訊息；- 從 stdin 讀")
    sd.add_argument("--wait", action="store_true", help="等對方回覆，把回覆印出來")
    sd.add_argument("--timeout", type=int, default=600, help="--wait 最多等幾秒（預設 600；逾時結束碼 124，派工照樣留著）")
    sd.add_argument("--raw", action="store_true",
                    help="直接送：不加轉送標頭，讓對方的 Claude 當作指令執行（例如 /compact）；只限 Claude，一行、以 / 開頭")
    sd.add_argument("--restore", action="store_true",
                    help="對方已停止時先接回它再送（接回會多吃記憶體，所以預設不做；retired 的不接回）；"
                         "指令會等到訊息送出或接回失敗才結束，不能跟 --raw 一起用")
    sd.add_argument("--profile", metavar="PROFILE",
                    help="搭配 --restore：已停止的對方改用這個 profile 接回（等同先 sampan switch：逐字稿搬過去、登記表永久改成它）")
    sb = sub.add_parser("send-batch",
                        usage="sampan send-batch <名稱>... -m 訊息 [--raw] [--restore] [--wait] [--timeout 秒] | "
                              "sampan send-batch --folder <路徑> -m 訊息 [...]",
                        help="同一則訊息送給多個 session：只送給執行中而且閒著的，其他的跳過並列出（不排隊）")
    sb.add_argument("names", nargs="*", metavar="name")
    sb.add_argument("--folder", help="送給這個資料夾裡（含子資料夾）的 session")
    sb.add_argument("-m", "--message", required=True, help="訊息；- 從 stdin 讀")
    sb.add_argument("--wait", action="store_true", help="等整批做完，把每個回覆印出來")
    sb.add_argument("--timeout", type=int, default=600, help="--wait 最多等幾秒（預設 600；逾時結束碼 124，派工照樣留著）")
    sb.add_argument("--raw", action="store_true",
                    help="直接送：不加轉送標頭，讓對方的 Claude 當作指令執行（例如 /compact）；只限 Claude，一行、以 / 開頭")
    sb.add_argument("--restore", action="store_true",
                    help="已停止的也送：排隊、接回後再送（同時最多接回 2 個，會多吃記憶體；retired 的跳過）；"
                         "指令會等到都送出或接回失敗才結束，不能跟 --raw 一起用")
    sb.add_argument("--profile", metavar="PROFILE",
                    help="搭配 --restore：已停止的對方改用這個 profile 接回（永久改登記表，同 sampan switch）；執行中而且不在這個 profile 的跳過")
    mh = sub.add_parser("machine", help="這台機器的 id 與名稱（--name 改名；id 不變）")
    mh.add_argument("--name", help="新的機器名稱")
    ds = sub.add_parser("dispatches", usage="sampan dispatches [--all] [--by-target] | sampan dispatches show <編號> [--wait 秒] | "
                                            "sampan dispatches cancel <編號> | sampan dispatches resend <編號> | "
                                            "sampan dispatches search [關鍵字] [--from 名稱] [--to 名稱] [--since 日期] [--until 日期] "
                                            "[--state 狀態] [--limit 筆數] | sampan dispatches inbox <session>",
                        help="列派工（預設只列排隊中與等回覆的）；show <編號> 看狀態、每段回覆與每次送達；cancel <編號> 取消排隊中的、"
                             "或不再等已送出的；resend <編號> 重送失敗、已取消或已回覆的；search 依關鍵字、寄件者、收件者、日期（台北時間）、狀態找；"
                             "inbox <session> 看某個 session 收到什麼")
    ds.add_argument("action", nargs="?", choices=["cancel", "show", "resend", "search", "inbox"], help=argparse.SUPPRESS)
    ds.add_argument("id", nargs="?", help=argparse.SUPPRESS)  # an id, a search keyword or a session name, by action
    ds.add_argument("--all", action="store_true", help="也列已完成、失敗、取消的")
    ds.add_argument("--wait", type=int, default=None, metavar="秒", help="show：最多等幾秒等它做完（逾時結束碼 124）")
    ds.add_argument("--by-target", action="store_true", help="依收件者分組，顯示排隊數與心跳")
    ds.add_argument("--from", dest="from_", action="append", metavar="名稱", help="search：寄件者（名稱、別名、id 或 id 前綴）")
    ds.add_argument("--to", action="append", metavar="名稱", help="search：收件者")
    ds.add_argument("--since", metavar="日期", help="search：這天以後（YYYY-MM-DD，台北時間）")
    ds.add_argument("--until", metavar="日期", help="search：到這天為止（含當天）")
    ds.add_argument("--state", metavar="狀態", help="search：queued、sent、done、failed、cancelled，或細分狀態（rung、taken、unanswered…）")
    ds.add_argument("--limit", type=int, default=50, metavar="筆數", help="search：最多幾筆（預設 50，0 = 全部）")
    fd = sub.add_parser("folder", usage="sampan folder list | add <路徑> | rename <路徑> <新名稱> | rm <路徑> | move <名稱或路徑>... <目的|/>",
                        help="session 資料夾：list 看樹、add 建、rename 改名、rm 刪（裡面的搬上一層）、move 搬（/ 是最外層）；只動 folders.json，不動任何 session")
    fd.add_argument("action", choices=["list", "add", "rename", "rm", "move"])
    fd.add_argument("args", nargs="*", help=argparse.SUPPRESS)
    fd.add_argument("--merge", action="store_true", help="同名的資料夾已存在時合併進去")
    tr = sub.add_parser("tree", usage="sampan tree show [session] [--json] | parent <session> <parent|--none> | owner <session> <owner> | root [session] | confirm <session> | enable | disable | prune [--dry-run] [--runtime]",
                        help="上下級：show 看、parent 設上級、owner 設負責人、root 看 [tree] root、confirm 確認 session 開 session 時記下的上級、enable／disable 開關上級對下級的 stop_child／restore_child（逐項檢查後寫戳記）、prune 清掉登記表裡已經沒有的項目（只有你自己在一般終端機能改）")
    tr.add_argument("action", choices=["show", "parent", "owner", "root", "confirm", "enable", "disable", "prune"])
    tr.add_argument("args", nargs="*", help=argparse.SUPPRESS)
    tr.add_argument("--none", action="store_true", help="parent：清掉上級")
    tr.add_argument("--json", action="store_true", help="show：給機器讀的 JSON")
    tr.add_argument("--dry-run", action="store_true", help="prune：只列出會清什麼")
    tr.add_argument("--runtime", action="store_true", help="prune：連 tree-runtime.json 一起清（壞掉的整個刪掉）")
    nt = sub.add_parser("notify", usage="sampan notify test <owner> | list",
                        help="通知設定：test 送一個確認碼、要你在終端機輸入才算通過（只有你自己在一般終端機能跑）；list 看各 owner 的 [notify] 指令與最後通過時間")
    nt.add_argument("action", choices=["test", "list"])
    nt.add_argument("args", nargs="*", help=argparse.SUPPRESS)
    wk = sub.add_parser("wake", usage="sampan wake on <session> | off <session> | list",
                        help="收訊喚醒：on 讓停著的 session 收到 hub 頻道訊息時由 sampan connect 接回、閒置太久自動停（只有你自己在一般終端機能開關）；list 看哪些開了")
    wk.add_argument("action", choices=["on", "off", "list"])
    wk.add_argument("names", nargs="*", help=argparse.SUPPRESS)
    cx = sub.add_parser("ctx", usage="sampan ctx role <session> <標籤|--clear> | limit <session> <數字|--clear> | show [session]",
                        help="送訊息前的 context 門檻：role 給 session 標籤、limit 設它自己的門檻（只有你自己在一般終端機能改）；show 看各 session 現在用的門檻")
    cx.add_argument("action", choices=["role", "limit", "show"])
    cx.add_argument("args", nargs="*", help=argparse.SUPPRESS)
    cx.add_argument("--clear", action="store_true", help="清掉這個 session 的標籤或門檻")
    mc = sub.add_parser("mcp", help="MCP server：讓 agent 用工具傳訊息給其他 session").add_subparsers(dest="action", required=True)
    mc.add_parser("serve", help="stdio MCP server（由 Claude Code／Codex 啟動，不是給人直接跑的）")
    for verb, help_ in (("install", "把 sampan MCP 裝進各啟用的 Claude profile 與 Codex"), ("uninstall", "從各 profile 與 Codex 移除 sampan MCP")):
        mi = mc.add_parser(verb, help=help_)
        mi.add_argument("--dry-run", action="store_true")
        mi.add_argument("--profile", action="append", default=[], help="只處理這個 profile（可重複；Codex 用它的 profile 名稱）；預設全部")
        if verb == "install":
            mi.add_argument("--allow-channel", action="store_true",
                            help="不問，直接允許 channel_list、channel_send（agent 不用每次按允許就能把內容傳給頻道裡的其他人）")
            mi.add_argument("--allow-local-channel", action="store_true",
                            help="不問，直接在 --profile 指定的 Claude profile 的 settings.json 允許 local_channel_list、local_channel_send"
                                 "（必須帶 --profile：本機頻道逐 profile 同意，不能一次套全部）")
            mi.add_argument("--allow-inbox", action="store_true",
                            help="不問，直接在各 Claude profile 的 settings.json 允許 inbox_take、reply（取信和回覆不用每次按允許）")
    sub.add_parser("status", help="登記表與實際狀態的差異、最後活動、context 用量")
    sv = sub.add_parser("save", help="記錄每個 tmux session 的 agent、profile 與對話 id")
    sv.add_argument("--quiet", action="store_true", help="沒有警告時不輸出（給 launchd 用）")
    sv.add_argument("--dry-run", action="store_true")
    pl = sub.add_parser("plugins", help="各 profile 的 plugin").add_subparsers(dest="action", required=True)
    pl.add_parser("status", help="profile × plugin 版本對照表")
    sy = pl.add_parser("sync", help="依設定檔安裝／更新各 profile 的 plugin")
    sy.add_argument("--profile")
    sy.add_argument("--dry-run", action="store_true")
    sy.add_argument("--prune", action="store_true",
                    help="也移除清單外的 plugin／marketplace 與 local scope 的重複安裝（先用 --dry-run 看）")
    sub.add_parser("doctor", help="檢查已知的設定問題")
    mg = sub.add_parser("migrate", help="把資料升到新格式：登記表與資料夾（0.15）、派工搬進資料庫（0.17）；平常第一次執行任何指令就會自動做，先備份、做完比對。降版後再跑會移除降版標記、重新升級")
    mgx = mg.add_mutually_exclusive_group()
    mgx.add_argument("--dry-run", action="store_true", help="在複本上試做，印前後差異與會產生幾個 id；原檔不動")
    mgx.add_argument("--revert", action="store_true",
                     help="把派工寫回 0.16 讀得懂的 dispatches.json（資料庫改名保留）並加上降版標記；降版到 0.16 前跑")
    it = sub.add_parser("init", help="偵測 profile、產生設定檔（已有設定時只提議新增的項目）、hook 與自動存檔排程")
    it.add_argument("--no-launchd", action="store_true", help="不安裝自動存檔排程")
    it.add_argument("--yes", action="store_true", help="所有問題都用預設值，不讀 stdin（沒有終端機時用）")
    it.add_argument("--hook", action="store_true", help="詢問是否安裝 SessionStart hook（預設不問）")
    up = sub.add_parser("update", help="檢查並更新 sampan（不看快取）")
    up.add_argument("--yes", action="store_true", help="不問，直接更新（或 --force 時直接重新安裝）")
    up.add_argument("--force", action="store_true", help="已是最新版也重新安裝")
    up.add_argument("--set-repo", metavar="網址", help="把更新來源存進設定檔的 [update] repo（只有人能做；不更新、不查版本）")
    tk = sub.add_parser("token", help="私有更新來源的 token（只有人能做）").add_subparsers(dest="action", required=True)
    ts = tk.add_parser("set", help="從 stdin 讀 token，存成專用憑證檔並設定 git（不連網；用 sampan doctor 驗證）")
    ts.add_argument("--host", required=True, help="這個 token 是給哪個主機的（要跟更新來源的主機一樣；設定檔被別人改過時，token 不會送錯地方）")
    ts.add_argument("--user", default="sampan-bot", help="憑證的使用者名稱（預設 sampan-bot）")
    pf = sub.add_parser("profile", help="profile 管理").add_subparsers(dest="action", required=True)
    pa = pf.add_parser("add", help="新增 profile：建立 ~/.claude-profiles/<名稱>（--codex 則是 ~/.codex-profiles/<名稱>）並登入；--dir 用既有目錄（不建、不登入）")
    pa.add_argument("name")
    pa.add_argument("--dir", type=Path, help="既有的設定目錄（Claude 或 Codex）")
    pa.add_argument("--codex", action="store_true", help="新增 Codex profile（用 codex login 登入）")
    pf.add_parser("list", help="列出每個 profile：類型、目錄、帳號、使用中／停用、執行中 session 數")
    pr = pf.add_parser("rename", help="改名（目錄不動；有 session 在跑時拒絕）")
    pr.add_argument("old")
    pr.add_argument("new")
    pd = pf.add_parser("disable", help="停用（目錄保留；預設 profile 不能停用；有 session 在跑時拒絕）")
    pd.add_argument("name")
    pe = pf.add_parser("enable", help="恢復停用的 profile")
    pe.add_argument("name")
    pg = pf.add_parser("forget", help="從設定檔拿掉已停用的 profile，連同登記表裡它的 session（目錄不動，會印出手動接回的指令）")
    pg.add_argument("name")

    sl = sub.add_parser("statusline", help="Claude Code 的狀態列：記下 5h／週額度，再交給 -- 後面原本的狀態列指令（沒有就自己印一行）")
    sl.add_argument("rest", nargs=argparse.REMAINDER, help="[-- 原本的狀態列指令…]")

    hk = sub.add_parser("hook")  # called by Claude Code's SessionStart hook, not listed in the help
    hk.add_argument("event", choices=["session-start"])
    top = sub.add_parser("tree-op")  # started by stop_child (a process of its own), not listed in the help
    top.add_argument("action", choices=["run"])
    top.add_argument("id")
    sub._choices_actions = [a for a in sub._choices_actions if a.dest not in ("hook", "tree-op")]
    return p


def _hook_session_start():
    # swallow every error, print nothing, exit 0: a hook's stdout goes into the conversation and a failure must not block claude from starting
    try:
        import os

        from .clock import now_iso
        from .hook import run_session_start
        from .procs import list_procs
        from .runner import run
        run_session_start(sys.stdin, os.environ, state_dir=paths.state_dir(),
                          procs_fn=lambda: list_procs(run), now=now_iso)
    except BaseException:
        pass
    sys.exit(0)


def _statusline(rest):
    """sampan statusline [-- cmd…]: run by Claude Code on every status-line refresh. Light imports only; a config
    that does not load still runs the wrapped command (only the 額度 is not recorded). The wrapped command's stdout
    goes to stdout unchanged; sampan's own errors only ever go to stderr."""
    import os

    if rest[:1] in (["install"], ["uninstall"]):
        return _statusline_setup(rest[0], rest[1:])
    from .usage import cmd_statusline
    if rest[:1] == ["--"]:
        rest = rest[1:]
    try:
        cfg = load_config(paths.config_path(), state_dir=paths.state_dir())
    except Exception:
        cfg = None
    try:
        stdin = sys.stdin.buffer.read() if sys.stdin is not None else b""
    except Exception:
        stdin = b""
    return cmd_statusline(cfg, out, list(rest), stdin=stdin, env=os.environ)


def _statusline_setup(action, rest):
    """sampan statusline install|uninstall [--profile P] [--yes]: interactive, so normal imports are fine."""
    from . import statusline_setup
    from .doctor import current_sampan
    ap = argparse.ArgumentParser(prog=f"sampan statusline {action}")
    ap.add_argument("--profile", action="append", default=[], help="只處理這個 profile（可重複）；預設全部使用中的 Claude profile")
    ap.add_argument("--yes", "-y", action="store_true", help="不再問確定")
    args = ap.parse_args(rest)
    try:
        cfg = load_config(paths.config_path(), state_dir=paths.state_dir())
    except ConfigError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
    unknown = [n for n in args.profile if n not in cfg.profiles]
    if unknown:
        out(f"❌ 找不到使用中的 Claude profile：{', '.join(unknown)}")
        return 2
    profiles = [cfg.profiles[n] for n in args.profile] or list(cfg.profiles.values())

    def ask(prompt):
        try:
            return input(prompt)
        except EOFError:
            return ""
    try:
        if action == "install":
            return statusline_setup.install(cfg, out, ask, profiles, current_sampan(), yes=args.yes)
        return statusline_setup.uninstall(cfg, out, ask, profiles, yes=args.yes)
    except KeyboardInterrupt:
        out("\n已取消")
        return 130


def _current_tmux_session(run):
    import os
    if not os.environ.get("TMUX"):
        return None
    r = run(["tmux", "-u", "display-message", "-p", "#S"])
    return r.stdout.strip() if r.returncode == 0 else None


def _init(no_launchd, yes=False, hook=False):
    # stdin only: install.sh runs `init <"$TTY"` and its stdout may be a pipe
    if not yes and not (sys.stdin and sys.stdin.isatty()):
        out("sampan init 會問幾個會寫入檔案的問題，請在終端機直接執行。腳本裡要全部用預設值，加 --yes。")
        return 2
    from .doctor import current_sampan
    from .init import cmd_init
    from .runner import run
    try:
        return cmd_init(paths.config_path(), paths.state_dir(), run, out, input, home=Path.home(),
                        sampan_path=current_sampan(), no_launchd=no_launchd, yes=yes, hook=hook)
    except KeyboardInterrupt:
        out("\n已取消")
        return 130


ALLOW_QUESTION = "讓 agent 取信和回覆不用每次按允許？(y/N): "
CHANNEL_QUESTION = "（頻道）讓接上頻道的 agent 不用每次按允許，就能把內容傳給頻道裡的其他人？(y/N): "


def _want_inbox_allow(flag, *, dry_run=False, isatty=None, ask=input):
    """Whether `sampan mcp install` adds the inbox allow entries: --allow-inbox says yes without asking; otherwise
    ask on a terminal (default no); no terminal, or a dry run, means no."""
    if flag:
        return True
    tty = isatty() if isatty is not None else bool(sys.stdin and sys.stdin.isatty())
    if dry_run or not tty:
        return False
    try:
        answer = ask(ALLOW_QUESTION)
    except EOFError:
        answer = ""
    return (answer or "").strip().lower() == "y"


def _want_channel_allow(flag, *, dry_run=False, isatty=None, ask=input):
    """The same for the channel tools, a question of its own: sending to other people without being asked."""
    if flag:
        return True
    tty = isatty() if isatty is not None else bool(sys.stdin and sys.stdin.isatty())
    if dry_run or not tty:
        return False
    try:
        answer = ask(CHANNEL_QUESTION)
    except EOFError:
        answer = ""
    return (answer or "").strip().lower() == "y"


CHANNEL_AGENT_REFUSED = "允許頻道工具只能由使用者本人做（agent 不能代為同意）"


def _channel_consent_by_a_person(cfg, run):
    """Whether it is a person, not an agent through its shell (a pseudo-terminal would pass a tty check), who could
    consent to the channel tools. With [mcp] confirm off the channel is shut anyway, but the same rule holds."""
    import os

    from .send import caller_kind, command_caller
    return caller_kind(command_caller(cfg, run, os.getpid())) == "terminal"


def _cmd_channel(cfg, run, args):
    """sampan channel: join and leave are the user's alone (refused to an agent, like hub publish); list only reads."""
    import os

    from . import channelcmd
    from .send import command_caller
    if args.action == "list":
        return channelcmd.cmd_list(cfg, out)
    if not args.name or not args.session:
        out(f"❌ 用法：sampan channel {args.action} <頻道> <session>")
        return 2
    if cfg.mcp_confirm and _agent_refused(cfg, command_caller(cfg, run, os.getpid()), out):
        return 2
    if args.action == "leave":
        return channelcmd.cmd_leave(cfg, out, args.name, args.session)
    return channelcmd.cmd_join(cfg, run, out, input, args.name, args.session, public=args.public, primary=args.primary,
                               stdin_tty=bool(sys.stdin and sys.stdin.isatty()))


LOCAL_CHANNEL_QUESTION = "（本機頻道）讓 profile {name} 的 agent 不用每次按允許，就能收發本機頻道的訊息？(y/N): "
LOCAL_CHANNEL_NEEDS_PROFILE = "--allow-local-channel 必須帶 --profile（本機頻道逐 profile 同意，不能一次套全部）"


def _want_local_channel_allow(cfg, args, *, isatty=None, ask=input):
    """The Claude profiles whose user says yes to the local channel tools: each profile asked by itself (never one yes for
    all), or the ones --profile names with --allow-local-channel. No terminal, or a dry run, means none."""
    names = [p.name for p in cfg.profiles.values() if not args.profile or p.name in args.profile]
    if args.allow_local_channel:
        return names
    tty = isatty() if isatty is not None else bool(sys.stdin and sys.stdin.isatty())
    if args.dry_run or not tty:
        return []
    yes = []
    for name in names:
        try:
            answer = ask(LOCAL_CHANNEL_QUESTION.format(name=name))
        except EOFError:
            answer = ""
        if (answer or "").strip().lower() == "y":
            yes.append(name)
    return yes


def _cmd_local_channel(cfg, run, args):
    """sampan local-channel: create, join and resume are the user's alone (a terminal, and not an agent through its
    shell); list, leave, remove and pause only read or narrow."""
    import os

    from . import localcmd
    from .send import command_caller
    tty = bool(sys.stdin and sys.stdin.isatty())
    if args.action == "list":
        return localcmd.cmd_list(cfg, out)
    need_session = args.action in ("join", "leave")
    if not args.name or (need_session and not args.session):
        out("❌ 用法：sampan local-channel " + {"create": "create <頻道>", "join": "join <頻道> <session> [--resume]",
                                              "leave": "leave <頻道> <session>", "remove": "remove <頻道> [session]",
                                              "pause": "pause <頻道> [session]", "resume": "resume <頻道>"}[args.action])
        return 2
    if args.action in ("create", "join", "resume") and cfg.mcp_confirm and tty and _agent_refused(
            cfg, command_caller(cfg, run, os.getpid()), out):
        return 2
    if args.action == "create":
        return localcmd.cmd_create(cfg, out, args.name, stdin_tty=tty)
    if args.action == "join":
        return localcmd.cmd_join(cfg, run, out, input, args.name, args.session, stdin_tty=tty, resume=args.resume)
    if args.action == "resume":
        return localcmd.cmd_resume(cfg, out, args.name, stdin_tty=tty)
    if args.action == "leave":
        return localcmd.cmd_leave(cfg, out, args.name, args.session)
    if args.action == "remove":
        return localcmd.cmd_remove(cfg, out, args.name, args.session)
    return localcmd.cmd_pause(cfg, out, args.name, args.session)


def _shows_upgrade_notice(args):
    """Whether this command may print the one-time notice after an upgrade where it starts: not `mcp serve` (stdout
    is the protocol), not `save --quiet` (launchd), not `claude` / `codex` (the agent's screen takes over at once)
    and not `ui` (the curses screen shows it in its message area; --plain shows it when its loop starts)."""
    if args.cmd == "mcp" and args.action == "serve":
        return False
    if args.cmd in ("claude", "codex", "ui"):
        return False
    return not (args.cmd == "save" and args.quiet)


OVER_LIMIT_HELP = "超過數量上限或記憶體紅燈時仍要開（只有你自己在終端機跑才有效；agent 呼叫會被拒絕）"


def _warn_limits(cfg, run, out):
    """`sampan claude` replaces this process with claude: sampan cannot stop it afterwards, so over the limit or under a
    memory red light it only says so. Never blocks, never raises."""
    try:
        from . import limits
        rep = limits.report(cfg, run)
        if rep.memory == "red" and cfg.limits.pressure_guard:
            out("⚠ 記憶體紅燈（" + "、".join(rep.classified.reasons) + "）；這個指令不經 sampan 管控，仍照常開")
        elif rep.limit is not None and rep.over:
            out(f"⚠ 已超過上限（{rep.total}／{rep.limit}），仍照常開")
    except Exception:  # noqa: BLE001  a warning must never stop the command
        pass


def _can_override(cfg, run):
    """Whether a refusal of the session limit may be answered with y at this screen: a person at a terminal (stdin and
    stdout are ttys) and not an agent's shell call. `printf y | sampan ui --plain` from an agent is neither."""
    return bool(sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()) and not _run_by_agent(cfg, run)


def _over_limit(cfg, run, args, out):
    """The value of --over-limit, or None (and why) when it may not be used: only a person at a terminal (stdin and stdout
    are ttys, as for the screen's y) and not an agent's shell call, so a command an agent detached (nohup, in the
    background) is refused too. Looks at who runs the command, not at [mcp] confirm. A guard against accidents, not a
    security boundary: a command an agent starts in a tmux pane of its own (`tmux run-shell`, a new window) has a
    terminal and no agent above it, and goes through."""
    if not getattr(args, "over_limit", False):
        return False
    if not _can_override(cfg, run):
        out("❌ --over-limit 只有你自己在終端機（或畫面上按 y）才能用，agent 呼叫、脫離終端機的背景指令不行；"
            "如果是你在 Claude 的 ! 裡跑的，請改在畫面上按 y，或另開一個終端機視窗跑")
        return None
    return True


def _run_by_agent(cfg, run):
    """Whether an agent runs this command through its shell tool (the caller lookup of the [mcp] confirm refusals);
    a lookup that fails counts as an agent."""
    import os

    from .send import caller_kind, command_caller
    try:
        return caller_kind(command_caller(cfg, run, os.getpid())) != "terminal"
    except Exception:  # noqa: BLE001  a notice must never break the command it rides on
        return True


def _upgrade_notice(cfg, run, out):
    """show_pending_notices for a person: a command an agent runs leaves the marker for the next one at a terminal."""
    from .update import NOTICE_MARKER, show_pending_notices
    if not (Path(cfg.state_dir) / NOTICE_MARKER).exists() or _run_by_agent(cfg, run):
        return
    show_pending_notices(cfg, run, out)


def _after_update_notices(run):
    """update.after_update_notices with the user's config when it loads (the Codex check needs it)."""
    from . import update
    try:
        cfg = load_config(paths.config_path(), state_dir=paths.state_dir())
    except ConfigError:
        cfg = None
    return update.after_update_notices(run, cfg)


def _update_cmd(yes, force, *, run=None, stream=None, which=None, ask=input, isatty=None, current=None,
                state_dir=None, notices=None):
    """sampan update: always a fresh check (no cache), then update or, with force, reinstall. Needs no config file.
    Exits after do_update; no restart is exec'd. 0 ok / up to date / cancelled, 1 failed or latest unknown, 2 needs a terminal."""
    from . import update
    run = run or update._run
    stream = stream or update._stream
    which = which or shutil.which
    current = current or version()
    tty = isatty() if isatty is not None else bool(sys.stdin and sys.stdin.isatty())
    try:
        source = update.repo()
    except update.RepoError as e:
        out(f"❌ {e}")
        return 1
    origin = update.repo_origin()
    if origin != "default":  # the public default is what everybody has always had: nothing to say
        where = {"env": "環境變數 SAMPAN_REPO", "config": "設定檔的 [update] repo"}[origin]
        out(f"更新來源：{urlsplit(source).netloc or source}（{where}）")
    latest, _at = update.check(state_dir or paths.state_dir(), run=run, force=True)
    out(f"目前 {current}，最新 {latest or '查不到'}")
    is_newer = update.newer(current, latest)
    pin = latest
    if update.base_version(current) is None:  # "unknown" (or unparseable): never offer an upgrade by comparison
        if not force:
            out("讀不到目前版本；要重新安裝請加 --force")
            return 1
        if latest is None:
            out("查不到最新版（離線、連不到更新來源，或沒有權限；sampan doctor 會說明）")
            return 1
        question = f"要重新安裝 v{latest}？(y/N): "
    elif is_newer:
        question = f"更新到 v{latest}？(y/N): "
    elif latest is None:
        if not force:
            out("查不到最新版")
            return 1
        pin = update.clean_release(current)
        if pin is None:  # a dev build and no known release: nothing sensible to reinstall
            out("查不到最新版（離線、連不到更新來源，或沒有權限；sampan doctor 會說明）")
            return 1
        question = f"要重新安裝 v{pin}？(y/N): "
    elif update.newer(latest, current):  # a dev build ahead of the newest release
        if not force:
            out(f"目前版本比最新版新（v{latest}）")
            return 0
        question = f"目前版本比最新版新；要改裝 v{latest} 嗎？(y/N): "
    else:
        if not force:
            out("已是最新版")
            return 0
        question = f"要重新安裝 v{latest}？(y/N): "
    if not yes:
        if not tty:
            out("要更新請在終端機執行，或加 --yes")
            return 2
        try:
            answer = ask(question)
        except EOFError:
            answer = ""
        if (answer or "").strip().lower() != "y":
            out("已取消")
            return 0
    ok = update.do_update(out, current=current, stream=stream, run=run, which=which, latest=pin,
                          force=not is_newer, reopen=False)
    if ok:
        try:
            for line in (notices or _after_update_notices)(run):
                out(line)
        except Exception:  # noqa: BLE001  a notice must never turn a done update into a failure
            pass
    return 0 if ok else 1


def _person_or_refuse(args, run):
    """For a command that is dispatched before the config is loaded (no config needed): the same refusal of an agent as in
    _dispatch, with the bare config (the agent gate stays on). Returns True when refused; who runs it unknown counts as an agent."""
    cmd = person_check.needs_person(args.cmd, args, True)
    return cmd is not None and person_check.refuse(bare_config(paths.config_path(), state_dir=paths.state_dir()), run, out, cmd)


def _token_cmd(args):
    from . import tokencmd
    from .runner import run
    if _person_or_refuse(args, run):
        return 2
    try:
        tokencmd.preflight(host=args.host, user=args.user)  # refuse before asking for a token that cannot be used
    except tokencmd.TokenError as e:
        out(str(e) if str(e).startswith("❌") else f"❌ {e}")
        return 1
    try:
        token = tokencmd.read_token()
    except tokencmd.TokenError as e:
        out(f"❌ {e}")
        return 1
    except (KeyboardInterrupt, EOFError):
        out("\n已取消")
        return 130
    try:
        return tokencmd.set_token(run, out, token, host=args.host, user=args.user)
    except KeyboardInterrupt:  # set_token has put the git settings back before it lets this through
        out("\n已取消（git 設定已還原）")
        return 130


def _set_repo_cmd(url):
    """sampan update --set-repo URL: write [update] repo into the config file (a person's: it decides what gets installed)."""
    from . import config_edit
    from .runner import run
    if _person_or_refuse(argparse.Namespace(cmd="update", set_repo=url), run):
        return 2
    from . import update
    try:
        norm = update.validate_repo(url)
    except update.RepoError as e:
        out(f"❌ {e}")
        return 1
    path = paths.config_path()
    if not path.exists():
        out(f"❌ 找不到設定檔 {path}；先執行 sampan init（第一次 init 會從環境變數 SAMPAN_REPO 寫入來源）")
        return 1
    try:
        text = path.read_text(encoding="utf-8")
        load_config(path, state_dir=paths.state_dir())  # a file that does not load before we touch it is not ours to blame later
    except OSError as e:
        out(f"❌ 讀不到設定檔，沒有改動：{e}")
        return 1
    except ConfigError as e:
        out(f"❌ 設定檔本身有問題（{e}），沒有改動；先修好再執行 --set-repo")
        return 1
    try:
        atomic_write(path, config_edit.set_update_repo(text, norm))
    except (OSError, ValueError) as e:
        out(f"❌ 寫入失敗，設定檔沒有改動：{e}")
        return 1
    try:
        load_config(path, state_dir=paths.state_dir())
    except ConfigError as e:
        try:
            atomic_write(path, text)  # the change made it unreadable (an [update] written in another way already there?): put it back
        except OSError:
            out(f"❌ 加上 [update] 之後設定檔讀不回來（{e}），而且還原失敗；請檢查 {path} 的 [update] 一段")
            return 1
        out(f"❌ 加上 [update] repo 之後設定檔讀不回來（{e}），已還原、沒有改動；檔案裡是不是已經用別的寫法（例如 update.repo = …）設過？")
        return 1
    out(f"✔ 已把更新來源設為 {norm}（{path} 的 [update] repo）")
    if os.environ.get(update.REPO_ENV):
        out("⚠ 環境變數 SAMPAN_REPO 有設，它會蓋過設定檔；要用設定檔的來源請 unset SAMPAN_REPO")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:2] == ["hook", "session-start"]:
        _hook_session_start()
    if argv[:1] == ["start"]:
        # old command: whatever arguments follow, only show the rename notice
        out("❌ sampan start 已改名為 sampan restore（sampan restore [名稱…] [--all] [--dry-run]）")
        return 2
    if argv[:1] == ["statusline"] and argv[1:] not in (["-h"], ["--help"]):
        # handled before argparse: the wrapped command's own --flags pass through unchanged
        return _statusline(argv[1:])
    if not argv:
        args = argparse.Namespace(cmd="ui", plain=False)
    elif argv[0] in ("claude", "codex") and argv[1:] != ["-h"] and argv[1:] != ["--help"]:
        # argparse's REMAINDER cannot hold back a leading --flag (e.g. --resume x); claude/codex arguments pass through unchanged
        args = argparse.Namespace(cmd=argv[0], rest=argv[1:])
    else:
        args = build_parser().parse_args(argv)
    if args.cmd == "init":
        return _init(args.no_launchd, args.yes, args.hook)
    if args.cmd == "token":
        return _token_cmd(args)
    if args.cmd == "update":
        try:
            if args.set_repo is not None:
                return _set_repo_cmd(args.set_repo)
            return _update_cmd(args.yes, args.force)
        except KeyboardInterrupt:
            out("\n已取消")
            return 130
    if _hub_host_command(args) and not paths.config_path().exists():
        # a hub host is the deployer's machine: it never ran `sampan init`. These commands read nothing from the config, so
        # a missing file is no reason to stop (a file that is there but broken still is: it is reported as before).
        # No migration and no upgrade notice: there is no registry here. The agent gate ([mcp] confirm) still applies.
        from .runner import run
        try:
            return _cmd_hub(bare_config(paths.config_path(), state_dir=paths.state_dir()), run, args)
        except KeyboardInterrupt:
            out("\n已取消")
            return 130
    try:
        cfg = load_config(paths.config_path(), state_dir=paths.state_dir())
    except ConfigError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
    try:
        return _dispatch(cfg, args)
    except KeyboardInterrupt:
        out("\n已取消")
        return 130


HUB_HOST_ACTIONS = ("serve", "install", "machines", "people", "approve", "revoke", "audit", "channel")


def _hub_host_command(args):
    """sampan hub serve / install / machines / approve / revoke / audit, and hub status --host: what runs on the hub host."""
    if args.cmd != "hub":
        return False
    return args.action in HUB_HOST_ACTIONS or (args.action == "status" and bool(getattr(args, "host", None)))


def _prompt_fn(isatty=None):
    """sampan new/restore in an interactive terminal (stdin and stdout are both a tty): ask by number when an agent stops at a startup menu.
    Returns (on_prompt or None, list of names of sessions where "go in and handle it myself" was chosen)."""
    tty = isatty() if isatty is not None else (sys.stdin.isatty() and sys.stdout.isatty())
    if not tty:
        return None, []
    from .prompts import plain_prompt, recording
    return recording(plain_prompt(out, input))


def _cmd_rc(cfg, run, args):
    """sampan rc: correct the Remote Control name of running sessions (see rc.py). A batch (--all, --profile) is shown
    first and asked about; without a terminal it needs --yes."""
    import os

    from . import rc, restart, status
    batch = args.all or bool(args.profile)
    if not args.names and not batch:
        out("❌ 要指定 session 名稱，或用 --all／--profile")
        return 2
    if args.profile and args.profile not in cfg.profiles:
        out(f"❌ 沒有這個 profile：{args.profile}")
        return 2
    refs = _resolve_refs(cfg, args.names, out)
    if refs is None:
        return 2
    own = os.environ.get("TMUX_PANE")
    plan = rc.plan_rc(cfg, status.status_rows(cfg, run), refs, everyone=args.all, profile=args.profile, own_pane=own)
    missing = [n for n, why in plan.skip if why == restart.NOT_FOUND]
    for n in missing:
        out(f"❌ 找不到 session：{n}")
    plan.skip[:] = [(n, why) for n, why in plan.skip if why != restart.NOT_FOUND]
    if not plan.todo:
        out("沒有可校正的 session。")
        for line in rc.skip_lines(plan.skip):
            out(line)
        return 2 if missing else 0
    if args.dry_run or batch:
        for line in rc.plan_lines(plan, limit=None if args.dry_run else 8):
            out(line)
        out(rc.CLUTTER)
    if args.dry_run:
        return 2 if missing else 0
    if batch and not args.yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            out("❌ 批次校正要在終端機確認（沒有終端機時要加 --yes；agent 只有在使用者要求批次時才可以加）")
            return 2
        if input("確定？(y/N) ").strip().lower() not in ("y", "yes"):
            out("已取消")
            return 0
    return max(rc.cmd_rc(cfg, run, out, plan, own_pane=own), 2 if missing else 0)


def _cmd_hub(cfg, run, args):
    """sampan connect / sampan hub: reading commands run for anyone; the ones that change something (keys, publishing, the
    daemon, approving or revoking a machine, serving) are refused to an agent while [mcp] confirm is on."""
    import os

    from . import hubcmd
    from .send import command_caller
    if args.cmd == "connect":
        if args.service and (args.action or args.once or args.print_only):
            out("❌ --service 只給 launchd／systemd 啟動常駐用，不能跟其他動作一起")
            return 2
        # --service is what the service manager starts: it does nothing but run the daemon. A lookup of "who runs this"
        # that cannot be made (ps unreadable) must not turn a restart into a refusal that KeepAlive repeats; but an
        # agent that the lookup does find is still refused, so the flag is no way around the gate for one
        if args.service:
            if cfg.mcp_confirm:
                from .send import CallerUnsure, lookup_caller, unsure_caller
                try:
                    found = lookup_caller(cfg, run, os.getpid())
                except CallerUnsure as e:
                    # nothing found and nothing readable (ps itself): let the restart through; an agent that was found
                    # but whose pane or registry could not be read is still an agent
                    found = unsure_caller(e) if len(e.args) > 1 and e.args[1] else None
                if found is not None and _agent_refused(cfg, found, out):
                    return 2
            acting = False
        else:
            acting = (args.action in (None, "keygen", "install", "uninstall", "restart", "configure", "login", "logout", "consent") or (args.action == "keys" and bool(args.keys_args))) \
                and not (args.action == "install" and args.print_only)
    else:
        acting = args.action in ("publish", "unpublish", "serve", "approve", "revoke") or (args.action == "install" and not args.print_only) \
            or (args.action == "people" and args.name is not None) or (args.action == "channel" and args.name not in ("list", "show"))
    if acting and cfg.mcp_confirm:
        if args.cmd == "hub" and args.action == "serve":
            # what a service manager starts and restarts (KeepAlive): a process table that cannot be read is no reason to
            # refuse (and be restarted forever); an agent that the lookup does find is still refused
            from .send import CallerUnsure, lookup_caller, unsure_caller
            try:
                caller = lookup_caller(cfg, run, os.getpid())
            except CallerUnsure as e:
                # only a process the service manager started itself (parent is init/launchd) gets the benefit of the doubt
                caller = unsure_caller(e) if (len(e.args) > 1 and e.args[1]) or os.getppid() != 1 else None
        else:
            caller = command_caller(cfg, run, os.getpid())
        if _agent_refused(cfg, caller, out):
            return 2
    if args.cmd == "connect":
        if args.action == "keygen":
            return hubcmd.cmd_keygen(cfg, out, rotate=args.rotate)
        if args.action == "keys":
            sub, kid = (args.keys_args + [None, None])[:2]
            return hubcmd.cmd_keys(cfg, out, sub, kid, force=args.force, yes=args.yes)
        if args.action == "status":
            return hubcmd.cmd_status(cfg, run, out)
        if args.action in ("configure", "login", "logout", "consent"):
            from . import login
            ui = login.terminal_ui(out)
            if args.action == "configure":
                return login.configure(cfg, ui, hub=args.hub, issuer=args.issuer, client_id=args.client_id, scope=args.scope,
                                       yes=args.yes)
            if args.action == "login":
                return login.log_in(cfg, ui, hub=args.hub, issuer=args.issuer, client_id=args.client_id, scope=args.scope,
                                    yes=args.yes, browser=args.browser)
            return login.consent(cfg, ui) if args.action == "consent" else login.logout(cfg, ui)
        if args.action == "restart":
            return hubcmd.cmd_restart(cfg, run, out)
        if args.action in ("install", "uninstall"):
            return hubcmd.cmd_service(cfg, run, out, args.action, print_only=args.print_only, yes=args.yes)
        return hubcmd.cmd_connect(cfg, run, out, once=args.once)
    action = args.action
    if action in ("publish", "unpublish", "approve", "revoke") and not args.name:
        out(f"❌ sampan hub {action} 要給名稱")
        return 2
    if action == "publish":
        return hubcmd.cmd_publish(cfg, out, args.name, args.alias)
    if action == "unpublish":
        return hubcmd.cmd_unpublish(cfg, out, args.name)
    if action == "peers":
        return hubcmd.cmd_peers(cfg, out)
    if action == "status":
        return hubcmd.cmd_hub_status(args, out) if args.host else hubcmd.cmd_status(cfg, run, out)
    if action == "install":
        return hubcmd.cmd_hub_install(cfg, args, out)
    return {"serve": hubcmd.cmd_serve, "machines": hubcmd.cmd_machines, "people": hubcmd.cmd_people, "approve": hubcmd.cmd_approve,
            "channel": hubcmd.cmd_channel,
            "revoke": hubcmd.cmd_revoke, "audit": hubcmd.cmd_audit}[action](args, out)


def _agent_refused(cfg, caller, out):
    """While [mcp] confirm is on, an agent (not a person at the terminal) may not run an acting command through its
    shell: print why and return True. caller None = not looked up (confirm off)."""
    from .send import AGENT_REFUSED, caller_kind
    if not cfg.mcp_confirm or caller is None or caller_kind(caller) == "terminal":
        return False
    out("❌ " + AGENT_REFUSED)
    return True


def _resolve_refs(cfg, refs, out):
    """Session names for refs given as name, id or unique id prefix (ids.resolve against the registry). A ref that
    matches nothing is passed on as typed (the command says its own "not found", and may know unregistered tmux
    sessions); an ambiguous one prints why and gives None. A registry that cannot be read passes everything on."""
    from . import ids
    from .registry import RegistryError, load_rows
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError:
        return list(refs)
    names = []
    for ref in refs:
        r = ids.resolve(rows, ref)
        if isinstance(r, str):
            if not r.startswith("找不到"):
                out(f"❌ {r}")
                return None
            parts = ref.split()
            if len(parts) > 1 and all(not isinstance(ids.resolve(rows, p), str) for p in parts):
                out(f"❌ 找不到 session：「{ref.strip()}」")
                out(f"   這像是 {len(parts)} 個名稱黏成一個參數（zsh 的 $L 不會自動拆開：用 ${{=L}}，或把名稱分開寫）")
                return None
            names.append(ref)
        else:
            names.append(r.tmux)
    return names


def _resolve_one(cfg, ref, out):
    names = _resolve_refs(cfg, [ref], out)
    return None if names is None else names[0]


def _folder_sessions(cfg, folder):
    """The sessions in folder and its subfolders (sorted), or why not (str)."""
    from . import folders
    path = folder.strip().strip("/")
    if not path:
        return "--folder 要給資料夾路徑（最上層的 session 請直接列名稱）"
    try:
        tree = folders.load(cfg.state_dir)
    except folders.FoldersError as e:
        return str(e)
    if path not in tree.folders:
        return f"沒有資料夾「{path}」（sampan folder list 看）"
    names = sorted(folders.sessions_under(tree, path))
    return names or f"資料夾「{path}」裡沒有 session"


def _switch_many(cfg, run, out, args, refs):
    """sampan switch with several names, --folder or --from: plan, confirm, switch one by one."""
    import os

    from .send import command_caller
    from .switch_many import cmd_switch_many
    if not args.dry_run and _agent_refused(cfg, command_caller(cfg, run, os.getpid()) if cfg.mcp_confirm else None, out):
        return 2
    tty = sys.stdin.isatty() and sys.stdout.isatty()
    on_prompt, want = _prompt_fn()
    over = _over_limit(cfg, run, args, out)
    if over is None:
        return 2
    rc = cmd_switch_many(cfg, run, out, input if tty else None, refs, args.profile, folder=args.folder,
                         from_profile=args.from_profile, dry_run=args.dry_run, yes=args.yes,
                         own_pane=os.environ.get("TMUX_PANE"), on_prompt=on_prompt, no_launch=args.no_launch,
                         over_limit=over)
    return _go_in(run, want, rc)


def _go_in(run, want, rc):
    """"Go in and handle it myself" was chosen: attach to that session (switch-client inside tmux, exec tmux attach outside)."""
    if not want:
        return rc
    import os

    from .ui import _attach
    _attach(run, out, want[-1], _current_tmux_session(run), os.execvp)
    return rc


def _dispatch(cfg, args):
    import os

    from .runner import run

    cmd = args.cmd
    if cmd == "migrate":
        from .migrate import cmd_migrate
        return cmd_migrate(cfg, out, dry_run=args.dry_run, revert=args.revert)
    # commands that stop, restart, reattach or move sessions are a person's: refused before anything runs (person.py)
    person_cmd = person_check.needs_person(cmd, args, cfg.mcp_confirm)
    if person_cmd is not None and person_check.refuse(cfg, run, out, person_cmd):
        return 2
    if cmd != "doctor":
        # every command that reads or writes state sees the new formats; a failed migration stops it (files as they
        # were). Dispatches (0.17) stop only the commands that use them: save, status, ui… go on after a revert.
        from . import migrate
        serve = cmd == "mcp" and args.action == "serve"
        touches = serve or cmd in ("send", "send-batch", "dispatches", "tree-op") or (cmd == "new" and args.message is not None)
        rc = migrate.ensure(cfg, _err if serve else out, touches_dispatches=touches)
        if rc:
            return rc
        if _shows_upgrade_notice(args):
            _upgrade_notice(cfg, run, out)
    if cmd == "ui":
        from .detach_key import ensure as detach_fn
        from .ui import cmd_ui, curses_ui
        from .update import Checker
        interactive = not args.plain and sys.stdin.isatty() and sys.stdout.isatty()
        where = dict(current_session=_current_tmux_session(run), own_pane=os.environ.get("TMUX_PANE"))
        checker = Checker(version(), cfg.state_dir)
        checker.load_cache()
        argv = sys.argv[1:]  # after a successful update with U, re-run with the same arguments
        if interactive:
            checker.start()  # check for a new version in the background: the list appears first
            from .ui.daemon_watch import make_watcher
            from .ui.dispatch_watch import make_dispatch_watcher
            from .ui.resource_bar import ResourceWatcher
            from .update import show_pending_notices
            return curses_ui(cfg, run, out, **where, updater=checker, argv=argv, watcher=make_watcher(cfg, run),
                             limit_override=_can_override(cfg, run),
                             dispatch_watcher=make_dispatch_watcher(cfg, run), detach_fn=detach_fn,
                             resource_watcher=ResourceWatcher(cfg, run) if cfg.resource_bar else None,
                             notices_fn=lambda o: show_pending_notices(cfg, run, o))
        _upgrade_notice(cfg, run, out)
        import subprocess

        from .prompts import plain_prompt
        from .ui.resource_bar import plain_line_now
        return cmd_ui(cfg, run, out, **where, picker_fn=None, restore_picker_fn=None, adopt_picker_fn=None, loop=True,
                      attach_fn=subprocess.call, updater=checker, argv=argv, prompt_fn=plain_prompt(out, input),
                      detach_fn=detach_fn, limit_override=_can_override(cfg, run),
                      resource_line_fn=lambda rows: plain_line_now(cfg, run, rows))
    if cmd == "claude":
        from .launch import cmd_claude, disabled_problem
        rest = list(args.rest)
        profile = rest.pop(0) if rest and not rest[0].startswith("-") else None
        if profile is not None and disabled_problem(cfg, profile):
            out(disabled_problem(cfg, profile))
            return 2
        if profile is not None and profile not in cfg.profiles:
            # a word that is not a profile must not be handed to claude as a prompt (a mistyped profile name would start a new conversation in the default profile)
            out(f"❌ 沒有這個 profile：{profile}（可用：{', '.join(cfg.profiles)}）")
            return 2
        _warn_limits(cfg, run, out)
        return cmd_claude(cfg, run, out, input, profile, rest)
    if cmd == "codex":
        from .launch import cmd_codex
        return cmd_codex(cfg, list(args.rest), out=out)
    if cmd == "save":
        from .save import cmd_save
        return cmd_save(cfg, run, out, quiet=args.quiet, dry_run=args.dry_run)
    if cmd == "restore":
        from .restore import cmd_restore
        names = _resolve_refs(cfg, args.names, out)
        if names is None:
            return 2
        on_prompt, want = _prompt_fn()
        over = _over_limit(cfg, run, args, out)
        if over is None:
            return 2
        rc = cmd_restore(cfg, run, out, input, names=tuple(names), select_all=args.all, dry_run=args.dry_run,
                         on_prompt=on_prompt, interactive=bool(sys.stdin and sys.stdin.isatty()),
                         **({"over_limit": True} if over else {}))
        return _go_in(run, want, rc)
    if cmd == "adopt":
        from .adopt import cmd_adopt
        from .ui import curses_adopt_checklist
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        return cmd_adopt(cfg, run, out, input, dry_run=args.dry_run,
                         picker_fn=curses_adopt_checklist if interactive else None)
    if cmd == "send":
        from .send import cmd_send, command_caller
        # an agent running this through its shell tool is that session (or unregistered), not a person at the terminal
        caller = command_caller(cfg, run, os.getpid())
        if _agent_refused(cfg, caller, out):
            return 2
        to = _resolve_one(cfg, args.name, out)
        if to is None:
            return 2
        message = sys.stdin.read() if args.message == "-" else args.message
        return cmd_send(cfg, run, out, to, message, wait=args.wait, timeout=args.timeout, caller=caller,
                        raw=args.raw, restore=args.restore, profile=args.profile)
    if cmd == "send-batch":
        from .send import cmd_send_batch, command_caller
        if bool(args.names) == (args.folder is not None):
            out("❌ 給 session 名稱，或用 --folder 給資料夾，二選一")
            return 2
        names = _resolve_refs(cfg, args.names, out) if args.folder is None else _folder_sessions(cfg, args.folder)
        if names is None:
            return 2
        if isinstance(names, str):
            out(f"❌ {names}")
            return 2
        caller = command_caller(cfg, run, os.getpid())
        if _agent_refused(cfg, caller, out):
            return 2
        message = sys.stdin.read() if args.message == "-" else args.message
        return cmd_send_batch(cfg, run, out, names, message, raw=args.raw, wait=args.wait, timeout=args.timeout,
                              caller=caller, restore=args.restore, profile=args.profile)
    if cmd == "dispatches":
        from .send import cmd_cancel, cmd_dispatches, cmd_inbox, cmd_resend, cmd_search, cmd_show
        if args.wait is not None and args.action != "show":
            out("❌ --wait 只能跟 show 一起用：sampan dispatches show <編號> --wait 秒")
            return 2
        if args.action == "search":
            return cmd_search(cfg, out, args.id, from_=args.from_ or [], to=args.to or [], since=args.since,
                              until=args.until, state=args.state, limit=args.limit)
        if args.action == "inbox":
            if not args.id:
                out("❌ 用法：sampan dispatches inbox <session>")
                return 2
            return cmd_inbox(cfg, out, args.id)
        if args.action in ("cancel", "show", "resend"):
            if not args.id:
                out(f"❌ 用法：sampan dispatches {args.action} <編號>")
                return 2
            if args.action == "show":
                return cmd_show(cfg, run, out, args.id, wait=args.wait or 0)
            from .send import command_caller
            if _agent_refused(cfg, command_caller(cfg, run, os.getpid()) if cfg.mcp_confirm else None, out):
                return 2
            if args.action == "resend":
                return cmd_resend(cfg, run, out, args.id)
            return cmd_cancel(cfg, out, args.id)
        return cmd_dispatches(cfg, out, all_=args.all, by_target=args.by_target)
    if cmd == "tree-op":
        from . import treeop
        return treeop.run(cfg, run, args.id, out)
    if cmd == "tree":
        from .treecmd import cmd_tree
        return cmd_tree(cfg, run, out, args.action, list(args.args), none=args.none, as_json=args.json, ask=input,
                        dry_run=args.dry_run, runtime=args.runtime)
    if cmd == "ctx":
        from .ctxcmd import cmd_ctx
        return cmd_ctx(cfg, run, out, args.action, list(args.args), clear=args.clear)
    if cmd == "wake":
        from .wakecmd import cmd_wake
        return cmd_wake(cfg, run, out, args.action, list(args.names))
    if cmd == "notify":
        from .notify import cmd_notify
        return cmd_notify(cfg, run, out, args.action, list(args.args))
    if cmd == "folder":
        from .folder_cmd import cmd_folder
        return cmd_folder(cfg, out, args.action, list(args.args), merge=args.merge)
    if cmd == "mcp" and args.action in ("install", "uninstall"):
        from . import mcp_install
        from .doctor import current_sampan
        from .runner import run
        if args.action == "install":
            # looked up only when consent could be given at all: the flag, or a terminal that would be asked
            could = args.allow_channel or args.allow_local_channel or (not args.dry_run and bool(sys.stdin and sys.stdin.isatty()))
            person = could and _channel_consent_by_a_person(cfg, run)
            if (args.allow_channel or args.allow_local_channel) and not person:
                out("❌ " + CHANNEL_AGENT_REFUSED)
                return 2
            if args.allow_local_channel and not args.profile:
                out("❌ " + LOCAL_CHANNEL_NEEDS_PROFILE)
                return 2
            local = person and _want_local_channel_allow(cfg, args) or []
            allow = _want_inbox_allow(args.allow_inbox, dry_run=args.dry_run)
            return mcp_install.install(cfg, run, out, sampan_path=current_sampan(), dry_run=args.dry_run, profiles=args.profile,
                                       allow_inbox=allow, allow_local_channel=local,
                                       allow_channel=person and _want_channel_allow(args.allow_channel, dry_run=args.dry_run))
        return mcp_install.uninstall(cfg, run, out, dry_run=args.dry_run, profiles=args.profile)
    if cmd == "mcp":
        from . import mcp_server, procs
        from .runner import no_stdin
        run = no_stdin(run)  # a child must never read the JSON-RPC stream on our stdin
        ppid = os.getppid()
        caller = mcp_server.identify_caller(cfg, run, ppid)
        parent_agent = mcp_server.parent_is_agent(run, ppid)  # once: our parent does not change
        proto = sys.stdout
        sys.stdout = sys.stderr  # stdout carries only protocol messages: anything printed by accident goes to stderr
        try:
            return mcp_server.serve(cfg, run, sys.stdin.buffer, proto, caller=caller,
                                    resolve=lambda: mcp_server.lookup_caller(cfg, run, ppid), parent_agent=parent_agent,
                                    start_of=lambda pid: procs.start_time(pid, run))
        finally:
            sys.stdout = proto
    if cmd == "machine":
        from . import machine
        if args.name is None:
            m = machine.load_or_create(cfg.path)
            out(f"機器 id：{m.id or '（讀不到 machine.toml）'}")
            out(f"名稱：{m.name}")
            return 0
        from .send import command_caller
        if _agent_refused(cfg, command_caller(cfg, run, os.getpid()) if cfg.mcp_confirm else None, out):
            return 2
        m = machine.rename(cfg.path, args.name)
        if isinstance(m, str):
            out(f"❌ {m}")
            return 2
        out(f"✔ 機器名稱改成「{m.name}」（id {m.id} 不變）")
        return 0
    if cmd == "status":
        from .status import cmd_status
        return cmd_status(cfg, run, out)
    if cmd == "limits":
        from . import limits
        return limits.cmd_limits(cfg, run, out, calibrate=args.action == "calibrate")
    if cmd == "restart":
        from . import restart, status
        own = os.environ.get("TMUX_PANE")
        refs = _resolve_refs(cfg, args.names, out)
        if refs is None:
            return 2
        plan = restart.plan_restart(status.status_rows(cfg, run), refs, resume_stopped=True, own_pane=own)
        missing = [n for n, why in plan.skip if why == restart.NOT_FOUND]
        for n in missing:
            out(f"❌ 找不到 session：{n}")
        plan.skip[:] = [(n, why) for n, why in plan.skip if why != restart.NOT_FOUND]
        if not plan.restart and not plan.resume:
            if not plan.skip:
                return 2
            out("沒有可重開的 session。" + restart.skip_text(plan.skip))
            return 1
        on_prompt, _want = _prompt_fn()
        over = _over_limit(cfg, run, args, out)
        if over is None:
            return 2
        return restart.cmd_restart(cfg, run, out, input, plan, own_pane=own, on_prompt=on_prompt,
                                   **({"over_limit": True} if over else {}))
    if cmd == "rc":
        return _cmd_rc(cfg, run, args)
    if cmd == "channel":
        return _cmd_channel(cfg, run, args)
    if cmd == "local-channel":
        return _cmd_local_channel(cfg, run, args)
    if cmd in ("connect", "hub"):
        return _cmd_hub(cfg, run, args)
    if cmd == "model":
        from . import session_run
        from .send import command_caller
        if args.clear and args.model is not None:
            out("用法：sampan model NAME MODEL，或 sampan model NAME --clear，或 sampan model [NAME]（列出）")
            return 2
        setting = args.clear or args.model is not None
        if setting and _agent_refused(cfg, command_caller(cfg, run, os.getpid()) if cfg.mcp_confirm else None, out):
            return 2
        name = _resolve_one(cfg, args.name, out) if args.name is not None else None
        if args.name is not None and name is None:
            return 2
        return session_run.cmd_model(cfg, out, name, args.model, clear=args.clear)
    if cmd in ("new", "stop", "move", "switch", "rename", "alias", "forget", "retire", "activate"):
        from . import session_run
        if cmd == "new":
            on_prompt, want = _prompt_fn()
            extra = {}
            if args.folder is not None:
                extra["folder"] = args.folder
            if args.message is not None:
                from .send import command_caller
                caller = command_caller(cfg, run, os.getpid())
                if _agent_refused(cfg, caller, out):
                    return 2
                extra["message"] = sys.stdin.read() if args.message == "-" else args.message
                extra.update(caller=caller, notify=False)
            if args.model is not None:
                extra["model"] = args.model
            over = _over_limit(cfg, run, args, out)
            if over is None:
                return 2
            if over:
                extra["over_limit"] = True
            rc = session_run.cmd_new(cfg, run, out, args.name, args.target, args.cwd, dry_run=args.dry_run,
                                     on_prompt=on_prompt, **extra)
            if rc == 0 and not args.dry_run and not want:  # the command returns to the shell: say where the session went
                out(f"✔ {args.name} 在背景執行；要進去：sampan 畫面選它，或 tmux attach -t {args.name}")
            return _go_in(run, want, rc)
        if cmd == "switch":
            args.profile, refs = args.words[-1], args.words[:-1]
            if bool(refs) == (args.folder is not None):
                out("用法：sampan switch NAME... PROFILE，或 sampan switch --folder 路徑 PROFILE")
                return 2
            if args.folder is not None or len(refs) > 1 or args.from_profile:
                return _switch_many(cfg, run, out, args, refs)
            args.name = refs[0]
        if cmd in ("rename", "alias", "move", "switch", "retire", "activate"):
            args.name = _resolve_one(cfg, args.name, out)  # name, id or unique id prefix → the session's name
            if args.name is None:
                return 2
        if cmd == "stop":
            names = _resolve_refs(cfg, args.names, out)
            if names is None:
                return 2
            return session_run.cmd_stop(cfg, run, out, names=tuple(names), profile=args.profile,
                                        force=args.force, dry_run=args.dry_run, timeout=args.timeout,
                                        keep_tmux=args.keep_tmux, verbose=args.verbose,
                                        own_pane=os.environ.get("TMUX_PANE"))
        if cmd == "rename":
            return session_run.cmd_rename(cfg, run, out, args.name, args.new)
        if cmd == "alias":
            from .send import command_caller
            if _agent_refused(cfg, command_caller(cfg, run, os.getpid()) if cfg.mcp_confirm else None, out):
                return 2
            if args.clear == (args.alias is not None):
                out("用法：sampan alias NAME ALIAS，或 sampan alias NAME --clear")
                return 2
            return session_run.cmd_alias(cfg, out, args.name, args.alias, clear=args.clear)
        if cmd == "forget":
            # each name on its own (own lock, own log line); a failure does not stop the rest, the worst code is returned
            refs = _resolve_refs(cfg, args.names, out)
            if refs is None:
                return 2
            return max(session_run.cmd_forget(cfg, run, out, n, dry_run=args.dry_run) for n in dict.fromkeys(refs))
        if cmd == "switch":
            on_prompt, want = _prompt_fn()
            over = _over_limit(cfg, run, args, out)
            if over is None:
                return 2
            rc = session_run.cmd_switch(cfg, run, out, args.name, args.profile, dry_run=args.dry_run,
                                        timeout=args.timeout, own_pane=os.environ.get("TMUX_PANE"),
                                        on_prompt=on_prompt, no_launch=args.no_launch,
                                        **({"over_limit": True} if over else {}))
            return _go_in(run, want, rc)
        if cmd == "move":
            over = _over_limit(cfg, run, args, out)
            if over is None:
                return 2
            return session_run.cmd_move(cfg, run, out, args.name, args.dest, dry_run=args.dry_run,
                                        timeout=args.timeout, own_pane=os.environ.get("TMUX_PANE"),
                                        **({"over_limit": True} if over else {}))
        if cmd == "retire":
            return session_run.cmd_retire(cfg, run, out, args.name, no_stop=args.no_stop, dry_run=args.dry_run,
                                          force=args.force, own_pane=os.environ.get("TMUX_PANE"))
        return session_run.cmd_activate(cfg, run, out, args.name)
    if cmd == "plugins":
        from . import plugins
        if args.action == "status":
            return plugins.cmd_plugins_status(cfg, out)
        return plugins.cmd_sync(cfg, run, out, profile=args.profile, dry_run=args.dry_run, prune=args.prune)
    if cmd == "profile":
        from . import profile_ops
        if args.action == "list":
            return profile_ops.cmd_profile_list(cfg, run, out)
        if args.action == "rename":
            return profile_ops.cmd_profile_rename(cfg, run, out, args.old, args.new)
        if args.action == "disable":
            return profile_ops.cmd_profile_disable(cfg, run, out, args.name)
        if args.action == "enable":
            return profile_ops.cmd_profile_enable(cfg, run, out, args.name)
        if args.action == "forget":
            return profile_ops.cmd_profile_forget(cfg, run, out, input, args.name)
        from .init import cmd_profile_add
        return cmd_profile_add(cfg, run, out, args.name, dir=args.dir, home=cfg.home, codex=args.codex)
    if cmd == "doctor":
        from .doctor import cmd_doctor
        return cmd_doctor(cfg, run, out)
    return 2
