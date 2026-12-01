# hub：自己的幾台機器之間互傳訊息（0.26）

sampan 管的是一台機器上的 session。hub 讓你**自己的另一台機器**上的 session 也能收到訊息、回覆，用法和本機一樣：`sampan send laptop/proj-a "…"`，或 agent 用 MCP 的 `send`、`dispatch_result`。

hub 是中繼站：每台機器主動連它（HTTPS 長輪詢），機器不用開任何連入的埠。**第一階段只處理同一個人的機器之間**；別人的訊息還不支援。

> hub 看得到訊息明文（它只是中繼站，不做端到端加密），送達確認後內容只留 14 天，沒送達的 7 天後過期。除了 hub 自己，每台機器的 `dispatches.db` 才有完整歷史。

## 組成

- **`sampan connect`**（每台機器一個常駐程式）：只用標準函式庫，每個請求都帶 `User-Agent: sampan-connect/<版本>`，不跟隨轉址（被代理的登入頁擋住時它會說）。
- **`sampan hub serve`**（只放在一台主機上）：獨立套件 `sampan[hub]`（驗證 token 需要 PyJWT 與 cryptography），只聽 `127.0.0.1`，對外請用 Tunnel 或反向代理。
- 認證：沿用你的 OIDC 身分提供者。每台機器一個 OAuth client（client credentials），hub 只收 RS256 的 token，檢查 issuer、audience（陣列裡要**包含**它）、`azp`、`exp`（`nbf` 有才檢查，許多身分提供者的 token 沒有它）；token 建議 15 分鐘。
- 訊息帶 **HMAC-SHA256 簽章**：你的每台機器共用一把「owner key」，由你**手動**放到每台機器，不經過 hub。所以即使 hub 被入侵，也偽造不出「來自你另一台機器」的訊息（它仍能讀、丟、延遲訊息）。

## 設定

**每台機器：**
1. 在第一台：`sampan connect keygen`。它建立 `~/.config/sampan/hub/owner.key`（權限 600）並印出一行；用你自己的方式（不要貼進對話、記憶或 hub）放到其他機器的同一個位置，權限 600。
2. 放 `~/.config/sampan/hub/credentials.toml`（權限 600，不然 sampan 拒絕用）：
   ```toml
   hub_url = "https://hub.example.com"
   token_url = "https://idp.example.com/realms/work/protocol/openid-connect/token"
   client_id = "sampan-laptop"
   client_secret = "…"
   # 選填：前面有 Cloudflare Access 時，這台機器的 service token
   access_client_id = "…"
   access_client_secret = "…"
   ```
   憑證不要放進環境變數或 launchd plist。
3. `sampan hub publish <session> [--as 別名]`：**預設沒有任何 session 被其他機器看見**，要明確發布。
4. `sampan connect`（前景；要常駐就交給 launchd 或 systemd）。`sampan connect status` 看這台機器的狀態與缺什麼。

**hub 主機：**
- 建一個專屬的 OS 使用者跑 hub（資料夾 0700），不要和你的 agent 同一個使用者；資料庫與備份排除（hub 資料夾不要進 Time Machine、同步或其他備份）。
- `sampan hub serve --listen 127.0.0.1:8787 --issuer <issuer> --audience <audience> --jwks-url <jwks> --client sampan-laptop --client sampan-desktop`：**`--client` 要列出允許連的 OAuth client（每台機器一個，可重複給）**，同一個身分提供者、同一個 audience 的其他 client 不能在這裡登記機器。`--dev` 只給開發，用測試 token，**前面接了代理或 Tunnel 就拒絕服務**（看到 `X-Forwarded-For`、`CF-Connecting-IP` 等 header 就回 401）。
- 新機器第一次連上是 **pending**，不會收發任何東西。那台機器的 `sampan connect` 會印一組驗證碼；在 hub 主機 `sampan hub machines` 看到同一組，比對相同才 `sampan hub approve <名稱> --code <碼>`（`--code` 一定要給，不給不核准）。
- 撤銷：`sampan hub revoke <名稱>` 在 hub 跑著時 1 秒內生效（不等 token 過期），並丟掉等它的訊息；也要停用它的 OAuth client 與 service token。`sampan hub audit` 看稽核紀錄（不含訊息內容）。

## 用法

- `sampan send laptop/proj-a "…"`：「機器/session」，機器名是 `sampan machine` 的名稱（hub 要求唯一，重複用 `sampan machine --name` 改）；session 可以用發布時的別名。agent 用 MCP `send` 同樣寫法，每則都照現有核准閘問使用者。
- `sampan hub peers`：其他機器與它們發布的 session 和忙閒。MCP `list_sessions` 帶 `remote: true` 也看得到。
- `dispatch_result` 多一個 `remote` 區塊：`outbox`（還沒送到 hub，hub 連不上時會一直留著）→ `at-hub` → `taken`（對方機器已收下）→ `sent`（已貼進對方的 session）→ `replied`；失敗有原因：對方機器拒收、hub 拒收、對方一直沒上線而過期。
- 對方那端：訊息像本機訊息一樣進該 session（門鈴、`inbox_take`、`reply`），來源標「機器/session」。
- 還不支援：`restore`、`profile`、`raw` 對遠端、遠端的 `resend`（請再送一則）、`send_batch` 的遠端目標（請用 `send` 逐一送）。

