# 上下級（owner／parent／root）與通知

0.36 新增欄位與顯示；**0.37 加上總開關和兩個 agent 工具：`stop_child`、`restore_child`**。總開關關著（預設）時沒有任何工具會動作，也不會為它寫任何檔案；`list_sessions`、`status`、畫面和 0.36 一樣。有差別、而且不論開關都生效的：`doctor` 的字句、`tree show`（會標出還沒確認的上級；`--json` 多 `confirmed_at`、`pending` 兩個鍵）、`tree root`（多一行 `never_stop` 提示）、下面的 person-only 指令，以及大對話接回要帶 `context_k`。打開後，agent 可以依下面的規則停掉、接回**自己的直屬下級**，不用每次問使用者；其他事仍然只有人能做。

English: [docs/en/tree.md](en/tree.md)

## 名詞

- **owner**：這個 session 替誰工作（一個名稱，英數、`_`、`-`，1 到 32 字）。
- **parent**：開這個 session、或替它負責的 session（用登記表的 `id` 記，所以改名、`/clear`、`save` 都不會掉）。
- **root**：最上層的 session，`[tree] root` 指定它的 id。root 沒有 parent。

## 設定檔

```toml
[tree]
mode = "multi"       # "single"：一個人用，沒有 owner 的 session 都算同一人；"multi"：多人
# owner = "alice"    # single 模式：沒有個別設定的 session 的 owner
root = ""            # root session 的 id；sampan tree root 會印出建議值

[limits.owners]      # multi 模式：profile 對應的 owner（既有設定，沒有改）
alice = ["work-a"]   # owner = 它的 profile 清單
bob = ["work-b"]

[notify.alice]
command = ["/path/to/notify-script", "--to", "alice"]   # argv 清單，不經 shell；第一個元素要是絕對路徑
timeout_s = 20                                           # 1 到 120，預設 20

[notify.bob]
command = ["/path/to/notify-script", "--to", "bob"]
```

0.37 給工具用的鍵，都可以不寫：

```toml
[tree]
enabled = false        # 總開關；還要有 `sampan tree enable` 寫的蓋章才算開
never_stop = ["<id>"]  # 任何 agent 都不能停的 session id（root、上級、指揮其他 session 的 session…）；要開啟就不能是空的
y10_checked = false    # 你讀過下面「y10_checked 要你確認什麼」並同意；沒有的話 enable 會拒絕
soft_ctx = 250000      # 超過就不能由 agent 接回（要人決定）
hard_ctx = 400000      # 超過就完全不能由 agent 接回
idle_min = 30          # 下級要閒置這麼久才能被停
regrace_min = 30       # 剛接回的下級這段時間內不停
cooldown_min = 30      # 剛被停的下級這段時間內不接回
root_rate = 12         # root 每小時 stop_child + restore_child 的次數
parent_rate = 6        # 其他上級每小時的次數
floor_per_owner = 3    # 這版會讀但沒有作用（接回的數量檢查用 [limits] reserve_per_owner）
```

`owner_priority`、`rc_checked` 這版會讀但沒有作用。`cross_owner_stop = true` 會讓 `tree enable` 不通過、讓既有的蓋章失效（跨 owner 的停止要到之後的版本）。`codex_restore` 會讀、要搭配 `y10_checked = true`，但沒有實際效果：agent 不能停 Codex session，所以不會有 agent 寫的 Codex 停止紀錄，`restore_child` 也直接拒絕 Codex。值不對會用預設值，`sampan doctor` 會說。

## 總開關

`sampan tree enable`（人在終端機執行）會檢查：`[mcp] confirm` 是 true；root／owner 和 `never_stop` 有設且存在；每個 session 都有 owner（multi）；各 owner 的通知 7 天內 `notify test` 過；`y10_checked` 是 true；沒有比安裝時間更舊的 sampan 行程（升版後要重開 session）。它會請你逐一確認所有還沒確認的上級：session 開新 session 時記下的、以及 0.36 留下或以前手動設的（沒確認的不給任何權限；從 0.36 升上來，既有的上級要在這裡確認一次；也可以隨時用 `sampan tree confirm <session>` 或 `sampan tree parent <session> <上級>` 確認一個），然後在 `tree.json` 寫一個**開啟蓋章**，綁定版本、root、mode、owner、`[mcp] confirm`、`y10_checked` 和 `never_stop`。要 `[tree] enabled = true` **而且**蓋章有效，工具才會動；上面任何一項改了（包括 sampan 升版）蓋章就失效，工具拒絕，直到重新 `tree enable`。`sampan tree disable` 清掉蓋章。`sampan tree prune [--dry-run] [--runtime]` 清掉已不存在的 session 的紀錄（`--runtime` 連停止標記和事件也清）。

