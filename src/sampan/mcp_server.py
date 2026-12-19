"""`sampan mcp serve`: a stdio MCP server that lets an agent use sampan's send core as tools.

Interface layer. The transport is newline-delimited JSON-RPC 2.0: one message per line, UTF-8 in, ASCII-only JSON out
(stdout carries protocol messages and nothing else). The main thread reads stdin; each tools/call runs in its own
thread, because a tool may wait for a reply. The tools that act (ACTING_TOOLS) are not asked about here: with
`[mcp] confirm` on, tools/list marks them `_meta["anthropic/requiresUserInteraction"] = true`, so the agent's own
permission prompt asks the user, even in auto mode. A background thread advances this caller's pending dispatches
every 3 seconds while the server is alive. Every write to stdout holds one lock.
"""
import copy
import json
import os
import secrets
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from . import (
    channel,
    channel_local,
    channel_remote,
    ctxalerts,
    ctxguard,
    dispatch,
    folders,
    heartbeat,
    ids,
    inbox,
    limits,
    machine,
    remote,
    resources,
    send,
    send_restore,
    session_run,
    tree,
    treecmd,
    treegate,
    treeop,
    wakeswitch,
)
from . import hubproto as hp
from .config import Reloader
from .procs import list_procs
from .prompts import SKIP
from .registry import RegistryError, load_rows
from .send import Caller, CallerUnsure, lookup_caller  # noqa: F401  (CallerUnsure, lookup_caller re-exported)
from .status import status_rows, status_rows_light
from .update import current_version

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26")  # the first is answered when the client asks for another one
BEAT_ROWS_S = 5  # a heartbeat does not use the round's rows once they are older than this (a /clear in between would be written back)
BEAT_S = 30  # the heartbeat is written at most this often (it must stay well under heartbeat.HEARTBEAT_S)
WATCH_S = 3
WAIT_MAX_S = 60  # a tool call may not block longer than this (MCP clients time tool calls out themselves)
INTERACTION_META = "anthropic/requiresUserInteraction"
ACTING_TOOLS = ("send", "send_batch", "new_session", "cancel_dispatch", "folder_move", "resend")
# clientInfo.name of the clients known to ask the user for a tool marked INTERACTION_META (checked 2026-10-27:
# Claude Code 2.1.287 sends "claude-code", Codex 0.164.0 sends "codex-mcp-client")
ASKING_CLIENTS = {"claude-code", "codex-mcp-client"}  # Codex: only with approval_mode = "prompt" (codex_approval)
NOT_ASKING = "這個 client 不會先問使用者；要用請在 config 設 [mcp] confirm = false"
CODEX = "codex-mcp-client"
CLAUDE_CODE = "claude-code"  # its permission prompt shows a tool's whole arguments (the cwd new_session will trust)
# basename of the command of the process that must have started the server (checked 2026-10-27: Claude Code runs
# `claude`, Codex runs `…/.codex/packages/app-server-daemon/releases/<version>/bin/codex`)
AGENT_PARENTS = ("claude", "codex")
CODEX_NOT_PROMPT = "Codex 的 sampan 工具沒設成每次詢問（{path}）：跑 sampan mcp install"

SUMMARY_MAX = 300  # characters of the `summary` the sending agent writes for the person who approves a send
SUMMARY_DESC = ("給核准的人看：這次傳送的目的與主要內容，2–4 句，用使用者的語言；這是你的說明，核准的人會對照全文"
                f"（1–{SUMMARY_MAX} 字，不會傳給對方）")
SUMMARY_DESC_RAW = SUMMARY_DESC + "；raw=true（一行指令）時可以不帶"
SUMMARY_DESC_OPT = f"選填：給自己的紀錄看的說明（最多 {SUMMARY_MAX} 字，不會傳給對方）"

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


def _str(desc):
    return {"type": "string", "description": desc}


def _summary_arg(args, required=True):
    """The `summary` of a tool call: the sending agent's own note for whoever approves it. "" when it is not given
    and not required; a ToolError (in Chinese, saying what to add) when it is required and missing, not a string,
    blank, longer than SUMMARY_MAX or holding a character that must not reach a terminal."""
    v = args.get("summary")
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ToolError("缺少 summary：這個工具要先寫一段 summary（2–4 句：這次傳送的目的與主要內容，用使用者的語言，"
                            f"最多 {SUMMARY_MAX} 字，核准的人會看到），請補上再送一次")
        return ""
    if not isinstance(v, str):
        raise ToolError("參數 summary 要是字串（2–4 句的說明）")
    v = v.strip()
    if len(v) > SUMMARY_MAX:
        raise ToolError(f"summary 太長（{len(v)} 字，最多 {SUMMARY_MAX} 字）：請縮短成 2–4 句再送一次")
    if bad := hp.unsafe_char(v):
        raise ToolError(f"summary 含不能顯示的字元（{bad}）：請去掉再送一次")
    return v