## 傳輸保證與限制

- **至少送達一次**：信封有唯一 id；沒被 hub 接受就在 outbox 重試（退避加抖動，最久 5 分鐘一次），hub 對同一個 id 的重送回同一個答案；對方以 id 去重，同一則不會做兩次。
- 過期：沒被取走的 7 天後過期（本文立刻刪）；取走後本文再留 14 天；中繼資料（誰傳給誰、時間、大小）留 90 天。
- 額度：單則 8,000 字、信箱預設 200 則／1 MB、每人每日上限；超過會回可讀的原因。等核准的機器最多 20 台。
- 文字限制：訊息裡不能有控制字元（只放行換行與 Tab：ESC、`\r`、零寬字元、雙向控制字元、U+2028／2029 一律拒收；CRLF 會先轉成換行）——ESC 可以提早結束貼上，讓後面的字被當成按鍵。寄件端、hub、收件端各檢查一次。`expires` 最多比 `created` 晚 7 天。
- hub 伺服器：一個請求（請求行、標頭、本文）總共最多 15 秒讀完，一個位元組一個位元組慢慢送也一樣會被切斷（長輪詢等信的時間不算）、同時最多 64 個連線（超過回 503）。機器名稱與寄件者的 session 名稱也不能含控制字元、零寬字元或換行（它們會被放在貼進 session 的第一行）。
- 版本協商：太舊的客戶端會被 hub 擋下並說要更新；簽章不能被降級（hub 說「不用簽」會被忽略）。
- 時鐘：兩邊差 5 分鐘以上 `doctor` 會提醒；超過 15 分鐘訊息會被拒。
- 沒有已讀回報：`replied` 才代表對方的 agent 回了話。

## 常駐、檢查與日常維運（0.29）

**讓 `sampan connect` 常駐**：`sampan connect install` 會先印出會寫的檔、內容與要跑的指令，在終端機問你才動手（`--print` 只印不做；`--yes` 跳過確認）。macOS 寫 `~/Library/LaunchAgents/…sampan-connect.plist`，Linux（含開了 systemd 的 WSL）寫 `~/.config/systemd/user/sampan-connect.service`；沒有 systemd 時它說明原因，什麼都不寫。檔案裡只有程式路徑、`PATH`／`LANG` 和指向這個 sampan 設定的兩個變數，**沒有任何憑證**；日誌檔 `connect.out.log`、`connect.err.log` 先建好（權限 600）。`sampan connect uninstall` 只移除服務檔，不動憑證、owner key、資料庫和日誌。LaunchAgent 要登入後才會跑；Linux 登出後要繼續跑需要 `loginctl enable-linger`（sampan 不替你做）。agent 不能替你裝（`[mcp] confirm` 開著時被拒；這是防呆，不是安全邊界：檔案裡沒有值得偷的東西，`sampan doctor` 看得出不是這個 sampan 寫的檔）。

**檢查**：`sampan doctor` 與 `sampan connect status`（只有這台機器用 hub 時才多出這些項目）檢查：憑證、owner key、`remote.db`、日誌的權限（檔 600、資料夾 700）、Time Machine 排除與雲端同步資料夾、`sampan connect` 有沒有在跑與服務是否是這個 sampan 裝的、hub 對這台的狀態（pending／revoked／不相容）、「hub 已 N 分鐘連不上」（10 分鐘警告、60 分鐘錯誤）、時鐘和 hub 差多少（5 分鐘警告、15 分鐘錯誤）。**做不到的檢查不會當成通過**：看得出「無法判斷」（讀不到、不適用）、「未偵測到」（路徑猜不到）、「未檢查」（沒做）。hub 主機上用 hub 的使用者跑 `sudo -u <hub 使用者> sampan hub status --host`：資料夾與檔案權限和擁有者、資料庫完整性、備份排除、各機器回報的時鐘偏差（多數機器同方向偏差超過 5 分鐘就提示 hub 的時鐘可疑）、等核准與看起來離線的機器、卡住的信封、最近 24 小時的異常事件、`/health` 只回 `ok` 與 `proto`（`--listen` 給 hub 的位址）。不是 hub 的使用者跑時它說「無法判斷」，不會假裝通過。

