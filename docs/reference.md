# 設定檔與登記表格式

[English](en/reference.md) · 繁體中文 · [回 README](../README.md)

給外部轉換或遷移腳本用。sampan 讀不懂的版本不會覆蓋，會報錯。

## `~/.config/sampan/config.toml`（`version = 1`）

| 欄位 | 說明 |
|---|---|
| `version` | 整數，必須是 `1` |
| `[restore] recent_days` | 非負整數，預設 7；`restore` 預設只勾選最近幾天有動過的（重開機或 tmux server 被關掉之後改勾「最後一次存檔時在跑的」） |
| `[ui] start_dir` | 字串路徑，`n`（開新工作）的選目錄畫面從這裡開始；沒寫時用 `~/Projects`（存在的話），否則 `~` |
| `[ui] detach_key` | 字串，預設 `"C-q"`。在 sampan 管的 session 裡按這個鍵就跳回 sampan：從 tmux 外接上的會 detach，sampan 在 tmux 裡切過去的會切回原本的 session；其他 tmux session 裡這個鍵照常傳給程式。sampan 打開畫面與接上 session 前把綁定寫進正在跑的 tmux（不改 `~/.tmux.conf`），並在它管的 session 設 `@sampan` 標記；你自己已經把這個鍵綁成別的，sampan 不覆蓋，`sampan doctor` 會提示。`""` 不綁（並拿掉 sampan 之前綁的）。限制：在 `sampan` 畫面外（例如 `sampan new` 後直接 `tmux attach`）開的 session，要等 `sampan` 畫面下次打開或做完一個動作才有標記；從 tmux 外接上後自己切過別的 session（`Ctrl-b s`），Ctrl-q 會切回上一個 session 而不是 detach |
| `[ui] codex_auto_start` | 布林，預設 `true`。打開 `sampan` 畫面時若 Codex 常駐服務沒在執行，就在背景跑一次 `codex remote-control start`；`false` 不啟動 |
| `[ui] resource_bar` | 布林，預設 `true`。主列表分隔線右端的資源列（總燈、壓縮、swap、負載、執行中／上限）；`false` 不畫、也不開背景取樣 |
| `[limits]` | 同時執行的 agent 數量與記憶體保護，**沒寫這一段也用預設值生效**（見下表）。不認得的鍵會忽略（`sampan doctor` 提示）；舊的 `enforce`、`min_sessions` 會報錯並指向 `count_mode`、`pressure_guard`、`min_auto`、`red_floor` |
| `[mcp] confirm` | 布林，預設 `true`。`sampan mcp serve` 的 `send`、`send_batch`、`new_session`、`cancel_dispatch`、`folder_move`、`resend` 每次都由 agent 自己的權限詢問問你（Claude Code 的權限提示、Codex 的 `approval_mode = "prompt"`）；不確定會先問人的 client 一律拒絕，不跳過。agent 從 Bash 跑 `sampan send`、`sampan send-batch`、`sampan new … --message`、`sampan dispatches cancel`、`sampan dispatches resend` 也被拒絕。`false` 都不問、直接做（照樣記 `actions.log`、可取消）。唯讀的 `list_sessions`、`dispatch_result` 永遠不問；收件用的 `inbox_take`、`reply` 也不經 sampan 問（Claude Code 自己會不會問，看 `sampan mcp install --allow-inbox`） |
| `[update] repo` | 字串，`https://主機/路徑`（不可含 `帳號:token@`、`?`、`#`；不寫就是預設的 GitHub）。`sampan update`、`U` 與 `install.sh` 的更新來源；環境變數 `SAMPAN_REPO` 優先於它。用 `sampan update --set-repo <網址>` 寫入（只有人能跑），第一次 `sampan init` 也可以從 `SAMPAN_REPO` 寫入（預覽裡看得到、問過才寫，`--yes` 不寫）。其他鍵會報錯 |
| `[dispatches] keep_days` | 非負整數，預設 `90`。已完成（`done`、`failed`、`cancelled`）超過這麼多天的派工會清掉本文：`text`、回覆與每段回覆、每次送達的文字、`extra`；那一列、編號與統計欄位（`text_len`、`reply_len`…）留著，編號也不會再被用，`purged` 記成 1。不再有筆數上限 |
| `[save] heal_subagent` | `true` 或 `false`，預設 `true`。登記表裡的 Codex 對話若是審查小代理（不是主對話），`sampan save` 會把它改回父對話：只改這一輪沒認出對話、也沒有 codex 在跑的 session，父對話要在 Codex 資料庫裡、沒封存、不是小代理、目錄相同，沒有別列用著，同目錄也沒有別的 codex 在跑；不然不改，只出警告（`sampan doctor` 也會列）。`sampan save --dry-run` 先看。放在 `[save]`，因為檔案裡有 Codex profile 時 `[codex]` 整段不讀 |
| `[codex] enabled` | 布林，預設 `true`。沒有任何 `agent = "codex"` 的 profile 時，`[codex]` 在記憶體裡當成一個隱含的 Codex profile，第一次 `sampan profile rename／disable／enable／forget／add --codex` 才轉成 `[profiles.<名稱>]`；只要有任何 `agent = "codex"` 的 profile，整個 `[codex]` 都不再作用；設成 `false` 表示不用 Codex（沒有 Codex profile），forget 最後一個 Codex profile 時會寫入 |
| `[codex] home` | Codex 資料夾；沒寫時用環境變數 `CODEX_HOME`，再沒有就是 `~/.codex`（只用在隱含的 Codex profile） |
| `[marketplaces] <名稱> = "owner/repo"` | plugin 來源：GitHub `owner/repo`，或 git 網址（`https://…`、`ssh://…`、`git@host:path`，例如自架的 Gitea）。本機目錄不支援 |
| `[profiles.<名稱>] config_dir` | 必填，字串路徑（可用 `~/`） |
| `[profiles.<名稱>] default` | 剛好一個 profile 要設 `true`：只代表「沒指定 profile 時用哪個」（`sampan new`、選單的預設），**跟要不要設 `CLAUDE_CONFIG_DIR` 無關**。是否設 `CLAUDE_CONFIG_DIR` 看 `config_dir`：剛好是 `~/.claude`（resolve 之後比對）的 profile 啟動時不設這個變數、登入狀態在 `~/.claude.json`；其他 profile 一律帶 `CLAUDE_CONFIG_DIR=<自己的 config_dir>`、用自己的 `.claude.json`（0.18.1 起；之前 `default` 的那個一律不帶變數，把 `default = true` 搬到不在 `~/.claude` 的 profile 會讓它悄悄跑在 `~/.claude`） |
| `[profiles.<名稱>] label` | 顯示用，例如帳號 email |
| `[profiles.<名稱>] agent` | `"claude"`（預設）或 `"codex"`；Codex profile 的 `config_dir` 是它的 `CODEX_HOME`，沒有 `plugins`。有多個 Codex profile 時，sampan 開 Codex 用第一個使用中的，執行中的 Codex session 也都算在它名下（多帳號還不支援） |
| `[profiles.<名稱>] disabled` | 布林，`true` 表示停用（隱藏、不能開新 session、plugins sync 跳過）；預設 profile 不能停用 |
| `[profiles.<名稱>] plugins` | 字串清單，每項 `plugin@marketplace`，marketplace 必須在 `[marketplaces]` |

路徑覆寫：環境變數 `SAMPAN_CONFIG`（設定檔，預設 `~/.config/sampan/config.toml`）、`SAMPAN_STATE_DIR`（狀態資料夾，預設 `~/.local/state/sampan/`）。

### `[limits]`（0.28）