## y10_checked 要你確認什麼

這個鍵名沿用 0.36。`tree enable` 要你讀完這一段、自己把它設成 `true` 才會通過，蓋章也綁著它的值。下面是 sampan 目前檢查不到的事，來自一次小規模實測（Claude Code 2.1.332、Codex 0.172.0），不是保證，別的版本可能不同：

**接回**（`restore_child`）：session 會重新讀完整段對話，花額度和時間（所以有 `soft_ctx`／`hard_ctx`）。有開 Remote Control 的 session，實測時接回後手機上是同一個工作階段（同名、歷史都在），sampan 會重設名稱，之後用 `sampan status` 看一下。這個版本 agent 不接回 Codex session：實測 Codex 接回後曾停在更新詢問之類的畫面，sampan 當時回報已接回。

**停止**（`stop_child`）：
- 「沒有人接在上面」只看 tmux attach，看不出有沒有人正透過 Remote Control 在用。停掉時，手機端那個工作階段會顯示已封存、不能打字，實測接回後同一個會回來；手機端還沒送出的字會怎樣沒有測。
- 用 `/loop` 排了預約的 session，Claude 在退出時會問「Background work is running」要不要停掉它們。0.37.1 起 sampan 在畫面上認得出這個問題時替你選 Stay（什麼都不丟），這次停止失敗並說明原因，預約還在；認不出來時（畫面改版、任務很多把問題撐得很高、窗格很窄），只要問題的標題還在畫面最下面 30 個非空行裡、輸入框也不在，或者畫面根本讀不到：還沒送 `/exit` 時，sampan 不送 `/exit`，這次停止失敗並說明；已經送了 `/exit` 之後，sampan 不按任何鍵、繼續等（畫面可能恢復，Claude 也可能自己結束），等到時限還沒結束就算「逾時」失敗：最後一次看的時候畫面還是讀不到、或只看得到標題，原因會寫明已送 `/exit` 和看到了什麼；最後一次看到的是乾淨的畫面，就是一般的「N 秒內沒結束」。兩種情況都不送 SIGTERM：`--force` 只在送之前最後看一次、畫面讀得到、看不到問題、也看不到「標題在而輸入框已消失」時才送。被這樣擋住時，脫身的方法：進去自己回答那個問題；或等那段文字被新的輸出捲出最下面 30 行；`retire` 可以加 `--no-stop` 只標記。要停這個 session，請先取消預約，或自己進去回答那個問題。如果你自己選「停掉並退出」，預約沒了，接回也不會回來，停止期間錯過的觸發點也不會補跑；如果選「移到背景並退出」，對話會分出另一份（新的對話 id）在背景繼續跑，原本那份在 sampan 裡顯示已停止。sampan 看不出一個閒著的 session 有沒有這種預約，只能靠 `idle_min` 的閒置時間當代理：預約間隔比 `idle_min` 長的 session 會被當成閒置，而被停的那一次就會碰到上面的問題。其他種類的預約（例如動態的 `/loop`）沒有測過。在跑背景 shell 工作（例如 Monitor）的 session，測試中 Claude 回報忙碌，所以 sampan 不送停止。

設成 `true` 表示你了解這些限制，同意 agent 在上面的規則內停止、接回自己的下級。

## 工具

兩個都給 agent session 用（agent 啟動的 MCP server），呼叫者要是登記過的 session，每次都重新查。它們不是「會動作」的工具，不會每次問使用者，所以下面的規則是唯一的關卡。每次呼叫都算進每小時次數（被拒的也算）；只因為忙或滿而拒絕的不算。

- `stop_child(session)`：停呼叫者的**直屬下級**（上級由人設定或確認過）、同一個 owner、不在 `never_stop`、閒置超過 `idle_min`、沒有未完成的派工、底下沒有還在跑的、沒有人接在上面、不是 Codex。會寫一筆紀錄（派工，`dispatch_result` 看得到），由另一個背景程序用一般的 stop 去停；停之前會再檢查一次所有規則，輸入框有字不會清掉。結束時通知呼叫者。
- `restore_child(session)`：接回呼叫者**自己用 `stop_child` 停的**下級，要停了之後沒人動過（人去啟動它就算動過）、profile 有額度、對話沒超過 `soft_ctx`、過了 `cooldown_min`、機器上還有位置。這個工具的數量上限一律當成擋住（不管 `[limits] count_mode`），不能越過；滿的時候回答會列出你現在可以停的下級。只接回，不送訊息。