TOOLS = [
    {"name": "list_sessions",
     "description": "列出 sampan 登記的 session：名稱、id（完整；其他工具可用名稱或 id 前 8 碼以上指定）、machine（這台機器的 id）、agent、profile、目錄、所在資料夾（folder，\"\" 是最上層）、別名（alias，沒設是 \"\"）、"
                    "狀態（state，舊版的合併顯示值：running 才收得到訊息，retired 的一律是 retired）、registry（登記表怎麼標：active／retired／空字串＝沒登記）、live（實際有沒有在跑：running／stopped／unknown）、忙／閒（activity）、最後活動、叫醒（wake：on＝停著時收到 hub 頻道訊息會被接回、閒置太久會自動停；suspended＝連續叫醒失敗暫停中；""＝沒開；只有人在終端機能開關）。頂層另有 machine（id 與名稱）。唯讀。"
                    "頂層 limits：執行中數量與上限、各擁有者數量、記憶體燈號（green／yellow／red／unknown；red 時開新 session 會被擋）與讀數——開新 session（new_session、send 的 restore）前先看這個。"
                    "remote=true 時另列你自己其他機器上已發布的 session（remote_machines：機器、session、忙閒；要用「機器/session」寫法 send）。",
     "inputSchema": {"type": "object", "properties": {
         "remote": {"type": "boolean", "default": False,
                    "description": "也列出自己其他機器上已發布的 session（來自 hub，要 sampan connect 在跑）"}}}},
    {"name": "send",
     "description": "傳一則訊息給另一個執行中的 sampan session（對方閒著才送，忙就排隊）。回傳派工編號；"
                    "wait=true 時最多等 60 秒，做完就連回覆一起回。沒等到的，完成或失敗時會在你的 session 送出一則通知，"
                    "或用 dispatch_result 查。對方已停止時，restore=true 會先接回它再送（預設不接回）。"
                    "session 也可以寫「機器/session」（例如 laptop/proj-a），送到你自己另一台機器上已發布的 session（經 hub；"
                    "不支援 restore、profile、raw）。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC_RAW),
         "session": _str("對方的 session 名稱或 id（前 8 碼以上；list_sessions 看）"),
         "message": _str("要送的訊息"),
         "wait": {"type": "boolean", "description": "等回覆（最多 60 秒）", "default": False},
         "raw": {"type": "boolean", "default": False,
                 "description": "直接送：不加 sampan 的轉送標頭，讓對方的 Claude 當作指令執行（例如 /compact）；"
                                "只限 Claude，一行、以 / 開頭、最多 500 字"},
         "restore": {"type": "boolean", "default": False,
                     "description": "對方已停止（不是 retired）時，先照 sampan restore 接回同一段對話、等它閒下來再送；接回會多吃記憶體"
                                "（Mac 16G 同時最多接回 2 個，其餘排隊），所以預設 false。retired 的照舊拒絕，要先 sampan activate。"
                                "接回與等待都在背景做，呼叫會立刻回派工編號；接回失敗（停在信任提示、逾時…）派工標 failed 並寫原因。不能跟 raw 一起用"},
         "profile": {"type": "string",
                     "description": "對方已停止、要接回時改用這個 profile（等同接回前先 sampan switch：逐字稿搬過去、登記表永久改成它）；"
                                    "必須搭配 restore=true；只限已停止的 Claude session，執行中、retired、Codex 都拒絕。核准畫面看得到這個參數"},
         "context_k": {"type": "integer", "minimum": 1,
                       "description": "接回 context 很大的對話時要帶：你看過的對方 context 用量，單位千 tokens。對方是已停止的，"
                                      "context 超過 [tree] soft_ctx（預設 250k）才需要，數字不能低於現在實際用量（無條件進位到千）；"
                                      "超過 [tree] hard_ctx（預設 400k）一律拒絕，只有人能在終端機 sampan restore。核准畫面看得到這個參數"}},
         "required": ["summary", "session", "message"]}},
    {"name": "send_batch",
     "description": "同一則訊息一次送給多個 session。只送給執行中而且閒著的；忙的、沒在跑的（還有 raw 給 Codex 的）"
                    "不排隊，列在 skipped 附原因（restore=true 時，已停止的不跳過：排隊、接回後再送，同時最多接回 2 個）。回傳批次編號與每一筆派工；wait=true 時最多等 60 秒等整批做完。"
                    "沒等到的，整批做完時會在你的 session 送出一則通知，或用 dispatch_result 帶批次編號查。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC_RAW),
         "sessions": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                      "description": "對方的 session 名稱或 id（前 8 碼以上；list_sessions 看；不能重複）"},
         "message": _str("要送的訊息"),
         "raw": {"type": "boolean", "default": False,
                 "description": "直接送：不加 sampan 的轉送標頭，讓對方的 Claude 當作指令執行（例如 /compact）；"
                                "只限 Claude，一行、以 / 開頭、最多 500 字"},
         "wait": {"type": "boolean", "description": "等整批做完（最多 60 秒）", "default": False},
         "restore": {"type": "boolean", "default": False,
                     "description": "對方已停止（不是 retired）時，先照 sampan restore 接回同一段對話、等它閒下來再送；接回會多吃記憶體"
                                "（Mac 16G 同時最多接回 2 個，其餘排隊），所以預設 false。retired 的照舊拒絕，要先 sampan activate。"
                                "接回與等待都在背景做，呼叫會立刻回派工編號；接回失敗（停在信任提示、逾時…）派工標 failed 並寫原因。不能跟 raw 一起用"},
         "profile": {"type": "string",
                     "description": "對方已停止、要接回時改用這個 profile（等同接回前先 sampan switch：逐字稿搬過去、登記表永久改成它）；"
                                    "必須搭配 restore=true；只限已停止的 Claude session，執行中、retired、Codex 都拒絕。核准畫面看得到這個參數"},
         "context_k": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 1},
                       "description": "接回 context 很大的對話時要帶，{session 名稱或 id: 你看過的 context 用量（千 tokens）}。"
                                      "只有已停止、context 超過 [tree] soft_ctx（預設 250k）的對象需要，數字不能低於現在實際用量（無條件進位到千）；"
                                      "超過 [tree] hard_ctx（預設 400k）的對象一律列進 skipped，只有人能在終端機 sampan restore。核准畫面看得到這個參數"}},
         "required": ["summary", "sessions", "message"]}},
    {"name": "new_session",
     "description": "開一個新的 sampan session，並把 message 當作它的第一個 prompt。回傳派工編號，之後用 dispatch_result 看回覆。"
                    "開之前先看 list_sessions 的 limits：記憶體紅燈（memory = red）或超過數量上限（block 模式）時會被拒絕，這裡不能越過，請使用者在終端機（--over-limit）或畫面上處理。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC),
         "name": _str("新 session 的名稱（不能含 . 或 :）"),
         "target": _str("claude:<profile>、<profile>（當成 claude）或 codex"),
         "cwd": _str("工作目錄"),
         "message": _str("開場訊息"),
         "folder": _str("選填：放進哪個 sampan 資料夾（例如 客戶/甲），沒有就建立"),
         "model": _str("選填：這個 Claude session 用的模型（--model 的值，例如 opus[1m]、sonnet）；記在登記表、之後每次啟動都帶，"
                       "只影響這個 session，不改 profile 的設定；Codex 不適用；核准畫面看得到")},
         "required": ["summary", "name", "target", "cwd", "message"]}},
    {"name": "folder_move",
     "description": "把 session 搬進 sampan 畫面上的資料夾（沒有就建立；folder 給 \"/\" 是搬回最上層）。"
                    "只改畫面上的分組，不影響 session 本身。",
     "inputSchema": {"type": "object", "properties": {
         "sessions": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                      "description": "要搬的 session 名稱或 id（前 8 碼以上；list_sessions 看）"},
         "folder": _str("目的資料夾路徑，例如 客戶/甲；\"/\" 是最上層")},
         "required": ["sessions", "folder"]}},
    {"name": "dispatch_result",
     "description": "看一筆派工的狀態（queued／sent／done／failed／cancelled）、回覆（最新那段）與原因；wait 秒數內（最多 60）等它做完。"
                    "也列細分狀態（status）、每段回覆（replies）、每次送達（deliveries）、最後一次門鈴（last_ring）、"
                    "和哪些派工一起送（merged_with）。id 給批次編號（b 開頭、5 碼）時看整批。唯讀。",
     "inputSchema": {"type": "object", "properties": {
         "id": _str("派工編號，或 send_batch 的批次編號"),
         "wait": {"type": "integer", "description": "最多等幾秒（0–60）", "minimum": 0, "maximum": WAIT_MAX_S,
                  "default": 0}},
         "required": ["id"]}},
    {"name": "stop_child",
     "description": "停掉你自己的下級 session（要先由人在終端機 sampan tree enable 開啟，且那個 session 是人設定或確認過的你的直屬下級、"
                    "同一個 owner、不在 never_stop、閒著、沒有未完成的派工、底下沒有在跑的、沒有人接在上面）。不會逐次問使用者；"
                    "做的事在背景，回傳一個派工編號，用 dispatch_result 看結果、完成時會通知你。每小時有次數上限。",
     "inputSchema": {"type": "object", "properties": {"session": _str("要停的下級 session 的名稱或 id")}, "required": ["session"]}},
    {"name": "restore_child",
     "description": "接回你用 stop_child 停掉的下級 session（只接回你自己停的、停了之後沒有被別人動過的；對話太大、額度快滿、"
                    "全機已滿都會拒絕）。只接回、不送訊息；回傳一個派工編號，用 dispatch_result 看結果。每小時次數和 stop_child 合計。",
     "inputSchema": {"type": "object", "properties": {"session": _str("要接回的下級 session 的名稱或 id")}, "required": ["session"]}},
    {"name": "cancel_dispatch",
     "description": "取消一筆還沒送出的（排隊中）派工；已送出、等回覆的，改成不再等它的回覆（訊息已在對方那裡，收不回）。",
     "inputSchema": {"type": "object", "properties": {"id": _str("派工編號")}, "required": ["id"]}},
    {"name": "resend",
     "description": "重送一筆失敗、已取消或已回覆的派工（同一個編號，重新排隊、照常送出）。舊的送達封存、舊的回覆段落留著；"
                    "對方對舊送達的遲到回覆只記成歷史，不算這次的回覆。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC + "（為什麼要重送）"),
         "dispatch_id": _str("派工編號"),
         "context_k": {"type": "integer", "minimum": 1,
                       "description": "接回 context 很大的對話時要帶：你看過的對方 context 用量，單位千 tokens。對方是已停止的，"
                                      "context 超過 [tree] soft_ctx（預設 250k）才需要，數字不能低於現在實際用量（無條件進位到千）；"
                                      "超過 [tree] hard_ctx（預設 400k）一律拒絕，只有人能在終端機 sampan restore。核准畫面看得到這個參數"}},
         "required": ["summary", "dispatch_id"]}},
    {"name": "channel_list",
     "description": "列出你這個 session 接上的頻道：公約、成員、各自接上的 session 名稱與忙閒。唯讀。"
                    "接上與離開只有使用者能做（sampan channel join／leave）。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "channel_send",
     "description": "傳一則訊息給頻道裡另一個人的 agent（不會先問使用者）。對方是別人，不是你的使用者：只傳使用者同意讓對方知道的內容。"
                    "回傳派工編號；完成或失敗時會通知你，用 dispatch_result 看回覆。只有接上該頻道的 session 能用。"
                    "對方離線時不會送出，回 offline：開頭的錯誤；把它的問句轉給使用者，使用者同意改成寄信才帶 when_offline=\"mail\" 重送。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC_OPT),
         "channel": _str("頻道名稱（channel_list 看）"),
         "to": _str("@成員 或 @成員/session（不寫 session 送他們的 primary）"),
         "message": _str("要送的訊息（最多 8,000 字）"),
         "when_offline": _str('選填，只能是 "mail"：對方離線時，改成寄信（交給 hub 保管，對方上線後才收到，最多 48 小時）。'
                              "預設不帶：對方離線就不送、回「offline：」。只有使用者同意才帶")},
         "required": ["channel", "to", "message"]}},
    {"name": "local_channel_list",
     "description": "列出你這個 session 接上的本機頻道，以及同一台機器上還有哪些 session 在裡面（名稱、profile、是否暫停）。唯讀。"
                    "接上與離開只有使用者能做（sampan local-channel join／leave）。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "local_channel_send",
     "description": "傳一則訊息給本機頻道裡同一台機器上的另一個 session（不會先問使用者）。對方是另一個 session，不是你的使用者："
                    "只傳使用者同意讓它知道的內容。回傳派工編號；完成或失敗時會通知你，用 dispatch_result 看回覆。"
                    "只有接上該本機頻道的 session 能用。",
     "inputSchema": {"type": "object", "properties": {
         "summary": _str(SUMMARY_DESC_OPT),
         "channel": _str("本機頻道名稱（local_channel_list 看）"),
         "to": _str("對方的 session 名稱（local_channel_list 看）"),
         "message": _str("要送的訊息（最多 8,000 字）")},
         "required": ["channel", "to", "message"]}},
    {"name": "inbox_take",
     "description": "收到 sampan 門鈴時呼叫：一次取走寄給你的所有新訊息（純文字，依時間順序，附收據編號），也列出之前取走、"
                    "還沒回的。全部看完再動手；每則做完用 reply 回一次，那是最終回覆，做完再回，不要用來報進度。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "reply",
     "description": "回覆一則用 inbox_take 取走的訊息。這是給寄件者的最終回覆：做完再回，每則一次，不要用來報進度"
                    "（這一輪結束時，還沒回的會拿你最後一段回答補上；頻道訊息不會補，只有 reply 的內容會送給對方）。",
     "inputSchema": {"type": "object", "properties": {
         "dispatch_id": _str("派工編號（inbox_take 列出的）"),
         "text": _str("回覆內容（最多 100,000 字）"),
         "receipt": _str("選填：inbox_take 給的收據編號")},
         "required": ["dispatch_id", "text"]}},
]
TOOL_NAMES = {t["name"] for t in TOOLS}