| 鍵 | 預設 | 說明 |
|---|---|---|
| `max_sessions` | `"auto"` | `"auto"`、整數、或 `0`（不限數量）。`auto` ＝ `clamp(floor((RAM GiB − reserve_gb) ÷ per_session_gb), min_auto, 64)`；16 GiB 的機器是 16（**經驗值**：公式的常數只為了給這台一個起點，不代表實際占用） |
| `count_mode` | `"warn"` | 超過數量上限時：`"warn"` 只警告並列出可以停的 session；`"block"` 也拒絕新增 |
| `pressure_guard` | `true` | 記憶體紅燈時拒絕新增；`false` 只顯示 |
| `swapout_per_min` | `1000` | 「正在把記憶體寫進 swap」的門檻（`Swapouts` 計數器，每分鐘次數） |
| `reserve_gb`、`per_session_gb`、`min_auto` | `8`、`0.5`、`4` | `auto` 的常數與下限 |
| `red_floor` | `4` | 沒寫 `[limits.owners]` 時，記憶體紅燈下全機最多還能有幾個 |
| `reserve_per_owner` | `3` | 每位擁有者的保底（紅燈下可以開到幾個；`block` 模式下別人沒用到的保底也不能被占走） |
| `protect` | `["*-pm"]` | 不列為「可以停」的名稱樣式 |

`[limits.owners]` 只放「擁有者名稱 = profile 清單」（一個 profile 只能在一處；沒列的 profile 與 tmux 外的 `claude` 歸「其他」，紅燈下沒有保底）。**記憶體紅燈**（只有這個會擋）＝下列任一：壓縮 >40% 或 swap ≥45%（占 RAM）而且正在寫出 swap；壓縮與 swap 同時偏高；上述第一種成立後 10 分鐘內壓縮或 swap 仍偏高；可用記憶體 `kern.memorystatus_level` <15。負載只顯示，不參與。讀不到的項目當「不知道」，不會因為量不到就拒絕。

狀態資料夾多了：`resources.json`（最近兩次取樣、`last_swapout_red_at`、開機時間，最多每 30 秒寫一次）、`limits-reservations.json`（正在啟動、還沒出現在 `ps` 的名額，每筆約 2 分鐘後自己失效）、`limits.lock`、`resources.lock`。舊版會忽略它們。

MCP `list_sessions` 頂層多一個 `limits`：`running`、`starting`、`limit`、`over`、`count_mode`、`by_owner`、`outside_tmux`、`memory`（`green`／`yellow`／`red`／`unknown`）、`items`（`compressor`、`swap`、`level`）、`load` 與 `resources`（`ram_bytes`、`swap_used_bytes`、`swap_total_bytes`、`compressor_pct`、`swapout_rate`、`level`、`load5`、`cores`、`at`；讀不到是 `null`）。

### `[wake]`（0.38）

| 鍵 | 預設 | 說明 |
|---|---|---|
| `idle_stop_min` | `120` | 開了叫醒（`sampan wake on`）的 session 閒置多少分鐘後由 `sampan connect` 自動停；最小 30，錯的值用預設並由 `doctor` 警告 |

狀態資料夾多了 `wake.json`（開關，以登記表 id 為鍵）、`wake.lock`、`connect-config.json`（`sampan connect` 最後讀到的設定時間）。舊版會忽略它們。

### `[ctx]`（0.39）

| 鍵 | 預設 | 說明 |
|---|---|---|
| `mode` | `"warn"` | 送訊息前發現對方 context 超過門檻時：`"warn"` 只警告、照送；`"block"` 擋下不送。錯的值用 `"warn"` 並由 `doctor` 警告 |
| `limit` | `250000` | 一般門檻（tokens），10000 到 2000000 |
| `[ctx.roles]` | `pm = 400000` | 標籤對門檻。寫了這一張就**整張取代**預設（沒寫 `pm` 時，標 `pm` 的 session 用 `limit`，`doctor` 會說） |

個別 session 的門檻與標籤放在狀態資料夾的 `ctx.json`（以登記表 id 為鍵）與 `ctx.lock`，由人用 `sampan ctx limit`／`sampan ctx role` 設定（0.39 階段 2）。取值順序：個別 `limit` → 標籤對照 `[ctx.roles]` → `[ctx] limit`。舊版會忽略這些。

超過門檻時給上游的提醒放在 `ctx-alerts.json`（與 `ctx-alerts.lock`；只有 sampan 自己寫，舊版不讀；較新版本寫的只讀不改）：每個上游最多 10 筆、2 小時過期、看過就消失；沒人收到的記在這裡讓 `doctor` 顯示 24 小時。

## `registry.json`（`version = 3`，在狀態資料夾裡）

```json
{
  "version": 3,
  "machine": "…",
  "saved_at": "2026-01-01T09:00:00+00:00",
  "sessions": [
    {"tmux": "work", "agent": "claude", "profile": "alice", "session_id": "…",
     "cwd": "/Users/u/proj", "state": "active", "seen_at": "2026-01-01T09:00:00+00:00",
     "server": "…", "pid": 12345, "id": "…", "alias": "", "model": "sonnet[1m]"}
  ]
}
```

| 欄位 | 說明 |
|---|---|
| `tmux` | tmux session 名稱（唯一） |
| `agent` | `"claude"` 或 `"codex"` |
| `profile` | config.toml 的 profile 名稱；codex 為 `""` |
| `session_id` | Claude 的對話 id，或 Codex 的 thread id |
| `cwd` | 工作目錄（絕對路徑） |
| `state` | `"active"` 或 `"retired"` |
| `seen_at` | 最後一次看到的時間 |
| `server` | 最後一次看到時的 tmux server 識別（pid 與啟動時間），用來分辨「使用者關掉了」與「重開機後等待接回」 |
| `pid` | 最後一次看到的 agent 行程，整數或 `null` |
| `id` | 這個 session 固定的 id（`str(uuid.uuid4())`），改名、搬資料夾、換 profile 都不變；畫面顯示前 8 碼。指令與 MCP 工具可用名稱、完整 id、或 ≥ 8 碼且唯一的前綴指定（不唯一時回錯並列出候選：名稱加前 8 碼） |
| `model` | 選填（0.20）：這個 Claude session 啟動時帶的 `--model` 值；沒設就**沒有這個 key**（檔案跟舊版寫的一樣）。只是啟動參數，不寫 profile 的 `settings.json`；Codex 的列不能設。舊版 sampan 讀到有 `model` 的列會拒絕讀這份登記表（跟任何不認得的 key 一樣，不會覆蓋檔案）；先 `sampan model <名稱> --clear` 再降版 |
| `alias` | 別名：自由文字、不可空白、不含控制字元、最長 50 字；`""` 是沒設（以名稱代替）。改別名不動 tmux 也不動 id，下次啟動才套用到 Claude 的 `--name` 與 Remote Control 名稱 |

`version = 1`、`2` 的舊檔仍可讀（缺的 `agent` 視為 `claude`、`pid` 視為 `null`、`id` 與 `alias` 由 `sampan migrate` 補上），0.15 寫入時一律是 3。0.14 以前的 sampan 讀到 3 會拒絕、不覆蓋；要降到 0.14 就先降到 0.16、在那裡跑 `sampan migrate --revert`（見下）。每次改寫前，若 session 有實際變動（`seen_at`、`pid`、`server` 不算），會把舊檔複製到 `history/registry-<時間>.json`（保留最近 20 份）。時間（`saved_at`、`seen_at`、歷史檔名）一律以 UTC 寫入（`+00:00`），畫面上顯示時才換成本地時間；舊版留下的歷史檔名可能是本地時間。

## `folders.json`（`version = 2`，在狀態資料夾裡）

