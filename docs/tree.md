# 上下級（owner／parent／root）與通知

0.36 新增。**這版只有欄位與顯示，沒有總開關，agent 沒有任何新能力**：sampan 不會因為 owner 或 parent 停止、啟動、接回或限制任何 session。這些欄位是給畫面顯示、也是為之後的版本預備。沒寫 `[tree]`、`[notify]` 的機器，`list_sessions`、`status`、畫面、健康時的 `doctor`，以及 `new_session` 成功時的回傳，都和 0.34.3 相同；例外是登出時的提醒文字（最後那句不再寫版號）、`--help` 多了 `tree`／`notify`，以及 `new_session` 回錯誤時會附上上級沒記下來的原因。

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

`[tree]` 其他的鍵（上限、冷卻等）這版會讀、會保留，但**沒有作用**；值不對會用預設值，`sampan doctor` 會說。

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

舊版（0.34.3 及更早）完全不讀 `tree.json`、`notify.json`、`[tree]`、`[notify]`，降版不會壞任何東西；升回來資料還在。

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