## 0.37 其他變動

以下不論 `[tree] enabled` 都生效：

- agent 在 shell 裡執行 stop、retire、restore、restart、switch、move、forget、rename、activate、`profile forget`、`send --restore|--raw`、`dispatches resend` 會被拒絕（只有人在終端機能做）。ps 查不出是誰在呼叫時這些也會被擋（人可以到一般終端機再試）。
- agent 用 `send restore` 接回超過 `soft_ctx` 的對話要帶 `context_k`（它看過的千 tokens 數）；超過 `hard_ctx` 只有人能接回。
- `tools/list` 多了 `stop_child`、`restore_child`（總開關關著時它們會拒絕）。
- 人重送 agent 的接回派工，若對話超過 `hard_ctx`，會被告知先 `sampan restore`。
- 純畫面列的 `sampan rename` 只有人能做。
- `send_batch` 同一個 session 帶兩個不同的 `context_k` 會被拒絕。


## 有效 owner

一個 session 的 owner 依序是：

1. `tree.json` 裡用 `sampan tree owner` 明確設定的；
2. `single` 模式下 `[tree] owner`；
3. 它的 profile 在 `[limits.owners]` 對應的 owner；
4. 都沒有就是空的。

兩個 session 算「同一個 owner」（`same_owner`）要兩邊名稱相同；**空的 owner 只在 `single` 模式視為同一人**（一個人的機器），`multi` 模式下空的不算同一人。

明確 owner 這版只用於顯示：session 的上限與保底仍用 profile 對應的 owner。

## 指令

| 指令 | 作用 |
|---|---|
| `sampan tree show [session] [--json]` | 看 owner（與來源）、上級；只讀 |
| `sampan tree root [session]` | 看 `[tree] root`，或建議哪個 session 當 root；只讀 |
| `sampan tree parent <session> <parent｜--none>` | 設或清除上級 |
| `sampan tree owner <session> <owner>` | 設明確 owner |
| `sampan notify test <owner>` | 經 `[notify.<owner>]` 送一個確認碼，要你在終端機輸入才算通過 |
| `sampan notify list` | 各 owner 的指令與最後通過時間（超過 7 天標為過期） |

`tree parent`、`tree owner`、`notify test` 只有你自己在一般終端機能用，會問你確認；agent、背景指令不行，**在 Claude 的 `!` 裡跑不行，請在一般終端機執行**。上級必須和下級同一個 owner（或上級是 root），不能形成循環，root 不能有上級；不同 owner 之間的設定這版一律不開放；`tree owner` 若會讓這個 session 和它現有的上級或下級變成不同 owner（上級是 root 的除外）也會拒絕，先用 `tree parent --none` 解開。`tree.json` 是較新版本寫的時候，`tree show` 會提示「只讀、不能改，請升級 sampan」（`status`、`list_sessions` 在寫了 `[tree]` 時也會提示）。

`new_session`（MCP）在呼叫者已知、新 session 已登記（Claude 立刻，Codex 等到有對話）、而且同一 owner（或呼叫者是 root）時，會把呼叫者記成新 session 的 parent；沒有寫 `[tree]` 時，成功的回傳和 0.34.3 相同；記不下來時，只有寫了 `[tree]` 才會在回傳的 `note` 附上「上級關係沒記下來：…」，而它回錯誤（停在提示等 ToolError 路徑）時，記不下來的原因一律附在錯誤訊息後面。

有明確寫 `[tree]` 時，`sampan status`、資訊卡、MCP `list_sessions` 才多出 owner 與上級；沒寫時完全不變。

## 通知設定

`[notify.<owner>]` 的 `command` 是 argv 清單，**不經 shell**。sampan 執行它時：

- 訊息從 **stdin** 進；
- 環境變數只有這四個（不繼承其他）：`PATH`（`/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin`）、`HOME`、`LANG`（沒有就 `C.UTF-8`）、`SAMPAN_NOTIFY_OWNER`（這個 owner 的名稱）；
- 在自己的 process group 裡跑，逾時時整組被結束；
- 它印出的東西**不會被保存也不會顯示**，只看結束碼與輸出的位元組數。

**通知腳本必須等訊息送完才結束；結束後 sampan 會終止整個行程群組**（留在背景的子行程會被殺掉，不要把送出的動作丟到背景）。

**通知腳本必須把 stdin 當資料，不可拿去組 shell 指令**（不要 `eval`、`sh -c "… $(cat)"`、反引號之類）。訊息內容可能含不受信任的文字。