session 資料夾，只給畫面和 `sampan folder` 用；`save`、`restore`、重開機接回都不讀也不寫它，登記表也不放資料夾。版本 2 的格式是 `{"version": 2, "folders": {"<資料夾 id>": {"name": "甲", "parent": "<上層資料夾 id 或 null>", "collapsed": false}}, "sessions": {"<session id>": "<資料夾 id>"}, "pending": {"<名稱>": "<資料夾 id>"}}`：資料夾有自己的 id 與上層，session 用登記表的 `id` 歸屬，所以 session 或資料夾改名、搬層都不會掉歸屬（只有被動到的那一筆變）；`pending` 放還沒有登記表那一列的成員（例如 `sampan new` 先放進資料夾的 Codex），照名稱等著。版本 1 是 `{"version": 1, "folders": {"客戶/甲": {"collapsed": false}}, "sessions": {"<名稱>": "客戶/甲"}}`（路徑為鍵，用 `/` 分層，每段不能是空的、不含控制字元），仍可讀，0.15 寫入時一律是 2；沒有 `id` 的成員在登記表升級前仍照版本 1 寫。不在 `sessions` 裡的 session 在最外層。讀寫時用登記表的鎖；檔 600。登記表沒有的 session 不會列出，資料夾沒寫的上層會自動補上。檔案讀不到、不是 JSON、`version` 不是 1 或 2 時，列表平坦列出全部 session，所有資料夾操作回 2 並說明，壞檔不會被覆寫。

| 指令 | 作用 |
|---|---|
| `sampan folder list` | 印樹：每層縮排兩格，資料夾 `▸ 名稱/`（收合）或 `▾ 名稱/`，其下是 session 名稱 |
| `sampan folder add <路徑>` | 建資料夾（缺的上層一起建） |
| `sampan folder rename <路徑> <新名稱> [--merge]` | 只改最後一段；同層已有同名時要加 `--merge` 才會合併，否則回 2 |
| `sampan folder rm <路徑>` | 刪資料夾，裡面的 session 與子資料夾搬上一層，不停、不忘記任何 session |
| `sampan folder move <名稱或路徑>... <目的｜/> [--merge]` | 搬 session 或資料夾；`/` 是最外層；來源是 `folders.json` 裡的路徑就當資料夾，否則必須是登記表裡的 session，找不到回 2 |
| `sampan new … --folder <路徑>` | 開成功後才把新 session 放進資料夾（沒有就建）：結束碼 0，或結束碼 1 但 tmux session 已經在（Codex 已就緒、還沒登記）；寫失敗只警告 |

`sampan rename`、`sampan forget`、`sampan profile forget` 會同步 `folders.json`；同步失敗只多一行 `⚠ 資料夾設定沒同步：…`，不影響原動作。

## `dispatches.db`（`dispatches.json` 在 0.17 起只是空殼，都在狀態資料夾裡）

派工紀錄：一則從呼叫者 session（或終端機）送給目標 session 的訊息。0.17 起放在 sqlite 資料庫 `dispatches.db`（WAL 模式，`-wal`、`-shm` 與它同在；檔 600、資料夾 700），不再是 `dispatches.json`；`dispatches.json` 留一個空殼 `{"version": 3, "dispatches": [], "moved_to": "dispatches.db"}`，0.16 以前的 sampan 讀到版本 3 會拒絕、不覆蓋。進程之間照舊用同資料夾的 `dispatches.lock`（fcntl）鎖住，所有寫入都在持鎖時做；一般開檔不會建立資料庫（檔案不見就報錯），只有遷移才會建。資料庫不能放在 Windows 磁碟（WSL 的 `/mnt/…`）：`sampan doctor` 報錯，sampan 也拒絕在那裡送派工。表：`messages`（一則訊息一列，欄位見下）、`deliveries`（每次送達：取信、貼全文或直接送）、`delivery_messages`（哪些訊息在同一次送達）、`rings`（門鈴）、`replies`、`reply_parts`（每一段回覆）、`inboxes`（心跳）、`meta`。`messages` 每列：

| 欄位 | 說明 |
|---|---|
| `id` | 4 個小寫 hex |
| `from_name`、`from_profile`、`from_agent` | 呼叫者（人在終端機送的，`from_name` 是「終端機」；不是 sampan session 的 agent 透過 MCP 送的，是「未登記的 session（claude）」這樣，收不到完成通知） |
| `from_kind` | 呼叫者是哪一種：`terminal`（人在終端機）、`unregistered`（不是 sampan session 的 agent）、`session`（sampan session）。只有 `session` 才會依 `from_name` 認呼叫者（完成通知、MCP 看結果與取消）。沒有這欄的舊紀錄：`from_name` 是「終端機」視為 `terminal`，其他視為 `session` |
| `to_name`、`to_agent`、`to_profile` | 目標 session |
| `text` | 含來源行的完整送出內容；完成超過 `keep_days` 天後清空（`NULL`） |
| `state` | `queued`、`sent`、`done`、`failed`、`cancelled` 其中之一（對外只有這五個；細分看 `status`） |
| `created`、`sent_at`、`done_at` | UTC ISO 時間；`sent_at`、`done_at` 可為 `null` |
| `reply`、`reason` | 回覆內容（最新那一段，或 `null`）；失敗或取消的原因，或排隊、等回覆時在等什麼（固定的字見下） |
| `notify`、`notified` | 是否要在完成或失敗時通知呼叫者、是否已通知 |
| `thread_id` | 對話識別，或 `null` |
| `startup` | `sampan new --message` 的開場訊息（新 session 可能還沒登記）；沒有這欄的舊紀錄視為 `false` |
| `raw` | 直接送（`send --raw`、MCP `raw=true`）：`text` 是原文，沒有來源行；預設 `false` |
| `extra.restore_profile` | `send --restore --profile X`（MCP `profile`，0.19）：接回前要把登記表換成的 profile；沒有這個 key 就用登記表原本的 |
| `extra.restore`、`extra.restore_phase`、`extra.restore_at` | `send --restore`（MCP `restore=true`，0.18）：`restore` 為 `true` 表示寄件者要先接回已停止的對方；`restore_phase`（`launching`、`starting`、`rc`、`ready`）與 `restore_at`（UTC）是同一個對方的這類派工共用的接回進度，`resend` 會清掉進度、留著 `restore` |
| `batch` | 批次編號（`b` 加 4 個小寫 hex），不是批次送出的是 `null`。同一批的派工共用它 |
| `to_id`、`from_id` | 目標與呼叫者在登記表裡的 `id`；改名後仍靠它找到對方，所以途中改名不會漏掉回覆與通知。舊紀錄是 `""`（改靠名稱）|
| `machine` | 派工發生的那台機器的 id |
| `batch_skipped` | 只在一批的第一筆有意義：這批跳過了幾個 session（給完成通知用）；預設 `0` |
| `status` | 細分狀態，見下；舊紀錄沒有這欄時由 `state` 推出（`sent` 當 `pasted`、`done` 當 `replied`） |
| `in_reply_to`、`thread` | 保留欄位（這則回的是哪一則、屬於哪條對話），0.17.0 還沒有功能用它 |
| `text_len`、`reply_len`、`purged` | 本文與回覆的字數（清除本文之後仍在）、本文是否已清除（`0`／`1`） |
| `extra` | 這個 sampan 不認得的欄位（JSON），原樣保留；清除本文時一起清掉 |

**細分狀態 `status`**（對外的 `state` 不變；`dispatch_result` 與 `sampan dispatches show` 另外給 `status`，`search --state` 兩種都認）：

| `status` | 意思 | 對外 `state` |
|---|---|---|
| `queued` | 排隊中 | `queued` |
| `rung` | 已按門鈴，等對方取信 | `queued` |
| `taken` | 已取走，對方還在做 | `sent` |
| `partial` | 已有回覆段落，對方還在做 | `sent` |
| `pasted` | 已貼全文，等回覆 | `sent` |
| `replied` | 這一輪結束，有回覆 | `done` |
| `unanswered` | 已取走，這一輪結束卻沒有回覆（逐字稿裡找不到那一輪：`/clear`、換了對話） | `failed` |
| `failed` | 送不出去、對方停了、被中斷… | `failed` |
| `cancelled` | 寄件者取消 | `cancelled` |