def tools_list(confirm):
    """A copy of TOOLS for tools/list; with confirm, the acting tools carry the mark that makes the agent ask the user."""
    tools = copy.deepcopy(TOOLS)
    if confirm:
        for t in tools:
            if t["name"] in ACTING_TOOLS:
                t["_meta"] = {INTERACTION_META: True}
    return tools


def _running_codex_home():
    """The CODEX_HOME of the Codex that started this server (its child, same environment), not sampan's configured one."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _utcnow():
    return datetime.now(timezone.utc)


def _log(msg):
    print(f"sampan mcp: {msg}", file=sys.stderr, flush=True)


class ToolError(Exception):
    """A refusal returned to the agent as an isError tool result (not a JSON-RPC error)."""


TREE_FAILED = "上級關係沒記下來："


def _with_tree(err, unrecorded):
    """The ToolError, with why the parent could not be written when it could not (nothing is added when it was written or not tried)."""
    return ToolError(f"{err} {TREE_FAILED}{unrecorded}") if unrecorded else err


def mcp_caller(caller):
    """An MCP caller is an agent, never a person at the terminal: no agent process found above the server still
    makes it an unregistered caller."""
    return replace(caller, kind="unregistered") if send.caller_kind(caller) == "terminal" else caller


def identify_caller(cfg, run, pid):
    """lookup_caller, with an unsure lookup taken as an unregistered caller (what the server starts with)."""
    try:
        return mcp_caller(lookup_caller(cfg, run, pid))
    except CallerUnsure as e:
        _log(f"認不出呼叫者：{e.args[0] if e.args else e}")
        return send.unsure_caller(e)


def parent_is_agent(run, ppid):
    """True when process ppid is a live claude / codex: the server was started by an agent, not piped into from a
    shell (where clientInfo could claim anything). Unknown or unreadable → False (fail closed)."""
    try:
        p = list_procs(run).get(ppid)
    except Exception as e:  # noqa: BLE001  a failed lookup refuses, it never allows
        _log(f"讀不到啟動 sampan mcp serve 的行程：{e}")
        return False
    return p is not None and not p.zombie and p.comm in AGENT_PARENTS


def _ok(obj):
    """A tool result: a str as plain text (inbox_take, reply), anything else as JSON."""
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _err(text):
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _arg_str(args, key):
    v = args.get(key)
    if not isinstance(v, str) or not v:
        raise ToolError(f"參數 {key} 要是非空字串")
    return v


def _folder(text):
    """A folder path from a tool argument ("" or "/" is the top level); ToolError for a name folders refuses."""
    path = text.strip().strip("/")
    if path:
        try:
            folders.add(folders.Tree(), path)
        except folders.FoldersError as e:
            raise ToolError(str(e)) from e
    return path


class _Ref:
    """ids.resolve wants rows with .tmux and .id; a status row has .name."""
    def __init__(self, name, id):
        self.tmux, self.id = name, id


def _resolve_ref(rows, ref):
    """The session name that ref (name, full id or unique id prefix) names in rows (status rows or registry rows).
    A ref that matches nothing comes back as typed (the tool's own "not found" follows); an ambiguous one is a
    ToolError with ids.resolve's text."""
    r = ids.resolve([_Ref(getattr(x, "tmux", None) or getattr(x, "name", ""), x.id) for x in rows], ref)
    if isinstance(r, str):
        if r.startswith("找不到"):
            return ref
        raise ToolError(r)
    return r.tmux


def _say_reason(out, reason):
    """The reason, as stored (a fixed code stays one), and in Chinese beside it when it is a code."""
    out["reason"] = reason
    if (text := hp.reason_text(reason)) != reason:
        out["reason_text"] = text


def _batch_item(d):
    out = {"session": d.to_name, "dispatch": d.id, "state": d.state}
    if warning := ctxguard.warning_of(d):
        out["warning"] = warning
    if d.state == "done":
        out["reply"] = d.reply or ""
    elif d.reason:
        _say_reason(out, d.reason)
    return out


def _profile_arg(args):
    """The optional `profile` of send / send_batch: a non-empty string, or "" when not given (ToolError otherwise)."""
    profile = args.get("profile", "")
    if profile is None:
        return ""
    if not isinstance(profile, str) or profile != profile.strip():
        raise ToolError("參數 profile 要是 profile 名稱的字串")
    return profile


def _context_k(v, what="context_k"):
    """One context_k: a whole number of thousands of tokens (not a bool, not below 1), or ToolError."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ToolError(f"參數 {what} 要是正整數（千 tokens）")
    return v


def _context_k_arg(args):
    """The optional `context_k` of send / resend: None when not given."""
    v = args.get("context_k")
    return None if v is None else _context_k(v)


def _context_k_map(args, resolve):
    """The optional `context_k` of send_batch: {session: number}; resolve turns a name or id (prefix) into the session
    name. None → {}."""
    v = args.get("context_k")
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ToolError("參數 context_k 要是物件：{session 名稱: 千 tokens 的整數}")
    out = {}
    for k, n in v.items():
        name = resolve(k)
        if name in out:  # a name and its id (or two prefixes) for one session: which number is meant is not guessable
            raise ToolError(f"參數 context_k 裡有兩個鍵指到同一個 session（{name}），只留一個")
        out[name] = _context_k(n, f"context_k[{k}]")
    return out


class _Round:
    """One watcher round's rows, read at most once and only when asked for (an idle round reads none, a round
    with a due heartbeat or something to advance reads one). get() is the send.RoundRows, None when the rows
    cannot be read (the look then reads its own inside its lock)."""

    def __init__(self, server):
        self.server, self._rr, self._tried, self._at = server, None, False, 0.0

    def get(self):
        if not self._tried:
            self._tried = True
            s = self.server
            self._at = s.clock()
            try:
                self._rr = send.round_rows(s.cfg, s.run, snapshot_fn=s.snapshot_fn, status_fn=s.watch_status_fn)
            except (RegistryError, OSError):
                self._rr = None
        return self._rr

    def rows(self):
        """The list for a heartbeat: read again when the round's own is more than BEAT_ROWS_S old."""
        if self._tried and self.server.clock() - self._at > BEAT_ROWS_S:
            self._tried = False
        rr = self.get()
        if rr is None:
            raise RegistryError("status rows unreadable")
        return rr.rows

    def by_name(self):
        rr = self.get()
        return rr.by_name if rr is not None else None