`notify test` 只證明通知通道送得出去、有人在終端機回應，**不證明收件人是誰**。通過紀錄（`state/notify.json`）只雜湊指令的 argv，腳本檔案內容改了偵測不到。

## 降版安全

先 `sampan tree disable`（它也會把還沒結束的 `stop_child`／`restore_child` 紀錄標成失敗，舊版就不會把它們當成信處理）。舊版（0.34.3 及更早）完全不讀 `tree.json`、`notify.json`、`[tree]`、`[notify]`，降版不會壞任何東西；升回來資料還在。

## 疑難排解

- **doctor 會報什麼**：沒寫 `[tree]` 的機器，`sampan doctor` 只在 `tree.json` 讀不出或有循環時報，其他和 0.34.3 相同；寫了 `[tree]` 才會做完整檢查（孤兒項目、上級鏈、owner 不一致、操作紀錄比對等）。
- **`tree.json` 壞掉**（讀不出、不是 JSON）：`list`、`status` 會當成沒有設定，`tree` 指令與 `doctor` 會說讀不出；寫入一律拒絕，壞檔不會被覆寫。不要手改。從 `state/history/` 的 `tree-*.json`（每次寫入前的備份，留最近 20 份）挑最近一份好的複製回 `state/tree.json`，或刪掉重設（會失去上下級設定）。由更新版本寫的檔（`version` 較大）可以讀、不能寫。
- **清除明確 owner**：這版沒有指令；先備份 `tree.json`，手動刪掉那個 session 的項目（或項目裡的 `owner`）。
- **孤兒項目**：session 被 `sampan forget` 或換了 id，`tree.json` 裡的項目就沒有對應的 session，`doctor` 會列出；這版不自動清，要清也是手動編輯 `tree.json`（先備份）。上級指向不存在的 session 時，`sampan tree parent <session> --none` 可清掉。
- **`notify.json` 壞了**：`notify test` 不會覆蓋它（會漏掉其他 owner 的紀錄），並說「notify.json 壞了：…；移走它再重新 notify test」；`doctor` 在有 `[notify.*]` 時也會報 fail。把 `state/notify.json` 移走，再對每個 owner 重新 `notify test`。
- **`notify test` 沒通過**：指令的結束碼非 0、逾時、或確認碼沒在 10 分鐘內（最多 3 次）輸對。通知腳本的輸出不顯示，要排查請自己手動跑腳本。

## 已知限制

1. 沒有總開關，agent 沒有新能力；欄位只用來顯示與預備。
2. 防呆不是安全邊界：同一系統帳號下能跑 Bash 的 agent，可以直接改 `tree.json`；任何脫離 agent 行程樹的背景行程（tmux、launchd、雙重 fork／nohup，再加 `script` 之類取得 tty）都會被判成在終端機，因此能執行只認人的指令；`doctor` 只抓得到照正常路徑改錯的設定，抓不到刻意偽造的；`actions.log` 會輪替，寫不進去也不影響動作。
3. 終端機分不出是這台機器上的哪個人；同一 owner 內的設定，身分驗證做好前接受終端機上任何人；不同 owner 之間的設定一律不開放（例外：掛到 root）。
4. 明確 owner 這版只用於顯示，上限與保底仍用 profile 對應的 owner（`[limits.owners]`）。
5. `new_session` 只在新 session 已登記且與呼叫者同一 owner（或呼叫者是 root）時記 parent；認不出呼叫者時不記。
6. `notify test` 不證明收件人是誰；通過紀錄不偵測腳本內容的改變。
7. 若有人在 root 的 tmux 裡開了 agent 冒充 root，`new_session` 會以 root 身分寫入跨 owner 的 parent（掛 root 的例外）；這是防呆，不是安全邊界。
8. 開啟蓋章是防誤操作，不是安全邊界：每次使用都會檢查，但同一個系統帳號下能跑 Bash 的 agent 可以偽造 `tree.json`（蓋章裡的 `by` 是自己填的）。
9. 0.37 的 agent 不能停或接回 Codex session。
10. 背景 helper 中途死掉時，紀錄會失敗並寫「結果不明」；再試之前先看一下那個 session。
11. 已在跑的 session 的 MCP server 只在啟動時讀 `config.toml`：改了 `[tree]` 之後，請跑 `sampan tree disable`（立刻生效）並重開 session。
12. 空輸入框檢查到 `stop_child` 送出 `/exit` 之間的瞬間，如果有人在那個下級的輸入框打字，那段字會被清掉。
13. 「剛接回」的保護（`regrace_min`）從呼叫 `restore_child` 時算起；背景 helper 完成接回時會再從完成時算一次。