`unanswered` 之後對方再 `reply`（送達沒被封存）：補一段、改成 `replied`，並通知寄件者。已取走還沒回的（`taken`、`partial`、`unanswered`）會列在對方下一次 `inbox_take` 的回傳裡，`/clear` 或壓縮之後也看得到。

**每段回覆的 `how`**：`tool`（工具回覆：對方用 `reply`）、`marker`（標記分段：貼全文時依行首的 `〔回覆 <編號>〕` 切開）、`whole`（整段）、`fill`（整段補給：這一輪結束了還沒回，拿那一輪最後一段文字補上）。`reply` 欄是最新那一段；每一段看 `dispatch_result` 的 `replies` 或 `sampan dispatches show`。

**固定的 `reason`**（`dispatch_result`、`dispatches show`、`actions.log` 同一套）：

| `reason` | 什麼時候 |
|---|---|
| 對方正在忙 | 排隊中，對方在忙（在等使用者回應時是「對方在等使用者回應」） |
| 已按門鈴，等對方取信（<碼>，<HH:MM>） | `rung`：門鈴已輸入，等對方呼叫 `inbox_take` |
| 對方沒有可用的 sampan MCP，改用貼全文 | 沒有有效心跳，這次貼全文 |
| 門鈴沒人應，改用貼全文 | 對方閒著、門鈴之後那一輪已結束卻沒取信（或門鈴按了 15 秒後還不在對方逐字稿、也不在輸入框裡），改貼全文；對方閒著或已停止時最多等 10 分鐘 |
| 對方停在權限提示（可能是 inbox_take 沒允許） | 按了門鈴，對方卡在權限提示 |
| 已取走，對方還在做 | `taken` |
| 已有回覆段落，對方還在做 | `partial` |
| 已取走，這一輪結束卻沒有回覆 | `unanswered` |
| 寄件者已取消 | 取消了已經到對方那裡的訊息 |
| 排在前面的派工還沒送完 | 同一個收件者前面還有送達沒結束；直接送在等它前面的，它後面的在等它（不在 0.17 規格的固定清單裡，實作時加的） |

其他照舊的原因（「對方 session 已停止」「對方沒回這則就換了下一則」「找不到回覆」…）不變。

**一個收件者同時只有一個進行中的送達。** 排給同一個收件者的訊息（不論誰寄的）依時間順序一起送：貼全文時在最前面加一行 `〔sampan 轉送｜<N> 則，依時間順序；前後衝突時以後面的為準｜每則請用〔回覆 <派工id>〕開頭分段回覆，sampan 會帶回〕`，回覆依行首的 `〔回覆 <編號>〕` 切成各則的段落，少了標記的那幾則拿整段。直接送（`raw`）留在原來的位置，不跟別則併。誰推進了任何一則，就推進那個收件者的整條線。Codex 收件者 0.17.0 一律貼全文（沒有門鈴），而且第二則要等第一則答完才送（以前會馬上 `codex queue` 進去）。

**門鈴與取信（Claude 收件者）。** 收件者的 sampan MCP 有有效心跳時，sampan 不貼全文，只在它的輸入框輸入一行門鈴：`〔sampan 門鈴 <碼>〕你有 <N> 則新訊息（來自 <名稱> <數量>、…）。請呼叫 mcp__sampan__inbox_take 一次取完、全部看完再動手；每則做完用 mcp__sampan__reply 回一次（那是最終回覆，不要用來報進度）。工具沒載入時先用 ToolSearch 找 sampan。`。agent 呼叫 `inbox_take`（一次取走全部，附收據編號，依時間順序），做完每一則用 `reply` 回；這一輪結束時還沒回的，拿那一輪最後一段文字補上（`fill`，整段補給）。判斷「這一輪結束」要連續兩次看到對方閒著。心跳：每個 `sampan mcp serve` 最多每 30 秒寫一次；有效 = 2 分鐘內、行程還活著且啟動時間吻合、對話 id 等於登記表現在看到的、版本 ≥ 0.17。對方閒著、門鈴之後那一輪已結束卻沒取信，或門鈴按了 15 秒後還不在對方逐字稿裡（也不在輸入框裡），就當沒人應，改貼全文；10 分鐘只是上限：對方閒著或已停止時，門鈴最多等 10 分鐘。限制：在 subagent 裡呼叫 `inbox_take`，收據會寫在 subagent 的逐字稿裡，主對話這一輪的結束 sampan 看不到，那幾則會變成「已取走，這一輪結束卻沒有回覆」。

**重送 `resend`**（`sampan dispatches resend <編號>`、MCP `resend`）：限失敗、已取消、已回覆的。編號、舊的回覆段落和原本的 `created` 都留著；舊的送達封存，對方對舊送達的遲到回覆只記成歷史、不算這次的回覆；排隊 30 分鐘的上限從重送那一刻起算。

`sampan new --message` 建的派工一開始就是 `sent`（`sent_at` 是開新 session 的時間；`text` 與 `outbox/<id>.txt` 都不以換行結尾，因為 `$(cat …)` 會去掉結尾換行，不然回覆對不上）；`thread_id` 由之後的推進從狀態列補。新 session 還沒被認出來時不判失敗，`reason` 寫「對方 session 還在啟動」：Codex 還沒有對話（未登記）時只要那個 Codex 還在跑就一直等；tmux 在、agent 還沒看到（Claude 已登記但「已停止」、或沒有 agent）時最多等 120 秒；停在信任資料夾等提示時一直等。

狀態怎麼走：`queued`（排隊）→ `sent`（已送出，`sent_at`）→ `done`（`reply` 是這則訊息的回覆）或 `failed`（`reason` 寫原因）；`cancelled` 從 `queued` 來（還沒送出，`reason`「已取消」；已按門鈴的也算，取信時不會再把它交給對方），或從 `sent` 來（已取走、已有回覆段落、已貼全文的：不再等回覆，訊息已在對方那裡，`reason`「寄件者已取消」，不發通知；0.16 寫的舊紀錄是「不再等回覆」）。取消之後對方才給的回覆只記成歷史，不改狀態。`done_at` 是結束的時間。推進只在鎖裡做（先讀最新的再判斷再寫），所以同一筆不會被送兩次。按任何鍵或跑 `codex queue` 之前，先把紀錄寫成 `sent`（`reason`「送出中」）：sampan 在送到一半被砍掉，這筆也不會再送一次（之後變「找不到回覆」），也就是最多送一次；只有確定什麼都沒送出（對方輸入框有字、讀不到畫面、tmux 載入失敗…）才退回 `queued`。貼上後按 Enter 失敗（文字已在對方輸入框）或 `codex queue` 逾時（Codex 可能已收下）直接算 `failed`（「可能已送出，請確認」），不會再送一次（完成通知同理：算已通知，`reason` 寫明）。對方畫面在 tmux 捲動模式（copy mode）時不貼，繼續排隊。

`sent` 之後怎麼結束：對方閒著時，逐字稿裡這則訊息之後有回答 → `done`；這則之後沒有回答、就有人打了下一則 →「對方沒回這則就換了下一則」；Codex 這輪結束但沒有回覆文字、或 Claude 連續兩次閒著都沒有回覆文字 →「對方這輪結束了，但沒有回覆文字」；連續兩次閒著都找不到這則訊息 →「找不到回覆」（中間只要看到對方在忙就重新算）。

直接送（`raw`）怎麼結束：貼上、按 Enter 後，對方的 Claude 一回到閒著，逐字稿裡出現這個指令（內容等於原文、含 `<command-name>/X</command-name>` 的 user 紀錄，或 `system`／`local_command` 紀錄）→ `done`；回覆是之後的回答文字，沒有就是「指令已執行（沒有文字回覆）」。對話編號換了（`/clear`）→ `done`，回覆「對方換成新對話（編號前 8 碼）」。送出後畫面停在選單或提示（連續兩次）→ `failed`「指令打開了選單，請自己到那個 session 處理」，sampan 不按任何鍵。對方忙著時不判選單。內容限制：單行、以 `/` 開頭、最長 500 字、不含控制字元，只限 Claude（給 Codex 拒絕「直接送目前只支援 Claude」）。