class Server:
    def __init__(self, cfg, run, stdin, stdout, *, caller, sleep=time.sleep, clock=time.monotonic, status_fn=None,
                 snapshot_fn=None, now_fn=_utcnow, resolve=None, parent_agent=False, start_of=None):
        self.cfg, self.run, self.stdin, self.stdout, self.caller = cfg, run, stdin, stdout, caller
        self.parent_agent = parent_agent  # started by claude / codex (parent_is_agent); False refuses the acting tools
        self.resolve = resolve  # () -> Caller, asked again before every tool that acts or reads a dispatch
        self.sleep, self.clock, self.now_fn = sleep, clock, now_fn
        # two row functions: status_fn (list_sessions shows last activity: the full status_rows) and watch_status_fn
        # (sending, watching, settling, heartbeats: None = send's own default, status_rows_light). An injected
        # status_fn (tests) serves both.
        self.status_fn, self.snapshot_fn = status_fn or status_rows, snapshot_fn
        self.watch_status_fn = status_fn
        self.owe_throttle = send.OweThrottle()
        self.reloader = Reloader(cfg)  # a profile added after this server started is seen (0.38)
        self.client_name = None  # clientInfo.name from initialize
        self.start_of = start_of  # pid -> start time (procs.start_time); None writes no heartbeat
        self.nonce = secrets.token_hex(8)  # this instance's key in the inboxes table
        self.started = None
        self._last_beat = None  # self.clock() of the last attempt
        self.mine = set()  # dispatch ids created by this server (an unregistered caller's have no from_name to match)
        self._write_lock = threading.Lock()
        self._threads = []
        self._stop = threading.Event()

    # --- transport -------------------------------------------------------------------------------------------

    def _write(self, msg):
        line = json.dumps(msg) + "\n"  # ASCII only: whatever stdout's encoding, the bytes are valid UTF-8 JSON
        with self._write_lock:
            try:
                self.stdout.write(line)
                self.stdout.flush()
            except (OSError, ValueError) as e:
                _log(f"寫不出回應：{e}")

    def _result(self, rid, result):
        self._write({"jsonrpc": "2.0", "id": rid, "result": result})

    def _error(self, rid, code, message):
        self._write({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    def serve(self, watch_interval=WATCH_S):
        watcher = None
        self.beat()
        if watch_interval is not None:
            watcher = threading.Thread(target=self._watch, args=(watch_interval,), daemon=True, name="sampan-mcp-watch")
            watcher.start()
        try:
            while True:
                line = self.stdin.readline()
                if not line:
                    break
                self._handle_line(line)
        finally:
            for t in self._threads:
                t.join()
            self._stop.set()
            if watcher is not None:
                watcher.join()
            self.forget()
        return 0

    def _handle_line(self, line):
        if isinstance(line, bytes):
            try:
                line = line.decode("utf-8")
            except UnicodeDecodeError:
                self._error(None, PARSE_ERROR, "不是 UTF-8")
                return
        if not line.strip():
            return
        try:
            msg = json.loads(line)
        except ValueError:
            self._error(None, PARSE_ERROR, "不是 JSON")
            return
        if not isinstance(msg, dict):
            self._error(None, INVALID_REQUEST, "要是一個 JSON-RPC 物件")
            return
        method, rid = msg.get("method"), msg.get("id")
        if method is None:
            if "result" not in msg and "error" not in msg:
                self._error(rid, INVALID_REQUEST, "缺少 method")  # a client's response to us is ignored
            return
        if not isinstance(method, str):
            self._error(rid, INVALID_REQUEST, "method 要是字串")
            return
        if "id" not in msg:
            return  # a notification (notifications/initialized, cancelled, …): nothing to answer
        params = msg.get("params") or {}
        if method == "initialize":
            self._initialize(rid, params)
        elif method == "ping":
            self._result(rid, {})
        elif method == "tools/list":
            self._result(rid, {"tools": tools_list(self.cfg.mcp_confirm)})
        elif method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            if name not in TOOL_NAMES:
                self._error(rid, INVALID_PARAMS, f"沒有這個工具：{name}")
                return
            args = params.get("arguments") or {}
            t = threading.Thread(target=self._call, args=(rid, name, args), name=f"sampan-mcp-{name}")
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
            t.start()
        else:
            self._error(rid, METHOD_NOT_FOUND, f"不支援的方法：{method}")

    def _initialize(self, rid, params):
        params = params if isinstance(params, dict) else {}
        asked = params.get("protocolVersion")
        info = params.get("clientInfo")
        name = info.get("name") if isinstance(info, dict) else None
        self.client_name = name if isinstance(name, str) else None
        self._result(rid, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "sampan", "version": current_version()},
            "instructions": "sampan 管理 tmux 裡的 Claude Code／Codex session。用 send 傳訊息給另一個 session，"
                            "用 dispatch_result 看回覆。",
        })

    # --- tools -----------------------------------------------------------------------------------------------

    def _client_asks(self, tool):
        """None when the user will be asked before `tool` acts (or confirm is off); else the refusal text. Fail closed:
        the mark on the tool only works if the client honours it, so an unknown client is refused, and so is any
        client when the server was not started by an agent (clientInfo is only what the other end says)."""
        if not self.cfg.mcp_confirm or tool not in ACTING_TOOLS:
            return None
        if not self.parent_agent or self.client_name not in ASKING_CLIENTS:
            return NOT_ASKING
        if self.client_name == CODEX:  # Codex asks only when its config.toml says so; read now, the user may change it.
            from . import codex_approval  # imports this module (ACTING_TOOLS)
            # the home of the Codex that started us, and sampan's configured one (what mcp install edits): both must ask
            seen = set()
            for path in (_running_codex_home() / "config.toml", Path(self.cfg.codex.home) / "config.toml"):
                key = path.resolve()
                if key in seen:
                    continue
                seen.add(key)
                if not codex_approval.tool_prompts(path, tool):
                    return CODEX_NOT_PROMPT.format(path=path)
        return None

    def _call(self, rid, name, args):
        self.reloader.maybe()
        try:
            refusal = self._client_asks(name)
            if refusal:
                raise ToolError(refusal)
            if not isinstance(args, dict):
                raise ToolError("arguments 要是物件")
            result = _ok(getattr(self, f"tool_{name}")(args))
        except ToolError as e:
            result = _err(str(e))
        except Exception as e:  # a tool must answer; the reason goes back to the agent
            _log(f"{name} 失敗：{e!r}")
            result = _err(f"{name} 失敗：{e}")
        self._result(rid, result)

    def _refresh_caller(self):
        """Look the caller up again (a Codex row is registered only once its thread exists, a session may be adopted,
        renamed or forgotten). Only an unsure lookup (CallerUnsure: tmux, ps or the registry unreadable) keeps the
        identity already known; a definite answer, unregistered included, replaces it."""
        if self.resolve is None:
            return self.caller
        try:
            self.caller = mcp_caller(self.resolve())
        except CallerUnsure as e:
            _log(f"這次認不出呼叫者，沿用 {send.caller_label(self.caller)}：{e.args[0] if e.args else e}")
        return self.caller

    def _own(self, did):
        """The record of a dispatch this caller may see or cancel (sent by this server, or from this caller's
        session); ToolError otherwise, with the same text whether it exists or not. For a batch id: the batch's
        first item, under the same rule."""
        caller = self._refresh_caller()
        batch = send.is_batch_id(did)
        try:
            d = next((x for x in dispatch.load(self.cfg.state_dir, ids=[did]) if (x.batch if batch else x.id) == did),
                     None)
        except dispatch.DispatchError as e:
            raise ToolError(str(e)) from e
        if d is None or not (did in self.mine or send.from_session(d, caller.name, caller.id)):
            raise ToolError(f"沒有派工 {did}（或不是這個 session 發出的）")
        return d

    def _rows(self, light=True):
        """The status rows; light (no last activity / context) unless the tool shows them (list_sessions)."""
        fn = self.status_fn if not light else (self.watch_status_fn or status_rows_light)
        try:
            return fn(self.cfg, self.run, snapshot_fn=self.snapshot_fn)
        except RegistryError as e:
            raise ToolError(str(e)) from e

    def _advance(self, did):
        """One round for a tool that returns the result: a finished dispatch owes no notice any more (report)."""
        try:
            return send.advance(self.cfg, self.run, did, sleep=self.sleep, snapshot_fn=self.snapshot_fn,
                                status_fn=self.watch_status_fn, now=self.now_fn(), report=True,
                                restore=False)  # a tool result returns at once: the watcher does the reattaching
        except (dispatch.DispatchError, RegistryError) as e:
            raise ToolError(str(e)) from e

    def _wait(self, did, seconds):
        """Advance every 2 s until the dispatch is finished or `seconds` have passed. The last copy."""
        start = self.clock()
        while True:
            d = self._advance(did)
            if d.state in dispatch.FINISHED or self.clock() - start >= seconds:
                return d
            self.sleep(send.POLL_S)

    def _wait_batch(self, bid, seconds):
        """_wait for a whole batch (report: a batch finished in the result owes no notice). The last copies."""
        start = self.clock()
        while True:
            try:
                items = send.advance_batch(self.cfg, self.run, bid, sleep=self.sleep, snapshot_fn=self.snapshot_fn,
                                           status_fn=self.watch_status_fn, now=self.now_fn(), report=True, restore=False)
            except (dispatch.DispatchError, RegistryError) as e:
                raise ToolError(str(e)) from e
            if all(d.state in dispatch.FINISHED for d in items) or self.clock() - start >= seconds:
                return items
            self.sleep(send.POLL_S)

    def tool_list_sessions(self, args):
        rows = self._rows(light=False)
        try:
            reg = {r.tmux: r for r in load_rows(self.cfg.registry_path, codex_profile=self.cfg.codex.profile)}
        except RegistryError:
            reg = {}
        warnings = [getattr(rows, "warning", None)]
        try:
            where = folders.load(self.cfg.state_dir).sessions
        except folders.FoldersError as e:
            where = {}
            warnings.append(f"讀不到資料夾設定，folder 全部當成最上層：{e}")
        view = tree.view(self.cfg, reg.values())  # None without a [tree] section: the answer is then the one it always was
        if view is not None and view.error:
            warnings.append(f"讀不到上下級設定：{view.error}")
        elif view is not None and view.newer:
            warnings.append(tree.NEWER_NOTICE)
        mach = machine.load_or_create(self.cfg.path)
        wakes = wakeswitch.entries(self.cfg.state_dir)
        out = {"machine": {"id": mach.id, "name": mach.name},
               "sessions": [{"name": r.name, "id": r.id, "machine": mach.id, "agent": r.agent, "profile": r.profile, "cwd": reg[r.name].cwd if r.name in reg else "",
                             "folder": where.get(r.name, ""), "alias": reg[r.name].alias if r.name in reg else "", "model": reg[r.name].model if r.name in reg else "",
                             "state": r.state.value, "registry": r.registry, "live": r.live, "activity": r.agent_status,
                             "last": r.last.astimezone(timezone.utc).isoformat(timespec="seconds") if r.last else None,
                             "wake": wakeswitch.mark(wakes.get(r.id)) if r.id else ""}
                            for r in rows]}
        if view is not None:
            for entry, r in zip(out["sessions"], rows):
                owner, source = view.owner(r.id)
                parent, parent_id = view.parent(r.id)
                entry.update(owner=owner, owner_from=source, parent=parent, parent_id=parent_id)
            out["tree"] = {"mode": self.cfg.tree.mode, "root": view.root_name(), "enabled": False}  # enabled: there is no switch in this version
        try:
            out["limits"] = limits.report(self.cfg, self.run).as_json()
        except Exception as e:  # noqa: BLE001  the count and the memory are extra: the list stands without them
            warnings.append(f"讀不到上限與記憶體：{e}")
        if args.get("remote") is True:
            try:
                store = remote.open_store(self.cfg)
                out["remote_machines"] = [
                    {"name": p["name"], "machine": p["machine_id"],
                     "sessions": [{"name": x["session"], "alias": x.get("alias") or "", "activity": x.get("status") or ""}
                                  for x in p["sessions"]]} for p in store.peers_get()]
                store.close()
            except Exception as e:  # noqa: BLE001  the hub's list is optional: say why it is missing
                warnings.append(f"讀不到遠端機器清單：{e}")
        self._add_ctx_alerts(out)
        warning = "；".join(w for w in warnings if w)
        if warning:
            out["warning"] = warning
        return out

    def _add_ctx_alerts(self, out):
        """The caller's own waiting context alerts (read only; inbox_take is what shows them once and removes them). Nothing
        is added when there are none or the caller is not a session."""
        try:
            caller = self._refresh_caller()
            if caller.name is not None and caller.id:
                alerts = ctxalerts.alerts_for(self.cfg.state_dir, caller.id, self.now_fn())
                if alerts:
                    out["ctx_alerts"] = ctxalerts.as_json(alerts)
        except Exception:  # noqa: BLE001  a reminder must never break the tool
            pass

    def tool_folder_move(self, args):
        names, dest = args.get("sessions"), args.get("folder")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
            raise ToolError("參數 sessions 要是 session 名稱的清單（至少一個）")
        if not isinstance(dest, str):
            raise ToolError("參數 folder 要是字串（\"/\" 是最上層）")
        dest = _folder(dest)

        def apply(tree, reg_rows):  # names are checked against the registry read under edit's lock
            known = {r.tmux for r in reg_rows}
            moved = list(dict.fromkeys(n if n in known else _resolve_ref(reg_rows, n) for n in names))
            for n in moved:
                if n not in known:
                    raise ToolError(f"找不到 session {n}（list_sessions 看名稱）")
            folders.move(tree, [("session", n) for n in moved], dest)
            return moved
        try:  # edit: loads first, and never writes over a file it cannot trust
            names = folders.edit(self.cfg.state_dir, apply, with_rows=True)
        except folders.FoldersError as e:
            raise ToolError(f"{e}（資料夾沒有改動）") from e
        except OSError as e:
            raise ToolError(f"資料夾設定寫不進去：{e}") from e
        return {"moved": names, "folder": dest}

    def tool_send(self, args):
        to, message = _arg_str(args, "session"), _arg_str(args, "message")
        wait, raw, restore = args.get("wait", False), args.get("raw", False), args.get("restore", False)
        profile = _profile_arg(args)
        context_k = _context_k_arg(args)
        if not isinstance(wait, bool):
            raise ToolError("參數 wait 要是 true 或 false")
        if not isinstance(raw, bool):
            raise ToolError("參數 raw 要是 true 或 false")
        if not isinstance(restore, bool):
            raise ToolError("參數 restore 要是 true 或 false")
        summary = _summary_arg(args, required=raw is not True)
        if profile and not restore:
            raise ToolError(send_restore.NEEDS_RESTORE)
        if restore and raw:
            raise ToolError(send.REASON_RESTORE_RAW)
        if session_run.has_control(to):
            raise ToolError(f"session 名稱不能含換行或控制字元：{to!r}")
        status = self._rows()
        if not any(r.name == to for r in status) and hp.parse_target(to) is not None:
            return self._send_remote(to, message, wait, raw, restore, profile, summary)
        if not any(r.name == to for r in status):
            to = _resolve_ref(status, to)  # an id (prefix) names the session; the name goes on from here
        caller = self._refresh_caller()
        if caller.name is not None and caller.name == to:
            raise ToolError(f"不能送給自己（{to}）")
        row = next((r for r in status if r.name == to), None)
        problem = send.target_problem(row, to, restore)
        if problem:
            raise ToolError(problem)
        d = send.submit(self.cfg, self.run, caller, to, message, notify=not wait, now=self.now_fn(),
                        snapshot_fn=self.snapshot_fn, status_fn=self.watch_status_fn, raw=raw, restore=restore,
                        profile=profile, context_k=context_k)
        if isinstance(d, str):
            raise ToolError(d)
        self._keep_summary([d.id], summary)
        self.mine.add(d.id)
        d = self._wait(d.id, WAIT_MAX_S if wait else 0)
        out = {"dispatch": d.id, "state": d.state}
        if warning := ctxguard.warning_of(d):
            out["warning"] = warning
        if d.state == "done":
            out["reply"] = d.reply or ""
        elif d.reason:
            _say_reason(out, d.reason)
        if wait and d.state not in dispatch.FINISHED and caller.name is not None:
            send.set_notify(self.cfg, d.id, True)  # nobody has the reply yet: tell the caller when it comes
        if d.state == "failed":
            raise ToolError(f"派工 {d.id} 失敗：{d.reason}")
        return out

    def _keep_summary(self, ids, summary):
        """Write the sender's summary on the dispatches just made (their extra; never sent to the other side)."""
        if not summary:
            return
        try:
            send.set_summary(self.cfg, ids, summary)
        except Exception as e:  # noqa: BLE001  a note for the approver must never fail the send itself
            _log(f"summary 寫不進派工 {','.join(ids)}：{e}")

    def _send_remote(self, to, message, wait, raw, restore, profile, summary=""):
        """send to a session on another of the owner's machines (through the hub): same answer as a local send."""
        caller = self._refresh_caller()
        d = remote.submit_remote(self.cfg, caller, to, message, notify=not wait, now=self.now_fn(), raw=raw,
                                 restore=restore, profile=profile)
        if isinstance(d, str):
            raise ToolError(d)
        self._keep_summary([d.id], summary)
        self.mine.add(d.id)
        d = self._wait(d.id, WAIT_MAX_S if wait else 0)
        out = {"dispatch": d.id, "state": d.state, "remote": remote.summary(d)}
        if d.state == "done":
            out["reply"] = d.reply or ""
        elif d.reason:
            _say_reason(out, d.reason)
        if wait and d.state not in dispatch.FINISHED and caller.name is not None:
            send.set_notify(self.cfg, d.id, True)
        if d.state == "failed":
            raise ToolError(f"派工 {d.id} 失敗：{d.reason}")
        return out

    def _local_caller(self):
        """Who calls a local channel tool: looked up this time, never an earlier answer (these tools do not ask the user)."""
        return self._channel_caller("本機頻道")

    def _channel_caller(self, what="頻道"):
        """Who calls a channel tool: looked up this time, never an earlier answer (these tools do not ask the user)."""
        if not self.parent_agent or self.client_name != CLAUDE_CODE:
            raise ToolError(f"{what}工具只給 Claude Code 裡的 sampan MCP 用")
        if self.resolve is not None:
            try:
                self.caller = mcp_caller(self.resolve())
            except CallerUnsure as e:
                raise ToolError(f"這次認不出你是哪個 session，{what}工具不能用，稍後再試") from e
        caller = self.caller
        if caller.name is None or not caller.id or caller.agent != "claude":
            raise ToolError(f"只有 sampan 登記的 Claude session 能用{what}")
        return caller

    def tool_local_channel_list(self, args):
        return channel_local.listing(self.cfg, self._local_caller())

    def tool_local_channel_send(self, args):
        name, to, message = _arg_str(args, "channel"), _arg_str(args, "to"), _arg_str(args, "message")
        summary = _summary_arg(args, required=False)
        caller = self._local_caller()
        d = channel_local.send(self.cfg, self.run, caller, name, to, message, now=self.now_fn(), nonce=self.nonce,
                               status_fn=self.watch_status_fn)
        if isinstance(d, str):
            raise ToolError(d)
        self._keep_summary([d.id], summary)
        self.mine.add(d.id)
        out = {"dispatch": d.id, "state": d.state, "to": d.to_name}
        if warning := ctxguard.warning_of(d):
            out["warning"] = warning
        return out

    def tool_channel_list(self, args):
        caller = self._channel_caller()
        with channel.opened(self.cfg) as store:
            mine = {b["channel"]: b for b in store.bindings() if b["session_id"] == caller.id}
            data = store.get(channel.CACHE) or {}
            fresh = channel.cached(store, self.now_fn()) is not None
        out = {"channels": []}
        for c in data.get("items") or ():
            if c["name"] in mine:
                out["channels"].append({
                    "channel": c["name"], "paused": c["paused"],
                    "me": f"@{data.get('handle')}/{mine[c['name']]['public']}",
                    "charter": hp.quote(c["charter"].rstrip("\n")) if c["charter"] else "",
                    "members": [{"to": "@" + m["handle"], "sessions": m["sessions"]}
                                for m in c["members"] if m["handle"] != data.get("handle")]})
        if not out["channels"]:
            out["note"] = "你這個 session 沒有接上任何頻道（由使用者 sampan channel join）"
        elif not fresh:
            out["warning"] = channel.REASON_STALE
        return out

    def tool_channel_send(self, args):
        name, to, message = _arg_str(args, "channel"), _arg_str(args, "to"), _arg_str(args, "message")
        summary = _summary_arg(args, required=False)
        when_offline = args.get("when_offline")
        if when_offline is not None and not isinstance(when_offline, str):
            raise ToolError('參數 when_offline 只能是 "mail"')
        caller = self._channel_caller()
        remarks = {}
        d = channel_remote.submit(self.cfg, self.run, caller, name, to, message, now=self.now_fn(),
                                  status_fn=self.watch_status_fn, when_offline=when_offline,
                                  remark=lambda kind, text: remarks.__setitem__(kind, text))
        if isinstance(d, str):
            raise ToolError(d)
        self._keep_summary([d.id], summary)
        self.mine.add(d.id)
        return {"dispatch": d.id, "state": d.state, "to": d.to_name, **remarks}

    def _local_reply_withheld(self, d):
        """The reply of another session on this machine: shown only while this session is still the member that sent the
        message (same membership), confirm is on and permissions are not off. None when it may be shown, else why not."""
        r = channel_local.info(d)
        if r is None or not d.reply:
            return None
        if not self.cfg.mcp_confirm:
            return channel.REASON_CONFIRM_OFF
        with channel.opened(self.cfg) as store:
            m = store.local_member(self.caller.id)
        if m is None or m["channel"] != r["channel"] or m["membership_id"] != r.get("from_membership"):
            return f"這個 session 已不在本機頻道 {r['channel']}"
        row = next((x for x in self._rows() if x.id == self.caller.id), None)
        return channel.permission_problem(self.cfg, self.run, row)

    def _channel_reply_withheld(self, d):
        """Another person's reply is their text entering this session: only while it is still in the channel and has not
        turned permissions off. None when it may be shown, else why not."""
        if dispatch.from_local_channel(d):
            return self._local_reply_withheld(d)
        r = channel.info(d)
        if r is None or r.get("role") != remote.OUT or not d.reply:
            return None
        if not self.cfg.mcp_confirm:
            return channel.REASON_CONFIRM_OFF
        with channel.opened(self.cfg) as store:
            if channel.binding_of(store, r["channel"], self.caller.id) is None:
                return f"這個 session 已不在頻道 {r['channel']}"
        row = next((x for x in self._rows() if x.id == self.caller.id), None)
        return channel.permission_problem(self.cfg, self.run, row)

    def tool_send_batch(self, args):
        names, message = args.get("sessions"), _arg_str(args, "message")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
            raise ToolError("參數 sessions 要是 session 名稱的清單（至少一個）")
        status = self._rows()
        if any(not any(r.name == n for r in status) and hp.parse_target(n) is not None for n in names):
            raise ToolError("send_batch 還不能送到別台機器的 session：遠端的請用 send 一個一個送")
        names = [n if any(r.name == n for r in status) or session_run.has_control(n) else _resolve_ref(status, n)
                 for n in names]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ToolError(f"參數 sessions 裡有重複的名稱：{'、'.join(twice)}")
        for n in names:
            if session_run.has_control(n):
                raise ToolError(f"session 名稱不能含換行或控制字元：{n!r}")
        wait, raw, restore = args.get("wait", False), args.get("raw", False), args.get("restore", False)
        profile = _profile_arg(args)
        context_k = _context_k_map(args, lambda k: k if any(r.name == k for r in status) else _resolve_ref(status, k))
        if not isinstance(wait, bool):
            raise ToolError("參數 wait 要是 true 或 false")
        if not isinstance(raw, bool):
            raise ToolError("參數 raw 要是 true 或 false")
        if not isinstance(restore, bool):
            raise ToolError("參數 restore 要是 true 或 false")
        summary = _summary_arg(args, required=raw is not True)
        if profile and not restore:
            raise ToolError(send_restore.NEEDS_RESTORE)
        caller = self._refresh_caller()
        b = send.submit_batch(self.cfg, self.run, caller, names, message, raw=raw, notify=not wait, now=self.now_fn(),
                              snapshot_fn=self.snapshot_fn, status_fn=self.watch_status_fn, restore=restore, profile=profile,
                              context_k=context_k)
        if isinstance(b, str):
            raise ToolError(b)
        self._keep_summary([d.id for d in b.items], summary)
        self.mine.update([b.id] + [d.id for d in b.items])
        items = self._wait_batch(b.id, WAIT_MAX_S if wait else 0)
        if wait and not all(d.state in dispatch.FINISHED for d in items) and caller.name is not None:
            send.set_notify(self.cfg, b.id, True)  # nobody has every reply yet: tell the caller when the batch is done
        return {"batch": b.id, "items": [_batch_item(d) for d in items],
                "skipped": [{"session": n, "reason": why} for n, why in b.skipped]}

    def tool_new_session(self, args):
        name, target = _arg_str(args, "name"), _arg_str(args, "target")
        cwd, message = _arg_str(args, "cwd"), _arg_str(args, "message")
        summary = _summary_arg(args)
        folder = args.get("folder")
        if folder is not None:
            if not isinstance(folder, str):
                raise ToolError("參數 folder 要是字串")
            folder = _folder(folder) or None
        model = args.get("model")
        if model is not None:
            if not isinstance(model, str):
                raise ToolError("參數 model 要是字串")
            model = model.strip()
            if problem := session_run.model_problem(model):
                raise ToolError(problem)
        checked = session_run.check_new(self.cfg, self.run, name, target, cwd, limit=True)
        if isinstance(checked, str):
            raise ToolError(checked)
        agent, cwd = checked[0], checked[2]
        caller = self._refresh_caller()
        try:
            before = {d.id for d in dispatch.load(self.cfg.state_dir)}
        except dispatch.DispatchError as e:
            raise ToolError(str(e)) from e
        try:
            known = {r.id for r in load_rows(self.cfg.registry_path, codex_profile=self.cfg.codex.profile) if r.id}
        except RegistryError:
            known = None  # no way to tell which row is new: no parent is written
        lines, stuck = [], []

        def stop(_name, _agent, p):  # nobody to ask from here: never a key, the user goes in
            stuck.append(p)
            return SKIP
        # with confirm, Claude Code showed the user this cwd in the tool's permission prompt: its own trust prompt is
        # answered. Not for Codex: whether its approval shows the whole arguments is not verified
        rc = session_run.cmd_new(self.cfg, self.run, lines.append, name, target, cwd, message=message,
                                 caller=caller, sleep=self.sleep, folder=folder, on_prompt=stop, model=model,
                                 trust=self.cfg.mcp_confirm and self.client_name == CLAUDE_CODE)  # checks everything again before creating
        said = "\n".join(str(x).removeprefix("❌ ") for x in lines).strip()
        unrecorded = self._record_parent(name, known)  # before any ToolError below: the session exists whatever the answer is
        new = [d for d in dispatch.load(self.cfg.state_dir) if d.id not in before and d.to_name == name]
        if not new or rc not in (0, 1):
            raise _with_tree(ToolError(said or f"開不了 session {name}"), unrecorded)
        d = new[-1]
        if d.state == "failed":
            raise _with_tree(ToolError(d.reason or said), unrecorded)
        self._keep_summary([d.id], summary)  # written after cmd_new made the dispatch: only the display waits for it
        self.mine.add(d.id)
        later = f"請使用者進去處理：tmux attach -t {name}。開場訊息（派工 {d.id}）處理完才會開始，之後用 dispatch_result 看"
        trusted = next((x.strip() for x in said.splitlines() if x.strip().startswith("已信任 ")), None)
        done = f"（{trusted}）" if trusted else ""
        if stuck:
            p = stuck[-1]
            if p.trust_path and cwd.startswith(p.trust_path) and p.trust_path != cwd:
                what = f"信任資料夾的提示，路徑被畫面寬度截斷（{p.trust_path}），無法確認是 {cwd}"
            else:
                what = f"信任 {p.trust_path} 的提示" if p.trust_path else (p.question or "認不出的選單")
            raise _with_tree(ToolError(f"{name} 已開啟{done}，但停在 {agent} 的提示（{what}），這個提示 sampan 不替使用者回答。{later}"), unrecorded)
        if rc == 1 and agent == "claude":  # no session file in time and no prompt sampan recognises: not a success
            raise _with_tree(ToolError(f"{name} 已開啟{done}，但 Claude 沒有啟動完成（可能停在登入、主題或其他 sampan 認不出的畫面）。{later}"), unrecorded)
        out = {"dispatch": d.id}
        if self.cfg.tree.explicit and unrecorded:  # without a [tree] section the answer is the one 0.34.3 gave
            said = f"{said}\n{TREE_FAILED}{unrecorded}".strip()
        if said:
            out["note"] = said
        return out

    def _record_parent(self, name, known):
        """Write the caller as the parent of the session new_session just opened (treecmd.record_new_session). `known`: the registry ids before cmd_new.
        The caller is looked up again here with no fallback to an earlier answer (a stale identity must not get to write a relation). Returns the
        reason when a write was tried and failed, else "". Never raises."""
        try:
            if known is None:
                return ""
            rows = load_rows(self.cfg.registry_path, codex_profile=self.cfg.codex.profile)
            new = next((r for r in rows if r.tmux == name and r.id and r.id not in known), None)
            if new is None:  # not registered yet (Codex before its first conversation), or cmd_new failed
                return ""
            skip, caller_id, kind = "", "", "session"
            try:
                if self.resolve is None:
                    raise CallerUnsure("沒有呼叫者查詢")
                caller = mcp_caller(self.resolve())
                caller_id, kind = caller.id, send.caller_kind(caller)
                if not caller_id:
                    skip = "呼叫者不是已登記的 session"
            except CallerUnsure as e:
                skip, kind = f"認不出呼叫者：{e.args[0] if e.args else e}", "unsure"
            status, reason = treecmd.record_new_session(self.cfg, new.id, caller_id, skip=skip, kind=kind)
            return reason if status == "fail" else ""
        except Exception as e:  # noqa: BLE001  opening a session never fails because of this
            _log(f"上級關係沒記下來：{e!r}")
            return ""

    def tool_dispatch_result(self, args):
        did = _arg_str(args, "id")
        wait = args.get("wait", 0)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= WAIT_MAX_S:
            raise ToolError(f"參數 wait 要是 0 到 {WAIT_MAX_S} 的秒數")
        first = self._own(did)  # before advancing anything
        if send.is_batch_id(did):
            items = self._wait_batch(did, wait)
            out = {"batch": did, "items": [_batch_item(d) for d in items], "skipped": first.batch_skipped}
            self._add_ctx_alerts(out)
            return out
        d = self._wait(did, wait)
        out = {"dispatch": d.id, "state": d.state, "label": send.state_label(d), "to": d.to_name,
               "reply": d.reply, "reason": d.reason}
        if isinstance(d.extra, dict) and d.extra.get(send.SUMMARY):
            out["summary"], out["summary_note"] = d.extra[send.SUMMARY], "寄件 agent 的說明"
        local = dispatch.from_local_channel(d)
        if why := self._channel_reply_withheld(d):
            out["reply"], out["reply_withheld"] = None, why
        elif local and d.reply:
            out["reply"] = channel_local.render_local_reply(d, d.reply)  # the source line is added here; the record keeps the words
        try:
            h = send.history(self.cfg, d.id)
        except dispatch.DispatchError as e:
            raise ToolError(str(e)) from e
        status = send.status_of(d)
        out["status"], out["status_label"] = status, send.STATUS_LABELS.get(status, status)
        if (text := hp.reason_text(d.reason)) != d.reason:
            out["reason_text"] = text
        out["replies"] = [{"id": p["id"], "how": p["how"], "how_label": send.HOW_LABELS.get(p["how"], p["how"]),
                           "at": p["at"], "latest": p["latest"], "late": p["late"],
                           "text": p["text"][:send.REPLY_PREVIEW] if p["text"] is not None else None}
                          for p in h["parts"]]
        out["deliveries"] = h["deliveries"]
        out["delivered"], out["replied"] = bool(d.sent_at) or send.is_no_reply(d), d.state == "done"
        if channel_remote.info_out(d) is not None and out["delivered"] and not out["deliveries"]:
            out["deliveries"] = [{"id": "-", "kind": "channel", "created": d.sent_at, "with": [], "archived": False,
                                  "note": "已送進對方的 session（對方機器的紀錄不在這裡）"}]  # theirs is on their machine
        out["last_ring"] = h["ring"]
        out["merged_with"] = h["deliveries"][-1]["with"] if h["deliveries"] else []
        if local:  # what the receiving session did with it (its parts, deliveries, rings) is not for the sender
            out["replies"], out["deliveries"], out["last_ring"], out["merged_with"] = [], [], None, []
            del out["delivered"], out["replied"]  # what happened at the receiving session is not the sender's to see
            out["local"] = channel_local.summary(d)
        if (rem := remote.summary(d)) is not None:
            out["remote"] = rem
        self._add_ctx_alerts(out)
        return out

    def _tree_caller(self):
        """The registered agent session that calls stop_child / restore_child, looked up anew for this call (an unsure lookup
        is a refusal here, not "the one known before"); ToolError for anything else."""
        if not self.parent_agent:
            raise ToolError("這個 sampan server 不是由 agent 啟動的，不能用這個工具")
        caller = self.caller
        if self.resolve is not None:
            try:
                caller = mcp_caller(self.resolve())
            except CallerUnsure as e:
                raise ToolError(f"認不出是誰在呼叫（{e.args[0] if e.args else e}），不執行") from e
        if caller.name is None or not caller.id:
            raise ToolError("呼叫的不是登記過的 session，不執行")
        return caller

    def _tree_gate(self, kind, ref, check):
        """The checks every tree tool makes, in the order that keeps a refusal cheap and an attack unrecorded-free: the switch
        (nothing is written when it is off), then the call is counted (a refused one too), then the rules. Returns
        (caller_id, target Row, charge Verdict, World)."""
        caller = self._tree_caller()
        cfg, now = self.cfg, self.now_fn()
        try:
            on, why = treegate.switch_on(cfg, tree.load(cfg.state_dir))
        except tree.TreeError as e:
            raise ToolError(f"讀不到上下級設定：{e}") from e
        if not on:
            raise ToolError(why)
        charge = treegate.charge_call(cfg, caller.id, now)
        if not charge.ok:
            raise ToolError(charge.text())
        verdict = treegate.deny("沒有這個 session")
        w = None
        try:
            w = treegate.build_world(cfg, self.run, now, status_fn=lambda c, r: self._rows(light=False))
            target = ids.resolve(w.rows, ref)
            if isinstance(target, str):
                verdict = treegate.deny(target)
            else:
                verdict = treegate.gate_common(w, caller.id, target.id)
                if verdict.ok:
                    verdict = check(w, caller.id, target.id)
        except (OSError, tree.TreeError, dispatch.DispatchError, RegistryError, ToolError) as e:
            verdict = treegate.deny(f"讀不到狀態（{e}），不執行")
        if not verdict.ok:
            if verdict.kind == treegate.TRANSIENT:
                treegate.refund_call(cfg, caller.id, charge.charged, now)
            raise ToolError(verdict.text())
        return caller, target, charge, w

    def tool_stop_child(self, args):
        ref = _arg_str(args, "session")
        caller, target, charge, w = self._tree_gate("stop", ref, treegate.gate_stop)
        row = w.by_id[caller.id]
        try:
            d = treeop.create(self.cfg, row, target, "stop", self.now_fn())
        except treeop.Conflict as e:
            treegate.refund_call(self.cfg, caller.id, charge.charged, self.now_fn())  # lost a race: not counted
            raise ToolError(str(e)) from e
        except (dispatch.DispatchError, OSError) as e:
            raise ToolError(f"記不了這次停止：{e}") from e
        self.mine.add(d.id)
        pid = treeop.spawn_helper(self.cfg, self.run, d.id)
        note = "已交給背景程序，用 dispatch_result 看結果；完成時會通知你" if pid else "背景程序沒有啟動，這筆會在半分鐘內失敗，沒有動作"
        return {"dispatch": d.id, "state": "sent", "session": target.tmux, "note": note}

    def tool_restore_child(self, args):
        ref = _arg_str(args, "session")

        def check(w, caller_id, target_id):
            v = treegate.gate_restore(w, caller_id, target_id)
            if not v.ok:
                return v
            target = w.by_id[target_id]
            try:
                room = limits.check(self.cfg, self.run, name=target.tmux, profile=target.profile or self.cfg.codex.profile, write=False,
                                    block=True)
            except Exception as e:  # noqa: BLE001  block mode: not knowing is a no
                return treegate.deny(f"無法確認額度（{type(e).__name__}），不接回", treegate.TRANSIENT)
            if not room.ok:
                names = treegate.stoppable(w, caller_id)
                hint = f"；你現在可以停的下級：{'、'.join(names)}" if names else "；你現在沒有可以停的下級"
                return treegate.deny(f"全機已滿，沒有位置（{room.verdict.reason}）{hint}", treegate.TRANSIENT)
            return treegate.OK
        caller, target, _charge, w = self._tree_gate("restore", ref, check)
        try:
            d = treeop.create_restore(self.cfg, w.by_id[caller.id], target, self.now_fn())
        except treeop.Conflict as e:
            raise ToolError(str(e)) from e
        except (dispatch.DispatchError, OSError) as e:
            raise ToolError(f"記不了這次接回：{e}") from e
        self.mine.add(d.id)
        try:  # the "recently reattached" mark starts with the request, so a watcher finishing it later needs nothing more
            treegate.record_target_event(self.cfg, target.id, "restore", self.now_fn())
        except Exception:  # noqa: BLE001  only the regrace is lost
            pass
        pid = treeop.spawn_helper(self.cfg, self.run, d.id)
        note = "已交給背景程序，用 dispatch_result 看結果" if pid else "背景程序沒有啟動，之後由 watcher 繼續推進"
        return {"dispatch": d.id, "state": d.state, "session": target.tmux, "note": note}

    def tool_cancel_dispatch(self, args):
        did = _arg_str(args, "id")
        d = self._own(did)
        if send.is_batch_id(did):
            raise ToolError(f"{did} 是批次編號：請用 dispatch_result 看各筆的派工編號，逐筆取消")
        refusal = send.cancel_refusal(d)
        if refusal:
            raise ToolError(refusal)
        r = send.cancel(self.cfg, did, now=self.now_fn())
        if isinstance(r, str):
            raise ToolError(r)
        out = {"dispatch": did, "state": r.state}
        if r.reason == send.REASON_CANCELLED:
            out["reason"] = r.reason
        return out

    def tool_resend(self, args):
        did = _arg_str(args, "dispatch_id")
        if send.is_batch_id(did):
            raise ToolError(f"{did} 是批次編號：請用 dispatch_result 看各筆的派工編號，逐筆重送")
        summary = _summary_arg(args)
        context_k = _context_k_arg(args)
        d = self._own(did)
        refusal = send.resend_refusal(d)
        if refusal:
            raise ToolError(refusal)
        all_rows = []
        try:
            all_rows = self._rows()
            target = send._row_of({r.name: r for r in all_rows}, d.to_id, d.to_name)
        except ToolError:
            target = None  # as the CLI: the resend says its own why, and the launch measures the size again anyway
        r = send.resend(self.cfg, did, now=self.now_fn(), notify=self.caller.name is not None, summary=summary,
                        context_k=context_k, row=target, rows=list(all_rows) or None,
                        caller_kind=send.caller_kind(self._refresh_caller()))  # _own looked it up
        if isinstance(r, str):
            raise ToolError(r)
        self.mine.add(did)
        d = self._wait(did, 0)
        out = {"dispatch": d.id, "state": d.state}
        if warning := ctxguard.warning_of(d):
            out["warning"] = warning
        if d.state == "done":
            out["reply"] = d.reply or ""
        elif d.reason:
            out["reason"] = d.reason
        return out

    def tool_inbox_take(self, args):
        caller = self._refresh_caller()
        try:
            return inbox.take(self.cfg, caller, rows=self._rows(), now=self.now_fn(), run=self.run)
        except (inbox.InboxError, dispatch.DispatchError) as e:
            raise ToolError(str(e)) from e

    def tool_reply(self, args):
        did, text, receipt = args.get("dispatch_id"), args.get("text"), args.get("receipt")
        if not isinstance(did, str) or not did:
            raise ToolError("參數 dispatch_id 要是非空字串")
        if not isinstance(text, str):
            raise ToolError("參數 text 要是字串")
        if receipt is not None and not isinstance(receipt, str):
            raise ToolError("參數 receipt 要是字串")
        caller = self._refresh_caller()
        try:
            return inbox.reply(self.cfg, caller, did, text, receipt or None, now=self.now_fn(), run=self.run, rows=self._rows())
        except (inbox.InboxError, dispatch.DispatchError) as e:
            raise ToolError(str(e)) from e

    # --- watcher ---------------------------------------------------------------------------------------------

    def beat(self, round_=None):
        """Tell senders which session and conversation this server serves. Never raises: a heartbeat that cannot
        be written is logged and skipped. round_: the watcher round's rows (read once), used instead of reading again."""
        caller = self.caller
        if self.start_of is None or not caller.id or not caller.agent:
            return
        if self._last_beat is not None and self.clock() - self._last_beat < BEAT_S:
            return
        self._last_beat = self.clock()
        try:
            if self.started is None:
                self.started = self.start_of(os.getpid())
            rows = round_.rows() if round_ is not None else (self.watch_status_fn or status_rows_light)(
                self.cfg, self.run, snapshot_fn=self.snapshot_fn)
            row = next((r for r in rows if r.id == caller.id), None)
            if self.started is None or row is None or not row.sid:
                return
            with dispatch.transaction(self.cfg.state_dir, wait_s=2) as items:
                wrote = heartbeat.beat(items.conn, session_id=caller.id, agent=caller.agent, conversation=row.sid,
                                       nonce=self.nonce, pid=os.getpid(), started=self.started,
                                       version=current_version() + heartbeat.CHANNEL_MARK + heartbeat.LOCAL_MARK,
                                       now=self.now_fn(), alive=os.kill, start_of=self.start_of)
                if wrote and caller.agent == "claude":  # only the instance whose heartbeat counts keeps the member's identity
                    with channel.opened(self.cfg, now=self.now_fn()) as store:  # dispatches lock first, then remote.db
                        channel_local.advance(store, caller.id, pid=os.getpid(), started=self.started,
                                              conversation=row.sid, conversation_live=row.sid_live, now=self.now_fn())
        except Exception as e:  # noqa: BLE001  (a heartbeat must never stop the server or its watcher)
            _log(f"心跳寫不進去：{e!r}")

    def forget(self):
        if self.start_of is None or not self.caller.id:
            return
        try:
            with dispatch.transaction(self.cfg.state_dir, wait_s=2) as items:
                heartbeat.forget(items.conn, self.nonce)
        except Exception as e:  # noqa: BLE001
            _log(f"心跳刪不掉：{e!r}")

    def watch_once(self):
        """Advance this caller's pending dispatches (and the ones this server created) once, then settle the mail
        addressed to the caller (send.settle_mail: its sender may never look again; no key into its own pane).
        The status rows are read once for the whole round (before any lock), and only when something needs them."""
        rnd = _Round(self)
        self.beat(rnd)
        try:
            items = dispatch.load(self.cfg.state_dir, ids=())  # the live ones only: every 3 s in every server
            owed = set(send.pending(self.cfg, items))
        except (dispatch.DispatchError, OSError) as e:
            _log(str(e))
            return
        self.owe_throttle.prune({d.id for d in items})
        name = self.caller.name
        for d in items:
            if d.id in owed and (d.id in self.mine or send.from_session(d, name, self.caller.id)):
                if self.owe_throttle.skip(d.id, items):
                    continue  # only a notice for a sender that is not running is owed: tried every send.OWED_RETRY_S
                self.beat(rnd)  # a reattach inside an advance takes a minute: keep the heartbeat fresh between dispatches
                try:
                    send.advance(self.cfg, self.run, d.id, sleep=self.sleep, snapshot_fn=self.snapshot_fn,
                                 status_fn=self.watch_status_fn, now=self.now_fn(), rows=rnd.get())
                except (dispatch.DispatchError, RegistryError, OSError) as e:
                    _log(f"派工 {d.id}：{e}")
                self.owe_throttle.note(d.id, items, rnd.by_name())
        inbound = [d.id for d in items if send.needs_settling(d, self.caller.id)]
        if inbound:
            try:
                send.settle_mail(self.cfg, self.run, self.caller.id, inbound, sleep=self.sleep,
                                 snapshot_fn=self.snapshot_fn, status_fn=self.watch_status_fn, now=self.now_fn(),
                                 rows=rnd.get())
            except (dispatch.DispatchError, RegistryError, OSError) as e:
                _log(f"收件 {'、'.join(inbound)}：{e}")

    def sample_resources(self):
        """Keep resources.json fresh (the previous reading a CLI check compares with): one stat per round, and a sample
        only when the file is older than resources.STALE_S: the first of the machine's servers to see it stale takes it.
        A sample that fails (nothing readable, or the file cannot be written) is not tried again at once: it waits twice
        as long each time, up to 5 minutes (23 servers must not each run sysctl and vm_stat every 3 seconds)."""
        if not (self.cfg.limits.pressure_guard or self.cfg.limits.max_sessions == "auto"):
            return
        backoff = getattr(self, "res_backoff", None)
        if backoff is None:
            backoff = self.res_backoff = resources.Backoff()
        if not backoff.ready():
            return
        age = resources.state_age(self.cfg.state_dir)
        if age is not None and age < resources.STALE_S:
            return
        snap = resources.snapshot(resources.with_timeout(self.run), self.cfg.state_dir, self.cfg.limits, probe=False)
        written = resources.state_age(self.cfg.state_dir)
        if resources.usable(snap) and written is not None and written < resources.STALE_S:
            backoff.ok()
        else:
            backoff.failed()

    def _watch(self, interval):
        while not self._stop.wait(interval):
            try:
                self.sample_resources()
            except Exception as e:  # noqa: BLE001  a reading that fails never stops the watcher
                _log(f"記憶體取樣失敗：{e!r}")
            try:
                self.reloader.maybe()  # a profile added since the server started (0.38)
            except Exception as e:  # noqa: BLE001  never in the way of the watch itself
                _log(f"重讀設定失敗：{e!r}")
            try:
                self.watch_once()
            except Exception as e:  # noqa: BLE001  the watcher thread must outlive any one bad pass
                _log(f"派工監看這一輪失敗：{e!r}")


def serve(cfg, run, stdin, stdout, *, caller, sleep=time.sleep, clock=time.monotonic, status_fn=None,
          snapshot_fn=None, now_fn=_utcnow, watch_interval=WATCH_S, resolve=None, parent_agent=False, start_of=None):
    """Serve MCP on stdin/stdout until stdin closes. Returns 0. resolve: () -> Caller, to look the caller up again
    before each tool that acts or reads a dispatch (`caller` is the identity found at start). parent_agent: the
    server's parent is claude / codex (parent_is_agent, found once at start). start_of: pid -> start time; given, the
    server writes heartbeats."""
    return Server(cfg, run, stdin, stdout, caller=caller, sleep=sleep, clock=clock, status_fn=status_fn,
                  snapshot_fn=snapshot_fn, now_fn=now_fn, resolve=resolve,
                  parent_agent=parent_agent, start_of=start_of).serve(watch_interval)