**稽核**：hub 把每件事寫進資料庫的 `audit` 表，同一行也 append 到資料庫旁的 `audit.log`（權限 600、超過 5 MB 換檔；表是權威、檔是副本）：機器註冊、核准、撤銷與重新登記、額度、版本被拒（`hello-refused`）、名稱被占（`name-taken`）、驗證失敗（`auth-failed`：每分鐘只寫第一次，其餘合併成一行「又 N 次」，因為驗證失敗時不知道是誰）、同一台機器的輪詢被另一條取代（`poll-superseded`：每台每 10 分鐘一行，可能是兩個來源，也可能是重連）。**不記訊息內容、token、secret**；撤銷的 `--reason` 這類文字會先遮掉憑證格式、去掉控制字元、限 200 字。`sampan hub audit [--since 2026-12-01] [--event machine-revoked] [--limit 100]`。客戶端的 `actions.log`（標籤 `hub`）也**不記訊息內容**（0.29 起，本機派工也是）：派工的日誌行只有長度和一個加了本機隨機鹽的短雜湊（`（12 字，#a1b2c3d4）`），用來事後分辨是不是同一則。

**撤銷、重新登記與離線**
- `sampan hub revoke <名稱> [--reason …]`：hub 在跑時，等待中的長輪詢 1 秒內結束，其他請求下一個就是 403（不等 token 過期）；等它的訊息和它寄出還沒被取走的都丟掉並告訴寄件端。重複撤銷不會再做什麼。撤銷後機器的名稱與機器 id 會改成墓碑值（`<名稱>~revoked~<雜湊>`，原值記在資料列的 `note`），所以名稱可以再用；名稱和機器 id 不能含 `~`。
- **同一台機器重新登記**：①`sampan hub revoke laptop`；②在身分提供者停用舊 OAuth client 與 service token、建新的；③把新 client 加進允許清單；④把新的 `credentials.toml`（權限 600）放到那台機器——**不用重啟 `sampan connect`**，它偵測到檔案變了就重新連；⑤它以同一個機器 id 重新登記成 pending，印出新的驗證碼，hub 管理者比對後 `sampan hub approve laptop --code …`（稽核寫 `machine-reregistered`）。**如果那台機器可能被盜，撤銷擋不住它仍持有的 owner key**，要另外換金鑰。
- 機器 **2 分鐘沒有任何請求**就「看起來離線」：`sampan hub machines`、`sampan hub peers`（以及 MCP `list_sessions` 的 `remote`）都會顯示；訊息照原本的規則排隊，最久 7 天。`dispatch_result` 在 hub 連不上時顯示「待送出」。
- 客戶端被撤銷、等核准或版本不相容時，不再每 15 秒敲一次 hub：各自退避（等核准 15→60 秒、版本不相容 5→30 分鐘、被撤銷 10→60 分鐘，各加 ±20% 抖動），日誌只在狀態改變時寫一行；`credentials.toml` 一改就立刻重試。

**允許清單與常駐的 hub**：`sampan hub serve --clients-file <檔>`：一行一個 OAuth client id（`#` 開頭是註解），檔案權限要 600，**改了就生效、不用重啟**；檔案讀不到時沿用上一份（不會變成全開）。可以和 `--client` 併用。`sampan hub install --print --user <hub 使用者> [--clients-file …]` 只印出一份 LaunchDaemon（不寫檔、不需要 root）；放進 `/Library/LaunchDaemons` 與 `launchctl bootstrap system …` 由有權限的人做。管理指令（`approve`、`revoke`、`audit`、`status --host`）直接開 hub 的資料庫，用 `sudo -u <hub 使用者> sampan hub …` 執行；**sudoers 不要設 `NOPASSWD`**，否則同一帳號底下的 agent 也能執行。

**掛掉了怎麼辦**（症狀 → 先看 → 恢復）
| 掛的是 | 症狀 | 恢復順序 |
|---|---|---|
| hub 程式 | 各機器 `doctor`：「hub 已 N 分鐘連不上」；`dispatch_result` 停在「待送出」；`/health` 沒回應 | 重啟 hub（服務自己會重啟）；訊息都還在客戶端的待送出，恢復後自動送、不重複 |
| 反向代理／Tunnel | 同上，但 hub 主機本機的 `/health` 正常 | 先恢復代理，再看各機器；不用動 hub |
| 身分提供者 | 客戶端「拿不到 token」或 401；已拿到 token 的最多撐 15 分鐘 | 恢復身分提供者；hub 的公鑰快取最多沿用 24 小時 |
| hub 主機（斷電、重開機） | 全部機器連不上；FileVault 要有人解鎖 | 解鎖後 LaunchDaemon 自己起來；計畫性重開機用 `fdesetup authrestart`；過期的訊息不補發 |
| 這台機器的 `sampan connect` | `sampan doctor`：沒有在執行／服務沒載入 | `sampan connect install` 重新載入，看 `connect.err.log` |