批次：同一批每筆各是一筆派工；一次只送給 `running` 而且閒著的，其他的不排隊、算 `skipped`（附原因）。整批每一筆都結束（`done`、`failed`、`cancelled`）後送**一則**通知 `〔sampan：批次 <編號> 完成：N 完成、M 失敗、K 跳過，用 dispatch_result 看〕`，各筆不另外通知；其中有一筆失敗或取消，整批照樣會結束並通知。`sampan dispatches show` 不收批次編號。

`sampan send` 的結束碼：0 送出或排隊中（`--wait`：已回覆）、1 失敗、2 拒絕或讀不到檔、124 `--wait` 逾時（派工照樣留著）、130 按了 Ctrl-C（派工照樣留著）。`sampan dispatches show <編號> [--wait 秒]`：推進一次（或每 2 秒推進到做完、最多等那麼久），印出狀態（含細分狀態）、從誰給誰、原因、完整回覆、每一段回覆與每次送達；結束碼 0 已回覆或還在進行（沒帶 `--wait`）、1 失敗或取消、2 沒有這筆或讀不到檔、124 `--wait` 逾時、130 Ctrl-C。完成或失敗通知（`notify`）用 `outbox/<id>-notice.txt` 送到呼叫者的 session：完成是 `〔sampan：<對方> 已回覆派工 <編號>，用 sampan 工具 dispatch_result 看內容〕`，失敗是 `〔sampan：給 <對方> 的派工 <編號> 失敗：<原因>〕`。

其他看派工的指令（都唯讀）：`sampan dispatches [--all] [--by-target]`（預設只列排隊中與等回覆的；`--by-target` 依收件者分組，列排隊數、等回覆數與心跳）、`sampan dispatches search [關鍵字] [--from 名稱] [--to 名稱] [--since 日期] [--until 日期] [--state 狀態] [--limit 筆數]`（關鍵字是字面比對，找 `text` 與 `reply`，本文已清除的只找得到欄位；`--from`、`--to` 可重複，認名稱、別名、id 或 id 前綴；日期 `YYYY-MM-DD` 用台北時間，`--until` 含當天；`--state` 認五個 `state` 或細分 `status`；最新的在前，預設 50 筆，`--limit 0` 全部；一則一行：編號、時間、從、給、狀態、前 60 字）、`sampan dispatches inbox <session>`（某個 session 的收件匣：排隊中、已按門鈴、已取走沒回覆各幾則，心跳，最後一次門鈴，最近 20 則）。`sampan dispatches resend <編號>` 重送（上面）；它跟 `cancel` 一樣，agent 在 `[mcp] confirm` 開著時從 Bash 跑會被拒絕。

`sampan send-batch NAME… -m 訊息 [--raw] [--restore [--profile PROFILE]] [--wait] [--timeout 秒]`、`sampan send-batch --folder 路徑 -m 訊息`（含子資料夾；名稱與 `--folder` 擇一）：結束碼同 `sampan send`；`--wait` 等整批做完、逐筆印出；有跳過的會列出（不影響結束碼）。

`sampan send`／`sampan new --message` 的呼叫者也從上層行程找（跟 MCP 一樣）：agent 用它的 shell 工具跑的，記成那個 sampan session（或「未登記的 session」），送給自己會拒絕；只有上層沒有 claude／codex 行程時才是「終端機」。這兩個指令不發完成通知，用 `sampan dispatches show` 看回覆。

讀不懂的檔不會覆蓋；資料庫打不開時，需要它的指令報錯（結束碼 2），不會建一個空的頂替。完成超過 `[dispatches] keep_days`（預設 90）天的派工清掉本文（見該欄位），一個鐘頭最多清一次；不再有 7 天、200 筆的上限。`outbox/<id>.txt` 放要送出的原文（檔 600），本文清掉時一起刪。

## `sampan mcp serve` 的工具

stdio MCP server（每行一則 JSON-RPC 2.0；協定版本 `2025-06-18`，client 要 `2025-03-26` 時用它）。由 Claude Code／Codex 啟動，呼叫者是誰從 server 的上層行程找：最近的 claude／codex 行程所在的 tmux pane，再對到登記表裡同名、同 agent 的那列；對不到就是「未登記的 session」（來源行與派工紀錄寫「未登記的 session（claude）」這樣；上層沒有 agent 行程、或一開始就讀不到 ps 時寫「未登記的 session」——MCP 的呼叫者永遠不會寫成「終端機」），工具照樣能用，只是收不到完成通知。每次呼叫會動作或看派工的工具前都重新找一次（Codex 要有對話後才登記、session 可能被接手或改名）；只有讀不到（tmux、ps 或登記表讀不到）時才沿用已知的身分；確定對不到登記表（沒有那列、agent 不同）就改成未登記。`dispatch_result`、`cancel_dispatch` 只認這個呼叫者發出的派工（這個 server 建的，或 `from_kind` 是 `session` 而且 `from_name` 是呼叫者的 session），別人的一律回「沒有派工 <編號>（或不是這個 session 發出的）」。工具回傳的文字是 JSON；拒絕（找不到對方、client 不會先問使用者、Codex 工具沒設成每次詢問）是 `isError: true` 的結果。

| 工具 | 參數 | 回傳 | 核准 |
|---|---|---|---|
| `list_sessions` | 無 | `machine`（`id`、`name`：這台機器）；`sessions`：每列 `name`、`id`（完整 id；其他工具可用名稱或 id 指定）、`machine`（這台機器的 id）、`alias`（沒設是 `""`）、`model`（沒設是 `""`）、`agent`、`profile`、`cwd`、`folder`（所在資料夾，`""` 是最上層；`folders.json` 讀不到時全是 `""`，`warning` 說明）、`state`（`running`、`stopped`、`retired`…；舊版的合併顯示值，retired 的一律是 `retired`，要知道有沒有在跑讀 `live`）、`registry`（登記表怎麼標：`active`、`retired`，沒登記是 `""`；0.27）、`live`（實際有沒有在跑：`running`、`stopped`、`unknown`＝tmux 讀不到；0.27）、`activity`（`idle`、`busy`…）、`last`（UTC ISO 或 `null`）、`wake`（`on`、`suspended`、`""`；0.38，見 [hub.md](hub.md)）；讀不到 tmux 時多一個 `warning` | 不問 |
| `send` | `session`（名稱或 id）、`message`、`raw`（預設 `false`，直接送：單行、`/` 開頭、最長 500 字、只限 Claude）、`wait`（預設 `false`） | `dispatch`、`state`，做完時有 `reply`，還沒送出時有 `reason`。`wait` 最多等 60 秒；沒等到的照樣留著，完成或失敗時往呼叫者的 session 送一則通知 | 問 |
| `new_session` | `name`、`target`（`claude:<profile>`、`<profile>` 或 `codex`）、`cwd`、`message`、`folder`（選填，跟 `sampan new --folder` 一樣，沒有就建立）、`model`（選填，跟 `sampan new --model` 一樣，Claude 專用） | `dispatch`（跟 `sampan new --message` 一樣，開場訊息的派工）。新目錄的信任提示：`confirm = true` 而且呼叫的是 Claude Code（它的權限提示顯示完整參數；Codex 還沒確認，不自動信任）時，你已在權限提示看過 `cwd`，sampan 只替你信任「提示上顯示的正是這個 `cwd`」的那一個；其他提示（別的目錄、更新、認不出的選單）和 `confirm = false` 時一律不按鍵，回 `isError` 說停在哪個提示、`tmux attach -t <名稱>` 進去處理，開場訊息處理完才開始（派工照樣可用 `dispatch_result` 看）。Claude 在時限內沒啟動完成（例如停在登入或主題畫面）也回 `isError`；已替你信任的目錄會寫在訊息裡 | 問 |
| `send_batch` | `sessions`（名稱清單，不能重複）、`message`、`raw`（預設 `false`）、`wait`（預設 `false`，最多 60 秒） | `batch`（批次編號）、`items`（每筆 `session`、`dispatch`、`state`、`reply`／`reason`）、`skipped`（**清單**，每筆 `session`、`reason`）。只送給執行中而且閒著的，其他不排隊；整批做完才送一則通知 | 問（一次） |
| `dispatch_result` | `id`（派工編號，或 `send_batch` 的批次編號）、`wait`（0–60 秒，預設 0） | `dispatch`、`state`、`label`、`to`、`reply`（最新那一段）、`reason`，加上 0.17 的 `status`、`status_label`、`replies`（每段：`id`、`how`、`how_label`、`at`、`latest`、`late`、`text` 最多 2,000 字）、`deliveries`（每次送達）、`last_ring`（最後一次門鈴）、`merged_with`（一起送的其他派工）；舊的欄位不變。給批次編號時回整批：`batch`、`items`，`skipped` 是**數字**（跳過幾個） | 不問 |
| `cancel_dispatch` | `id`（派工編號；批次編號會被拒絕，要逐筆取消） | `dispatch`、`state`；排隊中的取消（已按門鈴的也一樣），已送出的改成不再等回覆（多一個 `reason`「寄件者已取消」） | 問 |
| `resend` | `dispatch_id`（派工編號；批次編號會被拒絕） | `dispatch`、`state`，做完時有 `reply`，否則有 `reason`。限失敗、已取消、已回覆的 | 問 |
| `inbox_take` | 無 | 純文字：一次取走寄給你的所有新訊息（依時間順序，附收據編號、來源與時間），以及之前取走還沒回的；上一個送達還沒結束時取不到新的 | 不問 |
| `reply` | `dispatch_id`（`inbox_take` 列出的）、`text`（最多 100,000 字）、`receipt`（選填，收據編號） | 純文字確認。這是給寄件者的最終回覆：做完再回、每則一次、不要報進度；取消或重送之後才到的只記成歷史 | 不問 |
| `folder_move` | `sessions`（名稱清單）、`folder`（路徑，`/` 是最上層；沒有就建立） | `moved`、`folder`。跟 `sampan folder move` 一樣只改畫面分組；有一個名稱找不到、資料夾名稱不合法或 `folders.json` 壞了就整筆不改 | 問 |

核准由 agent 自己的權限詢問做：`confirm = true` 時，`tools/list` 裡會動作的工具（`send`、`send_batch`、`new_session`、`cancel_dispatch`、`folder_move`、`resend`）帶 `_meta["anthropic/requiresUserInteraction"] = true`，Claude Code 每次呼叫都跳自己的權限提示（終端機每次都問，auto／bypass 模式也問，沒有「不再詢問」；Remote Control 照官方文件應該會顯示完整的權限提示、不給一鍵核准，但還沒在手機上實測過）；提示裡是工具名稱與完整參數，不同意就回「不要」，要改訊息就請 agent 改了再送（sampan 不再有自己的表單，也沒有「改訊息」欄位）。名稱、目標、目錄有換行或控制字元會在送出前就拒絕。`new_session` 跟 `sampan new` 用同一套檢查（名稱、profile 停用、Codex 停用、tmux session 已存在、目錄不存在）。同意派工就算同意它的完成或失敗通知，不另外問。`dispatch_result` 看到已回覆或失敗的結果後就不再發通知。server 活著時每 3 秒推進這個呼叫者發出的派工（每一輪只讀一次 session 狀態；只剩完成通知還欠著、而寄件方不是執行中的派工，改成每 30 秒才試一次）；它跑的子程式一律 stdin 接 `/dev/null`，不會讀到 JSON-RPC 的輸入。

來源行寫明來自誰、派工編號，並提醒對方「直接回覆文字即可，sampan 會帶回」（`〔sampan 轉送｜來自 <誰>｜派工 <編號>｜直接回覆文字即可，sampan 會帶回〕`）；完成與失敗通知的文字不變。

### 安裝與核准方式

`sampan mcp install` 對每個啟用的 Claude profile 跑 `claude mcp add --scope user sampan -- <sampan 路徑> mcp serve`（帶該 profile 的 `CLAUDE_CONFIG_DIR`），Codex 啟用時跑 `codex mcp add sampan -- <sampan 路徑> mcp serve`（Codex 家目錄不是 `~/.codex` 時帶 `CODEX_HOME`）；已經裝了的略過。Claude profile 裝了沒，是讀它的 `.claude.json`（default profile 是 `~/.claude.json`）裡的 `mcpServers.sampan`，不為了檢查去跑 `claude`（跑一次就可能更新登入資訊）；檔案讀不到或格式不對時才改用 `claude mcp get`。`sampan mcp uninstall` 對應 `remove`。兩者都有 `--dry-run`，也都可用 `--profile <名稱>`（可重複，Codex 用它的 profile 名稱）只處理指定的 profile，名稱不存在時什麼都不做、結束碼 2；每行結果記在 `actions.log`（標籤 `mcp`）。裝好後要重開該 profile 的 session 才看得到工具。`sampan doctor` 用一行顯示裝在哪些 profile（都沒裝時不顯示）。

**`--allow-inbox`**（只有 `install` 有）：在各 Claude profile 的 `settings.json` 的 `permissions.allow` 加上 `mcp__sampan__inbox_take`、`mcp__sampan__reply`，讓收到門鈴的 agent 取信和回覆時 Claude Code 不再跳權限提示（不然門鈴會卡在權限提示上，派工顯示「對方停在權限提示（可能是 inbox_take 沒允許）」）。帶 `--allow-inbox` 就不問；沒帶時在終端機會問一次「讓 agent 取信和回覆不用每次按允許？(y/N)」；沒有終端機又沒帶旗標就不加。加之前先備份成 `settings.json.bak-sampan-<時間>`，只在 `allow` 尾端補缺的那兩條，其他每個鍵和項目、順序原樣保留，檔案以 UTF-8 讀寫；`permissions.allow` 格式不認得就不動並說明。`uninstall` 一律拿掉這兩條（即使 `claude mcp remove` 失敗也拿）。`sampan doctor` 對每個裝了 sampan MCP 的 profile 用一行 info 說取信／回覆要不要按允許。

`[mcp] confirm = true` 的做法（失敗就關）：

- **Claude Code**：工具帶 `anthropic/requiresUserInteraction`，每次呼叫都問，連 auto／bypass 模式也問。
- **Codex**：`sampan mcp install` 在 Codex 的 `config.toml` 寫 `[mcp_servers.sampan.tools.<工具>]` 的 `approval_mode = "prompt"`（`send`、`send_batch`、`new_session`、`cancel_dispatch`、`folder_move`、`resend`）；`inbox_take`、`reply` 在 `confirm` 開著時寫成 `approve`（收信回信不問）。0.14 新增 `send_batch`、0.17 新增 `resend`：**Codex 要再跑一次 `sampan mcp install`**，在那之前 Codex 會拒絕新的工具（`resend` 回「Codex 的 sampan 工具沒設成每次詢問（<路徑>）：跑 sampan mcp install」，其他工具照常），`sampan doctor` 會指出「Codex 的 sampan 工具表要更新」。`confirm = false` 或 `uninstall` 時只拿掉設成 `prompt` 的那幾段（使用者自己改成 `approve` 的不動）。改檔前先備份成 `config.toml.bak-sampan-<YYYYmmdd-HHMMSS>`，只動 sampan 的那幾段，其他每個位元組（含 CRLF、註解）原樣保留，檔案以 UTF-8 讀寫；改完驗證不是合法 TOML 就不寫。使用者在 Codex 的詢問裡選「always allow」時，Codex 會把它改成 `approve`：`sampan doctor` 會報出來，再跑 `sampan mcp install` 就改回 `prompt`。
- **只認會先問人的 client**：`confirm = true` 時這些會動作的工具只給 `claude-code`、`codex-mcp-client` 用，其他 client 回「這個 client 不會先問使用者；要用請在 config 設 [mcp] confirm = false」。`sampan mcp serve` 的直接上層行程還要是 `claude` 或 `codex`（啟動時查一次，查不到也算不是）：從 shell 把 JSON-RPC 灌進 `sampan mcp serve`、自稱 `claude-code` 會被拒絕，但只看名稱、可以假冒（見下方限制）。`codex exec` 在 approval policy 為 `never` 時不會問人，這些會動作的工具會被 Codex 拒絕（已實測），不會不問就執行。Codex 還要求那個工具在 Codex 實際使用的 `CODEX_HOME`（沒設就 `~/.codex`）與 sampan 設定的 Codex 家目錄兩邊都是 `approval_mode = "prompt"`，否則回「Codex 的 sampan 工具沒設成每次詢問（<路徑>）：跑 sampan mcp install」。
- **`sampan doctor`** 會檢查：「Codex 的 sampan 工具沒設成每次詢問（[mcp] confirm = true）：跑 sampan mcp install 補上」、「…還設著每次詢問（[mcp] confirm = false）：跑 sampan mcp install 拿掉」、「Codex config.toml 讀不了：…」。
- **agent 從 Bash 跑指令**：`confirm = true` 時，`sampan send`、`sampan send-batch`、`sampan new … --message`、`sampan dispatches cancel`、`sampan dispatches resend` 由 agent（不是終端機前的人）執行會被拒絕（結束碼 2）；要讓 agent 直接用指令，設 `[mcp] confirm = false`。
- **改 `[mcp] confirm` 之後**：Claude 在 MCP server 重啟時才讀到（新 session 或 `/mcp` 重新連線）；Codex 要再跑一次 `sampan mcp install`。

限制：
- 用 `--dangerously-bypass-approvals-and-sandbox` 開的 Codex 還會不會問，官方沒有說明，沒有驗證過，視為未確認。
- 這擋不住自己對 tmux pane 打字的 agent（`tmux send-keys`）。Claude Code 的 sandbox 可以擋，但 sampan 不替你設定。
- 上層行程檢查只看名稱：它擋得住單純把 JSON-RPC 灌進 `sampan mcp serve` 的 agent，但名稱可以假冒（例如 `exec -a claude`，或叫 claude 的連結），所以跟 `tmux send-keys`、改 `[mcp] confirm` 一樣，擋不住刻意繞過 sampan 的 agent。

## `sampan restart <名稱…>`

重開指定的 session，每筆結果記在 `actions.log`（標籤 `重開`）。分類：登記表裡執行中、`agent_status` 是 `idle`、也不在 sampan 自己所在的 pane 的 → 先 `sampan stop`（逾時 90 秒）再背景接回；已停止的 → 只接回；忙碌中的（`busy`／`working`／`waiting`，原因「忙」）、其他不是 idle 的（原因例如「沒有閒著（unknown）」）、retired、狀態不明、其他狀態、找不到的 → 略過，最後一行印「略過：名稱（原因）…」。接回用 `restore` 的不確認模式，不會主動把你帶進 session；agent 啟動時停在選單（信任目錄等）的，跟 `R` 一樣等選單出現、把問題交給你回答（終端機裡用編號問）；在 sampan 畫面裡選「進去自己操作」就會進到那個 session。可重開與可接回的都沒有時回傳 1；否則回傳 stop 與 restore 中最差的結束碼。


## `sampan rc <名稱…>`（0.21）

```
sampan rc <名稱…> | --all | --profile <p>   [--dry-run] [--yes]
```

只校正**執行中** Claude session 的 Remote Control 名稱，不重開、不重載 context（0.23 起 Remote Control 已連上的只打 `/rename`，見下方「啟動後的標準步驟與 RC 校正」）。名稱解析同 `restart`（名稱、id、唯一的 id 前綴）；`--all`（所有登記的 session）、`--profile <p>`（登記在 p 的）可與名稱併用取聯集，`--all` 加 `--profile` 取交集。分類：執行中、`agent_status` 為 `idle`、Claude、profile 有 `remoteControlAtStartup` → 校正；忙（`busy`／`working`／`waiting`，原因「忙」）、其他不是 idle、已停止（「已停止；下次接回會自動套用」）、retired、狀態不明、Codex（「Codex 沒有 Remote Control」）、profile 沒開 Remote Control、sampan 自己所在的 pane、找不到 → 略過，最後依原因分行列出名稱。校正的流程是 `steps.rc_rename`：與接回後的 RC 校正相同（只按文字加 Enter、Up、Enter、Esc；游標驗證在 `Disconnect this session` 才按 Enter；認不得畫面就按 Esc 並印原因），差別是它不等畫面上出現「/remote-control is active」（執行很久的 session 畫面上沒有那一行），而是直接從空的輸入框開始，輸入框有字或不是輸入框就什麼都不按。沒連上 Remote Control 的 session 打 `/remote-control` 會直接連線而不是開選單，sampan 會等選單跟上，沒跟上才再打一次。一次一個、依序、中間停 0.5 秒；每個動手前重新讀它的狀態（變忙就略過）。`--all`／`--profile` 先印計畫，在終端機問 `確定？(y/N)`，沒有終端機要 `--yes`；`--dry-run` 印出完整計畫、不按鍵。每則訊息記進 `actions.log`（標籤 `RC 校正`），失敗時最後 40 行畫面（每行最多 160 字）也記在那裡（只在本機檔，不印出）。結束碼：沒有失敗 0（略過不算失敗）、有失敗或被 Ctrl-C 中斷 1、找不到名稱或參數錯誤 2。agent 可以對別的 session 跑，不能對自己的 pane（略過）；不受 `[mcp] confirm` 管，也沒有 MCP 工具。每校正一個，手機 app 的 Remote Control 列表多一筆新的（舊的離線）。
## 啟動後的標準步驟與 RC 校正

接回（`restore`／`R`／Enter）、重開（`restart`／`S`）、`switch`、`move`、`adopt` 在 Claude 回到輸入框之後，如果該 profile 開了 Remote Control（`remoteControlAtStartup`），都會做一次 RC 校正：等 session 檔的 `bridgeSessionId` 有值（Remote Control 連上；讀不到檔或沒有這個欄位就退回等畫面出現 `/remote-control is active`），輸入框是空的就打 `/rename <別名，沒設就是名稱>`，成功條件是 session 檔的 `name` 變成別名（同名時看 `nameSince` 或 `updatedAt` 有動）且 `bridgeSessionId` 還在，或畫面出現 `Session renamed to: <別名>`，10 秒內沒確認就印 `改名沒確認`。這樣不斷開、不走選單、手機列表不多一筆。沒有 `bridgeSessionId` 時退回舊的做法：打 `/remote-control`，確認選單的游標停在 `Disconnect this session` 才按 Enter，再打 `/remote-control <別名，沒設就是名稱>`，手機 app 的 RC 列表會多一個新項目、舊的離線。每次啟動都做，不判斷名稱對不對。sampan 只按文字加 Enter、上、Enter、Esc 這幾種鍵；畫面不是預期的樣子就按 Esc，印 `RC 校正沒做：<原因>`，原動作與其他步驟不受影響、結束碼不變。`new` 不做（新對話直接帶對的名稱）；在 sampan 畫面自己那個 pane 原地接回（sampan 先結束）也做不了。畫面上單按 Enter 接回一個 session 會等接回與校正做完才進去：等待時印出 `… <名稱>：RC 校正中（最多約 20 秒）`，這段時間按的鍵會被丟掉（不會變成第二次接回）；校正沒做時訊息會附上「之後按 S 重開（或 `sampan restart <名稱>`）會再校正」。手動做法同樣是 `/remote-control` → `Disconnect this session` → `/remote-control <名稱>`。修一個現有 session 的名稱：先 `sampan alias` 設好，再 `sampan restart <名稱>`（agent 可從自己的 shell 對別的 session 跑，忙碌中的與自己的 pane 略過）。

## `sampan token set --host <主機> [--user 名稱]`、`sampan update --set-repo <網址>`（0.38.1）

私有更新來源用的兩個指令（做法與注意事項見[安裝](install.md#公司私有來源)）。**只有人能執行**：agent 呼叫（含 Claude 的 `!` 前綴）、查不到是誰在執行都被拒絕（結束碼 2）；這個檢查在讀設定檔之前就做，沒有設定檔的機器也一樣。

- `sampan token set`：token 從 stdin 讀（終端機會問、不顯示；不顯示不了就拒絕），不收參數；不可含空白、`@`、`:`、`/`。`--host` 必填，要等於更新來源的主機。寫 `~/.config/sampan/source-credential-<主機>`（600，內容 `username=<名稱>`、`password=<token>`；`--user` 預設 `sampan-bot`），並在全域 git 設定這個主機的 `credential.https://<主機>.helper`：一條空值、一條只回應 `get` 的 shell helper（`!f() { test "$1" = get && cat '<檔案絕對路徑>'; }; f`）。重跑會覆寫、不會越疊越多；git 寫入失敗時還原舊的 helper，憑證檔在最後才換掉。HOME 不是自己的、更新來源是預設 GitHub、`--host` 不符，都拒絕。不連網。
- `sampan update --set-repo <網址>`：把網址（驗證後的正規形式）寫進設定檔的 `[update] repo`，其餘位元組不動；沒有設定檔就拒絕並指向 `sampan init`。不更新、不查版本。
- `sampan update`（沒有 `--set-repo`）任何人都能跑；一律是 `uv tool install --reinstall git+<來源>@v<最新版>`（不先跑 `uv tool upgrade`），來源不是預設時會先印一行「更新來源：<主機>（環境變數 SAMPAN_REPO／設定檔的 [update] repo）」。連外的子程序（`git ls-remote`、`uv`）都不會停下來問帳密：不開終端機提示、不開 Git Credential Manager 視窗、不用 askpass 程式。
- `sampan doctor`：更新來源不是預設時多出：來源可連線（`git ls-remote`，跟版本那一行共用同一次查詢）、git 只問 sampan 的憑證檔（`git config --list -z` 依序算出這個主機實際會用的 helper，必須剛好是 sampan 設的那一個；憑證檔要在、600、兩行齊全）、安裝時的來源跟設定的不同、`SAMPAN_REPO` 跟設定檔不一致。輸出不含 token，也不含 git 自己的錯誤文字。
- `update-check.json` 現在記錄查到的是哪個來源，換來源後第一次會重查。

## `sampan alias <名稱> <別名>`、`sampan alias <名稱> --clear`

設或清別名（規則見 `registry.json` 的 `alias`）；畫面按 `L`。`[mcp] confirm` 開著時 agent 從 Bash 跑會被拒絕（結束碼 2）。

## `sampan migrate [--dry-run | --revert]`

把資料升到目前的格式：0.15 步驟：`registry.json` 到 3（補 `id`）、`folders.json` 到 2；0.17 步驟：`dispatches.json`（版本 1、2）搬進 `dispatches.db`，`dispatches.json` 換成空殼（見上）。平常不用手動跑：0.17 第一次執行任何指令就自動做。0.15 步驟：先把狀態資料夾裡存在的檔案複製到 `backup-0.15-<時間>/`（從不刪除；上次失敗重試時內容相同就沿用同一份）、寫新格式、重讀比對 session 數、名稱、對話 id、歸屬，不一致就從備份寫回並報錯。0.17 步驟在 `dispatches.lock` 下做，寫一份可以接著做的紀錄 `migrate-0.17.json`，原檔複製到 `backup-0.17-<時間>/`（從不刪除），建好資料庫後逐筆比對，期間 0.16 又改了 `dispatches.json` 就重來（最多 3 次），不一致就丟掉資料庫、原檔不動並報錯。兩個步驟都可重複跑，已是新格式時什麼都不做。`folders.json` 壞掉時原檔保留、附一行警告，登記表照樣升級。

- `--dry-run`：在複本上試做，印前後差異與會產生幾個 id，原檔不動（唯讀）。
- `--revert`：把派工寫回 0.16 讀得懂的 `dispatches.json`（版本 2；只寫還留著本文的，已清除的不在內；還在一起貼送或已被取走、正在處理的，寫成 `failed`，原因「降版時還在處理，請重送」，因為 0.16 找不到它們的回覆）、資料庫改名成 `dispatches.db.reverted-<時間>` 留著，並加上降版標記 `migrate-0.17.reverted`；登記表與資料夾維持 0.15 的格式，0.16 讀得懂。**降到 0.16 前先用 0.17 跑它**。降版之後，0.17 的送訊息、派工相關指令（`send`、`send-batch`、`new --message`、`dispatches`、`mcp serve`）會拒絕並說「已降回 0.16 格式；要再升級請跑 sampan migrate」（結束碼 2），其他指令照常；再升級就跑 `sampan migrate`（先移除標記再搬一次）。0.16 下一次寫入派工時，會照它自己的規則刪掉完成超過 7 天的（最多留 200 筆）。要降到 0.14（不在 0.17 的 `--revert` 範圍）：先降到 0.16，在 0.16 跑 `sampan migrate --revert` 再降。
- `sampan doctor` 顯示登記表、資料夾與派工的資料版本與最近一次備份；派工資料庫讀不了時報錯，登記表讀不了時警告。
- 0.17 的遷移失敗（結束碼 2）時只有派工相關的指令停用，其他指令照常；失敗時 `dispatches.json` 沒動。
- 升級後，還在跑舊版 `sampan mcp serve` 的 session 讀不懂新登記表與派工資料庫，它的 sampan 工具會失敗，直到該 session 重開；每個 session 重開一次（畫面按 `S`，或 `sampan restart`）。`sampan update`、畫面按 `U` 之後，以及 0.16 升上 0.17 後第一個印得出訊息的指令，都會印一次提醒：哪些 session 要重開、Codex 的 sampan 工具表要再跑 `sampan mcp install`。重開之前，它們用 sampan 送訊息會失敗；收件端會先用貼全文。

## `machine.toml` 與 `sampan machine`

`machine.toml` 在 `config.toml` 同一個資料夾：`id`（建立時產生）與 `name`（可改，預設是主機名稱去掉 `.local`）。`sampan machine` 印 id 與名稱；`sampan machine --name X` 改名（id 不變；`[mcp] confirm` 開著時 agent 執行會被拒絕）。id 寫進登記表與派工紀錄，MCP `list_sessions` 回傳 `machine`。跨機器引用寫成 `<機器 id>:<session id>`，目前只有這個格式的定義。

## `sampan switch`（批次）

`sampan switch <名稱…> <profile>`：最後一個字是 profile，前面是 session 名稱或 id（可多個）。`--folder <路徑>` 改成換該資料夾（含子資料夾）裡的全部，這時只給 profile。`--from <profile>` 只換目前在這個 profile 的，別人的跳過；`--dry-run` 只列計畫；`--yes` 多個一起換時不再問「開始？」；`--no-launch` 只搬已停止的（搬逐字稿、改登記表、不啟動，執行中的跳過）。跳過的情況：忙碌或等人、Codex、retired、worktree、sampan 自己所在的 pane、已經在目標 profile、不是 `--from` 指定的。結果用一張表列出每個 session（換了或跳過與原因）；對話 id 不變。`[mcp] confirm` 開著時，多個一起換（含 `--folder`、`--from`）由 agent 執行會被拒絕，`--dry-run` 不受限。
