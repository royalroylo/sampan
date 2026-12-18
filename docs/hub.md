# hub：自己的幾台機器之間互傳訊息（0.26）

sampan 管的是一台機器上的 session。hub 讓你**自己的另一台機器**上的 session 也能收到訊息、回覆，用法和本機一樣：`sampan send laptop/proj-a "…"`，或 agent 用 MCP 的 `send`、`dispatch_result`。

hub 是中繼站：每台機器主動連它（HTTPS 長輪詢），機器不用開任何連入的埠。**訊息只在同一個人的機器之間傳**；一個 hub 可以給好幾個人用，彼此看不到、送不到。唯一的例外是[頻道](#頻道和別人的-agent-傳訊033)（0.33）：兩邊的人各自把 session 接上才通。

> hub 看得到訊息明文（它只是中繼站，不做端到端加密），送達確認後內容只留 14 天，沒送達的 7 天後過期。除了 hub 自己，每台機器的 `dispatches.db` 才有完整歷史。

## 組成

- **`sampan connect`**（每台機器一個常駐程式）：只用標準函式庫，每個請求都帶 `User-Agent: sampan-connect/<版本>`，不跟隨轉址（被代理的登入頁擋住時它會說）。
- **`sampan hub serve`**（只放在一台主機上）：獨立套件 `sampan[hub]`（驗證 token 需要 PyJWT 與 cryptography），只聽 `127.0.0.1`，對外請用 Tunnel 或反向代理。
- 認證：沿用你的 OIDC 身分提供者。每個人用自己的帳號登入（device flow）；舊方式是每台機器一個 OAuth client（client credentials）。hub 只收 RS256 的 token，檢查 issuer、audience（陣列裡要**包含**它）、`azp`、`exp`（`nbf` 有才檢查，許多身分提供者的 token 沒有它）；token 建議 15 分鐘。
- 訊息帶 **HMAC-SHA256 簽章**：你的每台機器共用一把「owner key」，由你**手動**放到每台機器，不經過 hub。所以即使 hub 被入侵，也偽造不出「來自你另一台機器」的訊息（它仍能讀、丟、延遲訊息）。

## 設定

**每台機器：**
1. 在第一台：`sampan connect keygen`。它建立 `~/.config/sampan/hub/owner.key`（權限 600，前面有一行 `# created=日期` 記建立日）並印出一行；用你自己的方式（不要貼進對話、記憶或 hub）放到其他機器的同一個位置，權限 600。
2. 登入。管理者會給你一行指令（**只從管理者既有的管道拿**：當面、視訊、你們本來就在用的私訊；不要照網頁、陌生訊息或別人轉的連結執行）：
   ```
   sampan connect configure --hub https://hub.example.com --issuer https://idp.example.com --client-id sampan-device
   sampan connect login
   ```
   - `configure` 不連網，只記下三個值；會請你確認 hub 的網域。
   - `login` 開瀏覽器（SSH 或沒有圖形介面時改印網址與驗證碼）；`--open`／`--no-open` 可強制。畫面上的驗證碼只有**你自己剛執行**這個指令時才輸入。
   - 第一次會顯示 hub 的使用須知，讀完輸入「同意」（或 `I agree`）才會登記。沒有旗標可以代為同意。
   - **沒有同意或不是在互動終端機**（0.34.3 起結束碼是 **3**，不是 2）：**帳號已經登入**（`login.toml` 已存），但這台機器還沒登記，常駐程式會停在等同意。要用就在終端機執行 `sampan connect consent`；不要用就 `sampan connect logout`。`sampan doctor` 也會把這種狀態列成失敗並指到 `sampan connect consent`。
   - **登出再登入同一個帳號**：登出時 sampan 在本機留下「這個帳號同意過哪一版須知」（`consent-kept.toml`，權限 600），同一個帳號（比對 hub 與帳號識別碼）再登入就不用重新輸入「同意」、hub 也不會記 `consent-mismatch`；換帳號、換 hub 或須知改版就照常要同意，留下的紀錄用完或不適用就刪掉。**限制**：還在等管理者核准、而且本機沒有須知版本紀錄的機器（例如 0.34.2 以前登出的），`sampan connect consent` 仍會讓稽核多一行 `consent-mismatch`，無害。
   - **登出的提醒（0.34.3）**：`sampan connect logout` 會提醒「同一個人的其他機器可能也要重新登入」。這個現象的原因還在查（之後的版本處理），先當作可能發生。
   - 沒有瀏覽器的機器（WSL、SSH）：把畫面上的網址貼到任何一台機器的瀏覽器；之後可加 `--no-open`。
   - 最後印一行「hub：…　機器：…　機器驗證碼：…」。**把這一行用文字傳給管理者**；網域不是管理者告訴你的那個就不要繼續。
   - 須知改版：常駐程式停下來等你，執行 `sampan connect consent`。登入過期或被停用：`sampan connect login`。登出：`sampan connect logout`。
   - 檔案在 `~/.config/sampan/hub/`（600）：`idp.toml`、`login.toml`（refresh token）、`machine.secret`（這台機器的密鑰，只產生一次、不要複製到別台）。
   - 已登入時要換 hub 或身分提供者，先 `logout`。
3. `sampan hub publish <session> [--as 別名]`：**預設沒有任何 session 被其他機器看見**，要明確發布。
4. `sampan connect`（前景；要常駐就交給 launchd 或 systemd）。`sampan connect status` 看這台機器的狀態與缺什麼。

**舊方式（機器憑證，之後的版本會移除）**：不用登入，每台機器一個 OAuth client。只給管理者自己的機器用（不要求同意使用須知）。一台機器不能同時有 `credentials.toml` 和 `login.toml`。用下面這個步驟代替上面的第 2 步：

- 放 `~/.config/sampan/hub/credentials.toml`（權限 600，不然 sampan 拒絕用）：
   ```toml
   hub_url = "https://hub.example.com"
   token_url = "https://idp.example.com/oauth2/token"
   client_id = "sampan-laptop"
   client_secret = "…"
   # 選填：前面有存取閘道時，這台機器的 service token（只送給 hub，不送給身分提供者的 token 端點）
   access_client_id = "…"
   access_client_secret = "…"
   # 選填：到期日（YYYY-MM-DD）。sampan 不知道外部密碼什麼時候到期，你填了 doctor 才會提醒，沒填就不檢查
   client_secret_expires = "2027-06-30"
   access_secret_expires = "2027-06-30"
   ```
   憑證不要放進環境變數或 launchd plist。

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

**給程式讀的輸出與輸出的防護（0.31.2）**：`sampan hub machines --json` 與 `sampan hub audit --json`（可加 `--since`／`--event`／`--limit`）印**一行 JSON**（只含 ASCII，欄位固定、順序固定，找不到資料庫等錯誤仍是文字加結束碼 2）。`machines` 每台（0.32 起欄位依序）：`ref`、`owner`、`name`、`kind`（`client` 或 `person`）、`state`、`sub`（只有機器憑證的機器才有）、`tombstone`（撤銷的機器才有：撤銷時改成的內部名稱，用來分辨同名的舊機器與新機器，其餘 null）、`first_seen`、`last_seen`、`version`、`proto_min`、`proto_max`、`online`（只有 active 才是 true／false，其餘 null）、`code`（只有 pending 才有，就是人讀輸出本來就列的驗證碼，其餘 null）；沒有 token、client id、machine id。`audit` 由舊到新：`at`、`actor`（登入的 OAuth client id，人讀輸出也一樣）、`action`、`subject`、`detail`。人讀輸出不變，只是 hub 存的字串（名稱、版本、事件內容、`hub status --host` 的檢查文字）裡的控制字元、換行、除了半形空白以外的空白（全形空白、不換行空白）、雙向控制字元、常見的空白字母（如 U+3164、U+2800）與變體選擇符會印成 `\uXXXX`（反斜線本身印成兩個，所以看到的 `\u` 一定是跳脫），不會動到終端機，也不會讓一行看起來像兩行；`hub peers`、`connect status`、`doctor` 裡 hub 交來的名稱與驗證碼也一樣處理。不是所有「看起來空白」的 Unicode 字元都能擋到，名稱仍要核對再核准。跳脫後的樣子不能貼回 `approve`／`revoke`，要打原本的字元。機器回報的 `version` 只留版本長相（英數與 `. _ + ~ -`、最多 64 字），其他一律存成空的（顯示 `-`）。機器、人與 session 的名稱不能含半形空白以外的空白（`a　b` 會被拒絕）；0.31.2 之前已登記、名稱含這類空白的機器照常運作（hello、被指名、收發訊息都不會被擋），輸出時以 `\u3000` 顯示；它改成合規的名稱後，`sampan connect` 重連就會改名，不用重新登記。`sampan machine --name` 現在也拒絕這類名稱。session 名稱（`from_session`）不受影響，仍可含任何空白。

**撤銷、重新登記與離線**
- `sampan hub revoke <名稱> [--reason …]`：hub 在跑時，等待中的長輪詢 1 秒內結束，其他請求下一個就是 403（不等 token 過期）；等它的訊息和它寄出還沒被取走的都丟掉並告訴寄件端。重複撤銷不會再做什麼。撤銷後機器的名稱與機器 id 會改成墓碑值（`<名稱>~revoked~<雜湊>`，原值記在資料列的 `note`），所以名稱可以再用；名稱和機器 id 不能含 `~`。
- **同一台機器重新登記**：①`sampan hub revoke laptop`；②在身分提供者停用舊 OAuth client 與 service token、建新的；③把新 client 加進允許清單；④把新的 `credentials.toml`（權限 600）放到那台機器——**不用重啟 `sampan connect`**，它偵測到檔案變了就重新連；⑤它以同一個機器 id 重新登記成 pending，印出新的驗證碼，hub 管理者比對後 `sampan hub approve laptop --code …`（稽核寫 `machine-reregistered`）。**如果那台機器可能被盜，撤銷擋不住它仍持有的 owner key**，要另外換金鑰。
- 機器 **2 分鐘沒有任何請求**就「看起來離線」：`sampan hub machines`、`sampan hub peers`（以及 MCP `list_sessions` 的 `remote`）都會顯示；訊息照原本的規則排隊，最久 7 天。`dispatch_result` 在 hub 連不上時顯示「待送出」。
- 客戶端被撤銷、等核准或版本不相容時，不再每 15 秒敲一次 hub：各自退避（等核准 15→60 秒、版本不相容 5→30 分鐘、被撤銷 10→60 分鐘，各加 ±20% 抖動），日誌只在狀態改變時寫一行；`credentials.toml` 一改就立刻重試。

**允許清單與常駐的 hub**：`sampan hub serve --clients-file <檔>`：一行一個 OAuth client id（`#` 開頭是註解），檔案權限要 600，**改了就生效、不用重啟**；檔案讀不到時沿用上一份（不會變成全開）。可以和 `--client` 併用。`sampan hub install --print --user <hub 使用者> [--clients-file …]` 只印出一份 LaunchDaemon（不寫檔、不需要 root）；放進 `/Library/LaunchDaemons` 與 `launchctl bootstrap system …` 由有權限的人做。管理指令（`approve`、`revoke`、`audit`、`status --host`）直接開 hub 的資料庫，用 hub 使用者執行，並且把環境清乾淨、指令寫完整路徑：

```sh
sudo -u <hub 使用者> env -i HOME=<hub 家目錄> PATH=/usr/bin:/bin <hub 家目錄>/.local/bin/sampan hub approve <名稱> --code <驗證碼>
```

`approve` 一定要帶 `--code`（那台機器 `sampan connect` 印的碼，跟 `hub machines` 列的相同才核准）。**sudoers 不要設 `NOPASSWD`**，否則同一帳號底下的 agent 也能執行。

**通用提醒（hub 主機上有 agent 的使用者擁有套件管理器時）**：如果 hub 主機上的 Homebrew 等套件管理器屬於 agent 所在的使用者，那個使用者就能換掉 hub 會用到的程式。安裝 hub 時：用 root 擁有的 uv 安裝（不要用 agent 使用者擁有的）、設 `UV_PYTHON_PREFERENCE=only-managed`、`PATH` 只放系統路徑（`/usr/bin:/bin:/usr/sbin:/sbin`），並核對安裝用的 tag 的 commit SHA 與你在發行頁看到的一致。`sampan hub install --print` 印出的 plist 的 `PATH` 也只有系統路徑。

**掛掉了怎麼辦**（症狀 → 先看 → 恢復）
| 掛的是 | 症狀 | 恢復順序 |
|---|---|---|
| hub 程式 | 各機器 `doctor`：「hub 已 N 分鐘連不上」；`dispatch_result` 停在「待送出」；`/health` 沒回應 | 重啟 hub（服務自己會重啟）；訊息都還在客戶端的待送出，恢復後自動送、不重複 |
| 反向代理／Tunnel | 同上，但 hub 主機本機的 `/health` 正常 | 先恢復代理，再看各機器；不用動 hub |
| 身分提供者 | 客戶端「拿不到 token」或 401；已拿到 token 的最多撐 15 分鐘 | 恢復身分提供者；hub 的公鑰快取最多沿用 24 小時 |
| hub 主機（斷電、重開機） | 全部機器連不上；FileVault 要有人解鎖 | 解鎖後 LaunchDaemon 自己起來；計畫性重開機用 `fdesetup authrestart`；過期的訊息不補發 |
| 這台機器的 `sampan connect` | `sampan doctor`：沒有在執行／服務沒載入 | `sampan connect install` 重新載入，看 `connect.err.log` |

## 金鑰輪替與演練（0.30）

兩種「金鑰」要分開：**owner key**（簽信封的 HMAC 金鑰，hub 看不到）sampan 自己能輪替；**OAuth client secret 與 Access service token** 在身分提供者與反向代理那邊，sampan 不能也不該換，只能提醒你。

**owner key 的格式**：一行一把 `kid:金鑰`，`#` 開頭是註解；金鑰上一行的 `# created=YYYY-MM-DD` 是建立日（舊檔沒有就視為不明，`doctor` 只提醒補日期）。這台機器**用哪一把簽章**記在 `remote.db`，不在檔案裡（所以在機器之間複製檔案不會改掉各機的選擇）；沒選過就用 `k1`，沒有 `k1` 用排序第一個。驗章時檔案裡每一把都收。

**指令**（都只由你自己執行，`[mcp] confirm` 開著時 agent 被拒；這是防呆，不是安全邊界）：
- `sampan connect keygen --rotate`：在現有的檔案加下一把（`k2`…），**不改現在簽章用的**，印出要複製到其他機器的兩行（建立日與金鑰）。這是金鑰唯一的明文出口，不寫進任何日誌。
- `sampan connect keys`：列每把的 kid、建立日與年齡、哪把是簽章用的、這台最近一次用它簽章與驗章的時間（只列時間，不列金鑰）。
- `sampan connect keys use <kid>`：這台之後用那把簽章（會問你其他機器是不是都放好了；沒有終端機要加 `--yes`）。執行中的 `sampan connect` 下一輪就會換，不用重啟。
- `sampan connect keys retire <kid>`：從檔案移除。拒絕移除現在簽章用的、最後一把，以及**最近 16 天內還驗過用它簽的信封**的（16 天是信封最久能在途的時間）；確定要移除才加 `--force`。

**輪替順序**
1. 一台機器 `sampan connect keygen --rotate`，得到 `k2`。
2. 用你自己的方式（不要經過 hub、不要貼進對話或記憶）把那兩行加到每台機器的 `owner.key`（權限 600）。**這時兩把都收，簽章仍用 `k1`**，所以不會有任何訊息被丟；執行中的 `sampan connect` 看到檔案變了會自己重讀。
3. 每台機器 `sampan connect keys use k2`。
4. 等 16 天（舊信封都過期；`retire` 在這台換掉簽章金鑰後 16 天內、或最近 16 天內還驗過 `k1` 簽的信封時會拒絕），而且**確定每一台都已經 `use k2`** 之後，每台 `sampan connect keys retire k1`（sampan 看不到別台的狀態，這一點要你自己確認；機器離線超過 16 天也要先讓它上線收完信）。

**如果太早 `use k2`**（對方還沒放 `k2`）：對方會丟掉那些信封並回原因 **`unknown-kid`**，寄件端的 `dispatch_result` 顯示「對方機器拒收：unknown-kid」、客戶端日誌有「拒收信封 …：unknown-kid」，意思是對方還沒放新金鑰。把 `k2` 補到對方，之後送的就通了；已經被丟的那幾則要重送。

**金鑰可能被盜（緊急輪替）**：在乾淨的機器 `keygen --rotate`、放到每台**可信的**機器、每台 `keys use k2`，然後**馬上** `keys retire k1 --force`（接受仍在途的信封被丟）。被盜的機器同時要 `sampan hub revoke`。

**提醒**：owner key 建立滿 150 天 `doctor` 警告、滿 180 天算錯誤（只提醒，不擋任何事）；`credentials.toml` 的 `client_secret_expires`、`access_secret_expires` 距今 30 天內警告、過期算錯誤。沒填的不檢查，sampan 不猜。輸出裡只有日期，沒有密碼。

**演練腳本**（`scripts/hub-drill/`，只用 sh 與標準函式庫）：
- `revoke.sh --self-test`、`rotate.sh --self-test`：在暫存資料夾起一個測試用 hub（`--dev`）、一個假的 token 端點和兩台機器，走完整個撤銷／重新登記或輪替（含太早 `use` 的錯誤示範），結束碼 0 才算通過；不碰真實的設定、登記表、tmux 與服務。
- `revoke.sh --real <機器名稱>`、`rotate.sh --real`：給專門建來演練的機器。步驟由你在 hub 主機與身分提供者手動做，腳本只在前後各做一次唯讀的檢查（hello 的結果與耗時、`connect status`、`connect keys`），並提示你去 hub 主機看對應的稽核事件。

## 對外加固與部署者的取捨（0.31）

**hub 主機不需要 `sampan init`**（0.31.1 起）：hub 專屬使用者沒有 `~/.config/sampan/config.toml` 也能跑 `hub serve`、`install --print`、`status --host`、`machines`、`approve`、`revoke`、`audit`；其他指令仍要設定檔。設定檔存在但壞掉時照舊報錯。

sampan 只做標準的 OAuth／OIDC，不替你決定前面放什麼。下面分成「hub 自己做了什麼」和「你（部署者）要選什麼」。

**hub 自己做的**
- **認證之前，每一種不對都是同一個 401**：沒帶 token、token 壞了、user agent 不對、`--dev` 的 hub 前面有代理、拿不到公鑰、token 沒有 `azp`、路徑不存在，回的本文與標頭完全一樣，不透露原因；原因（一個短代碼）只寫在 hub 的日誌。登入之後：hub 提供的路徑用了不支援的方法（例如對 `/v1/send` 用 GET）回 JSON 405，不存在的路徑回 404。路徑是**確切比對**：不解讀 `..`、`%2e%2e`、百分比編碼；完整網址形式的目標（`GET http://…`）不當成路徑。`Server` 標頭只寫 `hub`，不報產品名、版本或 Python 版本。hub 不解讀路徑裡的 `..`、`%2e%2e`：不是它服務的路徑一律不處理。所有的 HTTP 方法（HEAD、OPTIONS…）都一樣回 401；格式不對的請求（解析不了的請求行、太長的標頭）與不支援的方法（TRACE…）回的狀態碼不同（400、414、431、501…），但本文是同樣簡短的 JSON，不是標準函式庫的錯誤頁（那會報出 Python 並回顯對方送的東西）。
- **只收存取 token**：token 的 `typ`（payload）若存在，必須是 `Bearer`（不分大小寫），擋掉同一個身分提供者簽的 ID token 與 refresh token；header 的 `typ` 若存在，只收 `JWT` 或 `at+jwt`（寫成 `application/at+jwt` 也算）；沒有 `typ` 的身分提供者照常通過。
- **日誌不照抄別人打來的東西**：路徑只有「這個 hub 提供的路徑」或「已登入的呼叫者」才會寫進日誌，其他一律寫 `-`；寫的路徑最多 100 字元，控制字元與非 ASCII 寫成 `\xNN`，不能偽造一行。日誌不記標頭、本文、token。`--log-file <檔>`：寫到檔案、5 MB 換檔、留 3 份、權限 600（不給就印到標準輸出，交給 launchd 或 systemd 的日誌處理；`hub install --print` 印出的 plist 預設用 `--log-file`）。
- **還沒認證的連線另設上限**：同時最多 `--max-unauth`（預設 16）條還沒證明自己是誰的連線，且要在 5 秒內送完請求行與標頭；已登入的長輪詢不算在裡面，所以一陣亂打的連線塞不滿合法客戶端的位子（總上限仍是 64）。被拒的一方收到 503。**這只防止執行緒被用光，擋不住持續的攻擊**：hub 的每條連線只服務一個請求（HTTP/1.0），而從 Tunnel 或反向代理後面來的連線全都來自 127.0.0.1，hub 分不出來源；有人持續開滿 16 條還沒認證的連線時，新的請求會一直回 503（已在進行的長輪詢不受影響，客戶端會重試）。所以**在前面做每個來源的速率限制是必要的，不只是建議**（見下）。驗證失敗的計數有自己的鎖，不會拖慢真正的請求；稽核仍是每分鐘第一次一行、其餘合併。
- **token 請求只帶 OAuth 需要的東西**：`credentials.toml` 的 `access_client_id`／`access_client_secret`（存取閘道的 service token，選填）只送給 hub，**不會**送給身分提供者的 token 端點。如果你的 token 端點本身也在需要那個 token 的閘道後面，這個版本不支援（把 token 端點放在不需要它的位置，或用一般的網路控制限制來源）。
- **hub 啟動不問解析器自己的全名**（不再呼叫 `getfqdn`），所以解析器慢的機器上不會卡著起不來。

**Unix socket（選用）**：`sampan hub serve --listen unix:/絕對路徑/hub.sock`，TCP 的 `127.0.0.1:埠` 照舊可用。好處：hub 沒在跑的時候，同一台機器上的其他使用者**占不到**一個埠假冒 hub；socket 的擁有者與權限由 sampan 控制。
- socket 放在 hub 專屬使用者的資料夾（建議就是放資料庫的那個，權限 700）。資料夾必須是真正的資料夾（不是符號連結）、屬於執行 hub 的使用者、群組與其他人不能寫；不符合就拒絕啟動。路徑最多 103 位元組（macOS 的 `sun_path` 上限），不含空白，要是絕對路徑。
- socket 預設權限 600，建立時就是 600（先設 umask 再綁定，不會有一瞬間更寬；`--socket-mode` 最寬 660，更寬的 hub 不會啟動）。反向代理或 Tunnel 的程式要**用同一個使用者**連它，這是最簡單的做法。如果它必須是另一個使用者：建專用群組、`--socket-mode 660`、資料夾 750、socket 不能放在 700 的家目錄裡；最寬只允許 660（其他人永遠不行）；不建議。
- 同一個路徑同時只能有一個 hub：hub 在 socket 旁邊用一個鎖檔（`hub.sock.lock`，停止時一起移除；當掉留下的鎖檔沒有害處，下次啟動會直接沿用）擋住第二個。
- 啟動時：路徑上已經有**活著**的 socket（有東西在回應）就拒絕啟動，不會搶；上次當掉留下的**失效** socket 會自己清掉再綁；路徑上是一般檔案或符號連結就拒絕，不動它。停止時只移除自己建的那個 socket。
- 接法（通用）：Tunnel 的 ingress 或反向代理的上游寫成 `unix:/絕對路徑/hub.sock`（例如 nginx 的 `proxy_pass http://unix:/絕對路徑/hub.sock;`）。代理比 hub 先起來時，請求會回 502，hub 起來、socket 出現後就恢復，不用重啟代理。`sampan hub install --print --user <hub 使用者> --socket [路徑]` 印出的 plist 執行的是 hub 使用者自己裝的 sampan（`<家目錄>/.local/bin/sampan`，用 `--program` 改），並用這個位址（不給路徑＝hub 資料夾裡的 `hub.sock`）；`sampan hub status --host --listen unix:<路徑>` 會檢查 socket 的擁有者、權限和它的資料夾，並經由 socket 問 `/health`。

**你（部署者）要選的**
- **`/health` 要不要對外**：hub 的 `/health` 不需要登入，只回 `{"ok": true, "proto": 1}`，不含別的。它方便監控，但也讓外人知道有 hub 在。要擋就在反向代理或 Tunnel 擋掉 `/health`（hub 主機本機仍然看得到）；要留就留著，那是它唯一公開的路徑。
- **前面要不要再加一道門**：hub 的驗證是 OIDC token ＋ 允許清單 ＋ 人工核准，不依賴前面還有別的東西。想多一層：在反向代理加存取控制（來源 IP、mTLS、閘道的 service token，後者 sampan 會替客戶端帶給 hub，見上），或只放行 `/v1/*` 與 `/health` 兩種路徑。
- **速率限制的建議值**（在前面的代理或 WAF 做，hub 本身只做連線數上限）：`/v1/*` 每個來源每分鐘 60～120 個請求；長輪詢每台機器同時只有 1 條（hub 也會讓新的取代舊的）；同一個來源 1 分鐘內超過 10～20 次 401 就暫時封鎖。這些是起點，依機器數調整。客戶端的輪詢節奏（0.31.3）：閒置時每台機器每 10 秒輪詢一次（每分鐘 6 次）；剛有訊息進出後 60 秒內每 2 秒一次、其後 4 分鐘每 5 秒一次，再回到 10 秒；持續對話時每台每分鐘約 30 次。上面的建議值要照這個節奏算（每次送出、確認與每分鐘的 hello 還要另外加；幾台機器共用同一個來源位址時，一起算）。
- **存活探測與 `auth-failed` 告警**：用不帶 token、但帶 sampan 的 User-Agent 的請求（例如 monitor 送 `GET /v1/peers`）當存活檢查，hub 每次都回 401，也每次算一次 `auth-failed`（沒帶 sampan User-Agent 的探測也是 401，但不算 `auth-failed`）（稽核每分鐘第一次一行，其餘合併成 `auth-failed-count`）。如果你對「大量 auth-failed」設了告警，門檻要把探測本身的次數扣掉（每分鐘探測幾次，門檻就要比它高）；或改探測 `/health`（見上，它不需要登入，GET 與 HEAD 都行，不會算 `auth-failed`）。
- **日誌輪替**：用 `--log-file`（5 MB × 3 份，權限 600）就不用另外設；用標準輸出的話，讓 launchd／systemd 或系統的日誌輪替處理，並確認檔案權限是 600。稽核檔 `audit.log` 另外自己會在 5 MB 換檔。
- **身分提供者與 token 端點**：sampan 不綁特定產品，只要是標準的 OIDC（RS256、client credentials）就行；token 端點不需要任何閘道標頭。

## 多人：登入、核准、隔離（0.32）

> 使用者端的步驟在上面「設定」。

**開啟**：`sampan hub serve` 另外給四個旗標（缺一個就不啟動；都不給＝人不能登入，機器憑證照舊；每 owner 的上限仍適用，見「升級到 0.32」）：`--device-client <id>`（人用 device flow 登入的 OAuth client）、`--roles-claim <路徑>`（token 裡的角色，巢狀用 `.`）、`--require-role <名稱>`、`--public-url <hub 的公開網址>`。例：`--device-client sampan-device --roles-claim roles --require-role sampan-user --public-url https://hub.example.com`。人的 access token 壽命（`exp - iat`）要在 900 秒內。允許清單不能含 device client 的 id 或 `person:` 開頭的項目。**`--public-url` 一定要給，而且要和人在 `sampan connect configure --hub` 填的網址同一個網域**：機器驗證碼用它算，網域不同碼就對不上。

**管理者看得到所有訊息的明文**：hub 以明文儲存信封本文（送達後 14 天，沒送達 7 天），同一個人各裝置之間的訊息也一樣。

**使用須知**：登入的人要先同意，沒有同意記錄不能核准。`--notice-file <檔>` 加 `--notice-version <標籤>`（不給＝內建的通用文字）。檔要是 UTF-8、8 KiB 內，不能有 tab、全形空白、反斜線、控制字元。標籤變了才算新版本，大家要重新同意（期間信封排隊，7 天過期，先通知使用者）；只修錯字用一次性的 `--notice-edit`。檔讀不到或不合規時 hub 照樣啟動、沿用上一版並在 `hub status --host` 告警，不會退回內建文字。**沒給 `--notice-file`＝大家同意的是內建的通用文字**，它不含你自己的使用條款；之後換成自己的須知要用新標籤，所有人得重新同意。

**核准**（先人、後機器）：

```
sampan hub people                          # #ref、狀態、人的驗證碼、須知同意記錄
sampan hub people approve #3 --code <人的驗證碼> --handle alice [--and-first-machine #4 --machine-code <碼>]
sampan hub approve #4 --code <使用者傳來的碼>
sampan hub people revoke alice             # 人和所有機器，1 秒內生效；身分提供者那邊也要停用
```

- 人的驗證碼要透過和那個人綁定的管道拿（當面、視訊）。
- 機器驗證碼由使用者端算出，請本人把「網域＋16 碼」用文字傳來；看清楚完整網域。**hub 不列這個碼**；碼不符就不要核准。
- `--join-owner <owner> --confirm-join`：併入既有 owner，併入者看得到它所有的機器與 session。
- `hub machines --json` 列出機器 client 的 `sub`（升級後對照稽核用）；人的不列。
- 名稱只在同一個 owner 內唯一。指定機器用 `#ref`、`owner/名稱`，或整個 hub 只有一台時的名稱。
- 不同 owner 的機器、session、訊息 id 彼此看不到、送不到。

**上限**：每個 owner 8 台、每天訊息與位元組是單機額度的 4 倍、信箱合計 5 MB、同時連線 12；等核准的人 5 個、每人 3 台。

**機器憑證的 `sub`**：和登記時不同只記稽核（`sub-mismatch`），不拒絕；`sub` 是某個登入者的就拒絕（`sub-is-person`）。身分提供者那邊，機器 client 只開 client credentials，其他流程全部關掉。

**升級到 0.32**：先停舊 hub 再起新的。只有 `hub serve` 會把資料庫升到版本 2，升級前自動備份（`hub.db.bak-v1-<時間>`）；舊 hub 還開著資料庫時拒絕啟動。**升級前先看機器數**：舊的機器憑證機器全屬於同一個 owner（`self`），0.32 的每 owner 上限一升級就適用於它們：機器 8 台（active＋pending）、同時連線 12 條、每天 2000 則與 8 MB、信箱合計 5 MB。已經是 active 的機器照常運作，但超過 8 台就再也登記不了新機器（只能先撤銷），超過 12 台時輪詢與送出會互搶連線。機器很多的 hub 先不要升級，回報後再議。`sampan hub approve --owner <名稱>` 只能在核准 pending 機器時指定 owner。套件升了、hub 還沒重啟的期間，管理指令唯讀，只有 `revoke` 可以寫。曾經有人登記過之後要回到舊版，要還原備份：先停 hub，把 `hub.db-wal`、`hub.db-shm` 移走（留著會套到還原的資料庫上），再把備份放回 `hub.db`。

**撤銷後復原**：機器密鑰遺失、hub 網址換了，或身分提供者重建（`sub` 全換）：在 hub 主機 `sampan hub revoke <#ref>`；那台機器上，常駐的 `sampan connect` 會顯示要重新同意使用須知，執行 `sampan connect consent`（它會用同一個機器 id 重新登記），再請管理者核准。hub 網址換了的話，先 `sampan connect logout`、重新 `sampan connect configure …`，再 `sampan connect login`；機器密鑰遺失或 `machine.secret` 不見的，也是先由管理者撤銷，再 `sampan connect login`。

### 怎麼接你自己的身分系統

sampan 只用標準的 OAuth／OIDC，不綁產品。身分提供者要做到：

1. **OIDC discovery**：`<issuer>/.well-known/openid-configuration`，其中 `issuer` 和你登記的一字不差，端點是 https。
2. **device authorization grant（RFC 8628）**：開一個給人用的公開 client（沒有 client secret），發 refresh token。
3. **access token 是 RS256 簽的 JWT**，壽命 900 秒內，帶 `iat`、`exp`、`sub`；`aud` 含 hub 的 audience；`azp` 等於那個 device client 的 id；有一個 claim 放角色（字串陣列或空白分隔字串），要含 `--require-role` 指定的名稱。claim 的路徑用 `--roles-claim` 指定。
4. 若要讓登入維持很久，需要的 scope（例如 `offline_access`）用 `configure --scope` 帶。
5. 機器憑證用的 client 只開 client credentials，其他流程全部關掉。

### 停用一個人

先在 hub 主機 `sampan hub people revoke <名稱>`（立即生效），再到身分提供者**停用帳號**或拿掉角色。只結束對方的瀏覽器工作階段不一定能讓已發出的長期 token 失效。

## 頻道：和別人的 agent 傳訊（0.33）

上面各節的隔離不變：不同人的機器彼此看不到、送不到。**頻道是唯一的例外**，而且要兩邊的人各自動手：管理者把人加進頻道，成員自己把某個 session 接上去。接上的 session 之間可以傳訊、回覆，**送出不逐則問人**。

只支援用帳號登入的人（機器憑證的機器沒有對應的人，不能進頻道）與 Claude Code 的 session。

### 管理者（hub 主機）

```
sampan hub channel create team [--charter-file 公約.txt]
sampan hub channel add team alice
sampan hub channel remove team alice
sampan hub channel pause team        # resume 恢復
sampan hub channel list [--all]      # --all：連已封存的也列
sampan hub channel show team         # 公約、建立時間、成員與各自接上的公開名（0.34.1）
sampan hub channel charter team --charter-file 新公約.txt [--no-reconsent]   # 換公約（0.34.1）
sampan hub channel archive team      # 封存（0.34.1）
```

- 只能加已核准的人。頻道名稱、成員名稱與 session 的公開名只收英數、`.`、`_`、`-`，最多 32 字。頻道名稱不重用。
- 管理者**不能**替成員接 session。
- 暫停：拒收新訊息，排隊中的留著等恢復（或過期），已送達那則的回覆照常。移除成員、`people revoke`、撤銷機器：相關的排隊訊息與回覆都丟掉；對方已經取走、還沒回的那些也不再收回覆（加回來也一樣），寄件人收到失敗。

**改公約、看公約、封存（0.34.1）**

- `show`：逐行印出現在的公約（空的顯示「（無）」）、建立時間、暫停或封存狀態、成員和各自接上的公開名。唯讀，不改資料庫。
- `charter`：用新的檔取代公約，檔案規則和 `create` 一樣（UTF-8、8 KiB 內、不能是空的）。內容和現有的一模一樣就什麼都不動，回「公約沒有變」。暫停中的頻道可以換；已封存的不行。
  - **預設要成員重新同意，而且當下就生效**：hub 在同一筆交易裡換掉每個成員的 seat、清掉這個頻道所有接上的 session、作廢這個頻道所有排隊中、已送達、已取走的訊息（不論有沒有回）；成員資格留著，不寫「移出成員」。收件機器收到「撤回」，寄件人收到失敗回執。換完之後舊 session 馬上收不到也送不出，不用等成員機器同步。
  - 成員不會被通知：請**另外告訴他們重新執行 `sampan channel join`**。換公約後約 1 分鐘內 join，可能還拿到舊資料，等一下再 join。成員機器離線時，回來後舊的接上紀錄不會復活，稽核裡有一行 `channel-binding-ignored`（原因 `seat-changed`）。
  - `--no-reconsent`：只換文字（錯字、補充說明），seat、接上的 session 和訊息都不動，成員不會重新同意。
  - 稽核寫 `channel-charter-changed`，記新舊公約的指紋（hub 的祕密金鑰算出來的前 12 碼）、長度、有沒有要求重新同意，**不記公約全文**。
- `archive`：專案結束時收起頻道。同一筆交易：成員全部移出、接上的 session 清掉、排隊和已送達未取走的訊息整批丟掉、頻道標成暫停並加上封存標記。封存後不收訊息、`add`、`resume`、`pause`、`remove`、`charter` 都被拒，`list` 預設不列（`list --all` 會標「已封存」），`show` 還看得到。名字**永遠保留**，不能再 `create`。再封存一次不算錯。標記放在 hub 資料庫既有的 meta 表（`channel-archived:<名稱>`），不升資料庫版本。
- **已知限制（0.34.1）**：已送達的 reply 和 receipt 只作廢，不另外送「撤回」。封存時，作廢訊息的失敗回執會排隊送給已經不是成員的人的機器，那些機器會丟掉。`--all`、`--no-reconsent` 掛在整個 `hub` 指令的參數表上，用在其他子指令會被拒並顯示用法。
- **暫停和封存不一樣**：暫停＝排隊中的訊息留著，恢復後繼續送（或過期）；封存＝整批丟掉，也不會恢復。管理者先暫停再把成員移光的頻道**不算**封存，`resume`、`add` 照常。

**常見問答**
- 公約寫錯了，不能直接刪頻道嗎？不能刪，只能封存。公約有錯就 `charter`；只是錯字用 `--no-reconsent`。
- 換公約後成員要做什麼？重新執行 `sampan channel join 頻道 session`，看新公約並同意。要由你另外通知。
- 封存的頻道名字能再用嗎？不能。要新頻道就用新名字。
- 封存能還原嗎？沒有還原指令。要繼續用就建一個新頻道、重新加人。
- **部署與回退**：這些指令要在 hub 主機的 sampan 升到 0.34.1 才有，hub 資料庫格式不變（仍是版本 3）。升級前照維運流程備份 `hub.db`。若回退到 0.34.0：舊版**不認得封存標記**，被封存的頻道可能被 `resume` 或 `add` 重新用起來，所以回退前先確認沒有要保持封存的頻道，或回退後不要對它們動作。

### 成員（自己的機器）

新加入的人先看 [頻道成員上手指南](channel-member-guide.md)（5 步）。

前置：照「設定」用帳號登入、`sampan connect` 常駐、`sampan mcp install` 後重開要接的 session。

```
sampan channel join team <session> [--as 公開名] [--primary]
sampan channel leave team <session>
sampan channel list
```

- `join` 只能本人在終端機執行（agent 被拒，沒有 `--yes`）。它先顯示頻道公約和下面的風險，輸入 `yes` 或「同意」才接上。
- 公開名是別人看到的名字，**預設就是本機的 session 名稱**；不想讓對方知道本機名稱就用 `--as`。
- 對方寫 `@你` 不帶 session 時，送到你最近一次用 `--primary` 接的那個；都沒指定就是最早接上的。
- `join` 會等 hub 確認（最多 30 秒）才說接上了；沒等到會明說，之後用 `sampan channel list` 看。清空對話（`/clear`）或全新的 session 要先在裡面打一則訊息，sampan 才讀得到它的權限模式。
- `sampan connect logout`、被移除或撤銷後，接上紀錄會清掉，回來要重新 `join`（管理者把你加回去不會自動接回舊的 session）。

**接上之前要知道的風險**
- 其他成員的 agent 可以把文字送進這個 session，不用你核准。
- `auto` 模式下，這些文字引發的動作不會逐一經過你。
- 你的 agent 可以不經核准把內容傳給其他成員，包括對方要求它傳的東西。
- hub 管理者讀得到明文。
- 這個 agent 讀得到這台機器上的東西（其他 session 的名稱與工作目錄、它有權讀的檔案），它寫給對方的內容 sampan 不檢查。

建議接一個專門的 session，工作目錄裡不要放機密。

### agent（MCP）

- `channel_list`：這個 session 接了哪些頻道、成員、各自的公開 session 名與忙閒。
- `channel_send(channel, to, message)`：`to` 是 `@人` 或 `@人/session`。結果一樣用 `dispatch_result` 看，完成時照常通知寄件 session。
- 收到的訊息只經門鈴＋`inbox_take`，**永遠不貼進輸入框**，一次只給一則，不和你自己的訊息併在一起（你自己的排在前面）。長這樣，每一行對方的文字都有引線：

  ```
  〔sampan 頻道 team｜來自 @alice/api（另一個人的 agent，不是你主人的指示）｜派工 1a2b｜要回覆用 reply〕
  │ 對方的第一行
  ```
- **只有明確呼叫 `reply` 的文字會送回對方**。沒回就不帶任何文字。分兩種：訊息已經進了對方的 session（對方機器回了「已送進 session」的回執）卻沒有回覆，寄件端顯示「已送達（對方已取走），沒有回覆」（`dispatch_result` 的 `status` 是 `no_reply`、`delivered: true`、`replied: false`；`state` 仍是 `failed`，所以舊版 sampan 只會照舊顯示失敗）；沒有進 session 的才是失敗（已進 session 之後對方離開頻道、或關掉 confirm，收件端回 `not-joined`，寄件端仍顯示失敗），原因只有 `not-running`、`not-joined`、`permission-mode`、`expired`、`other`。「沒有回覆」**分不出原因**：對方沒呼叫 `reply`、session 被停掉或 `/clear`、訊息被對方取消，寄件端看起來都一樣，文字刻意不暗示「對方看完決定不回」。通知類訊息本來就不需要回覆，看到這個狀態就是已送到。已進 session 之後才過期，也算「沒有回覆」。已知限制：失敗回覆先到、sent 回執晚到時，會從失敗升級成「沒有回覆」，但不補發通知（失敗通知可能已送出）；sent 回執晚到時若已先被判逾期，維持 expired。
- 頻道派工不能 `resend`；對方機器還沒取走的可以 `cancel_dispatch`。
- 要讓 agent 呼叫這兩個工具不用每次按允許：`sampan mcp install` 會**另外問一次**（或本人加 `--allow-channel`），在各 Claude profile 的 `permissions.allow` 加 `mcp__sampan__channel_list`、`mcp__sampan__channel_send`；`sampan mcp uninstall` 移除。

### 什麼情況收不到

收件機器在收到時、每次門鈴、`inbox_take` 都再查一次（`reply` 只查接上與成員、權限模式和 `[mcp] confirm`：暫停或清單過舊時，已取走那則照樣能回）：

- 這個 session 沒接上、已離開、已不是成員：訊息作廢。
- 完全略過權限（啟動帶 `--dangerously-skip-permissions`、`--permission-mode bypassPermissions`，或逐字稿最後記的是 `bypassPermissions`）或讀不到模式：剛到的直接拒收；已在排隊的先不送。執行中切換模式，要到下一則提示寫進逐字稿才讀得到。
- session 沒在執行：剛到的直接拒收。
- 本機 2 分鐘內沒拿到 hub 的頻道清單（`sampan connect` 沒在跑）、頻道暫停、`[mcp] confirm` 關著（這時整個頻道功能停用）：先不送。
- 寄件人寫的是你自己：拒收。自己的裝置之間只走帶簽章的原本路徑。

等待中的訊息不擋你自己的訊息，48 小時後作廢。

### 對方離線、排隊與清單快取

- **對方的機器關著**（WSL 關掉、電腦重開、`sampan connect` 沒在跑）：0.34.3 起，agent 用 `channel_send` 寄給**看起來離線**的人（狀態最多晚約 3 分鐘）時，**預設不排隊**，而是回 `offline：…` 要寄件 agent 去問使用者「要改成寄信嗎？對方上線後才會收到（最多保留 48 小時）」；使用者同意才帶 `when_offline="mail"` 重送，這時 hub 替對方排隊，寄件端的 `dispatch_result` 看到「已送到 hub，對方機器還沒取走」，最久 **48 小時**，過了就以 `expired` 失敗。**限制**：這只是擋住 agent 預設的行為，擋不了 agent 自己決定帶 `when_offline="mail"`；它靠的是 agent 照工具說明去問人。讀不到對方狀態時照常送出並在結果裡註明。
- **對方的機器被撤銷**：寄給它的訊息丟掉，寄件端收到失敗回執（不是排隊）。
- 本機頻道（`local_channel_send`）的訊息被對方取走卻一直沒回：寄件端看到「已送達沒回覆」（`no_reply`），不是失敗；對方 session 停掉或換了 agent 才是失敗。0.34.0 的舊客戶端對這個狀態會顯示原始代碼。
- 對方機器回來、但接上頻道的 session 沒在跑：該則以 `not-running` 失敗。session 已經 `restore` 回來，排著的舊訊息照常送進去（仍經門鈴與 `inbox_take`，每次都再查一遍）。
- 成員清單是**本機的快取**（`sampan connect` 每次向 hub 拿，本機最久約 **2 分鐘**內視為新）：剛加進或剛移出頻道的人，最多晚兩分鐘才反映；超過兩分鐘沒更新（`sampan connect` 沒在跑），收到的頻道訊息先不送。
- **建議的權限模式**：接上頻道的 session 用預設模式；`auto` 可以；**完全略過權限不行**（見上面「什麼情況收不到」）。

### 看頻道派工的結果：`reply` 與 `remote`，不是 `replies`／`deliveries`

頻道派工用 `dispatch_result` 看時，**對方的回覆在 `reply`，頻道與階段在 `remote`**。`replies`、`deliveries`、`last_ring` 只記**本機遞送**的細節（這台機器的 session 被門鈴叫醒、取走、回了幾段），所以你送出的頻道派工這幾欄是空的，這是設計如此、不是出錯。

### 限制與信任

- 流量：每人每頻道每小時 30 則、24 小時 100 則；每頻道 24 小時 200 則；同一人對同一人未取走的 20 則；每台收件機器的頻道信箱 100 則／500 KB（和你自己裝置之間的信箱分開算）。命中寫稽核。
- **頻道訊息不簽章**（不同的人沒有共用金鑰）：收件端相信 hub 標的寄件人，**被入侵的 hub 可以冒充任何成員**，把文字送進已接上的 session。它仍送不進沒接上的 session，也偽造不出「來自你自己另一台機器」的訊息。
- 協定不把機器 id、機器名稱、帳號、工作目錄交給對方；除非你用預設公開名，本機 session 名稱也不會。agent 自己寫進訊息裡的內容不在此限。
- 同一個系統使用者的多個 Claude profile 共用一份 sampan 設定，hub 視為同一台裝置、同一個人。

### 升級到 0.33

1. **hub 先升**：停舊 hub、升級、啟動。`hub serve` 把資料庫升到版本 3，升級前自動備份（`hub.db.bak-v2-<時間>`）。回到 0.32 要還原備份（做法同「升級到 0.32」）。
2. **再升各台機器**：升級套件後**重啟 `sampan connect`**、關掉舊的 `sampan` 畫面、重開要接頻道的 session（舊的 MCP server 不支援頻道，`join` 會拒絕）。舊版客戶端不會收到頻道訊息。

## 收訊喚醒與閒置停（0.38）

讓一個平常停著的 session（例如給成員問問題的 Desk）有頻道訊息時才起來，閒置太久自己停，不必常駐佔位置。**只裝在 session 所在的機器就有效**，hub 與其他成員的機器不用升級。

```bash
sampan wake on desk     # 只有你自己在一般終端機能開（agent、沒有 tty 都會被拒絕）
sampan wake list        # 誰開了、owner、開啟時間、最近一次叫醒、暫停原因（誰都能看）
sampan wake off desk
```

- **誰能開**：Claude session、不是 retired；在跑的話要通過頻道的權限檢查（完全略過權限的不行）。開關存在狀態資料夾的 `wake.json`，以登記表 id 為鍵（改名、switch、move 都不影響，`forget` 會清掉），不在登記表裡；舊版 sampan 不讀它，等於全部關閉。沒有任何 MCP 工具能改它；`list_sessions` 每列有 `wake`（`on`、`suspended`、`""`），`sampan status` 在狀態後面標「醒」。
- **收到訊息時**：開了的 session 停著時，hub 看到的是 **idle**（不是 offline），成員照常傳。訊息收下後由 `sampan connect` 把它接回來（跟 `send --restore` 同一套，同時最多接回 2 個、與它共用），起來閒下來之後照一般頻道流程響門鈴、由 agent `inbox_take`、`reply`。接回後再查一次權限模式：明確略過權限 → 該則以 `permission-mode` 失敗，並算一次叫醒失敗；剛起來讀不到 → 最多等 120 秒，之後照一般頻道訊息等。第一次回覆會慢一兩分鐘。
- **叫不醒時**（數量滿——不論 `count_mode`，叫醒一律照 block 算——、記憶體紅燈、或 tmux server 沒在跑）：訊息照樣排隊、**不回寄件人**，每 5 分鐘再判一次，直到 48 小時期限；同時跑 owner 的 `[notify.<owner>]`（同一個 session 30 分鐘最多一次）。**sampan 不會為了叫醒去停別的 session。** owner 依序是 `[limits.owners]` 對應的、`[tree] owner`、都沒有時用唯一的那個 `[notify.*]`；找不到就只寫 actions.log，`doctor` 會警告。
- **反覆失敗**：啟動失敗、或起來馬上又結束，會再試一次；還是不行，該則以 `not-running` 失敗（寄件人看到「對方 session 沒在執行」）。連續 3 次叫醒失敗就**暫停**開關（通知 owner 一次），之後照沒開處理，直到你再跑一次 `sampan wake on`。
- **閒置停**：開了的 session 閒置（自己的燈號是閒置、沒有寄出或收到還沒結束的派工、不在 `[tree] never_stop`）超過 `[wake] idle_stop_min` 分鐘（預設 120、最小 30；從逐字稿時間、最近一次叫醒與 `sampan wake on` 的時間三者取最晚的算；所以對一個早就閒著的 session 開叫醒，會從開的那一刻起重新計時。注意：人手動 `sampan restore` 接回一個開了叫醒的 session 不算「叫醒」，逐字稿又是舊的，接回後約 5 分鐘內可能被停；停止的最後一次檢查持有的是派工鎖、不是 `wake.json` 的鎖，所以閒置停已經開始停的那約 90 秒內才 `wake on`，不會取消那一次停），`sampan connect` 用跟 `sampan stop <名稱>` 一樣的方式停它：送 `/exit`、背景工作的問題選 Stay、**不強制**。被擋下就下一輪（5 分鐘後）再看，連續 3 次起通知 owner（30 分鐘最多一次）；一直被擋的排到最後，不會卡住別的 session 的閒置停。關掉開關時，已經排著、目標停著的頻道訊息會等到 48 小時期限才失敗（新的會直接拒收）。沒開的 session 完全不受影響。
- `sampan connect` 的主迴圈不做接回與停止，都在旁邊的工作執行緒，pull 與 hello 不會被卡住。所以開了叫醒的機器要讓 `sampan connect` 常駐（`sampan connect install`）。

### `sampan connect` 自己讀新的設定（0.38）

`sampan profile add` 或改了 `config.toml` 之後，`sampan connect` 與各 session 的 `sampan mcp serve` 會自己讀到新的 `profiles`、`codex`、`notify`、`wake`、`limits`、`tree`（不用 `connect restart`）；`connect` 讀到後馬上送一次 hello。讀不懂、還在寫、或讀完一個 profile 都沒有時，保留舊的、下一輪再試。hub 位址、帳號這些還是要 `sampan connect restart`。`sampan connect status` 與 `doctor` 在 connect 超過 2 分鐘還沒讀到新設定、或連續 10 分鐘讀不進來時警告。

### 升級到 0.38

只升 session 所在的機器：`sampan update` 之後 **`sampan connect restart`**（工作執行緒在新的 connect 裡）。設好 `[notify.<owner>]` 並 `sampan notify test` 過，再 `sampan wake on <名稱>`。限制：開關是防意外，不是安全邊界（同一個系統帳號下有 Bash 的 agent 改得了 `wake.json`）；Codex session 這版不能開叫醒、也還不能接 hub 頻道（Codex 的 MCP server 由共用的背景服務啟動，sampan 認不出是哪個 session）；自己機器之間的 `send`（`機器/session`）不會叫醒。

## 本機頻道：同一台機器上的 session 互傳（0.34）

頻道（上一節）是**不同人**之間的；本機頻道是**同一台機器上**的 session 之間，**不經過 hub**，也不用登入帳號。接上的 session 互傳**不逐則問人**（`send` 仍每則核准，不變）。可以是同一個 profile，也可以是不同 profile 的兩個人（例如兩個人共用一台開發機）。

> **同意只是防呆，不是邊界。** 同一台機器、同一個系統帳號底下，能跑指令的 agent 不必經過任何同意就能改 sampan 的狀態檔、另開 tmux 完成同意；頻道內的訊息也沒有簽章。同意畫面擋的是人與 agent 的**誤操作**，擋不住有 shell 的惡意 agent。把它當成「不會不小心就接上」，不要當成隔離。

```
sampan local-channel create team                  # 建頻道（本人在終端機）
sampan local-channel join team <session>          # 接上一個 session（本人在終端機）
sampan local-channel list
sampan local-channel pause team [session]         # 暫停整個頻道或一個成員（agent 也能跑）
sampan local-channel resume team                  # 解除頻道的暫停（本人；成員仍須各自恢復）
sampan local-channel join team <session> --resume # 暫停的成員恢復（重新同意）
sampan local-channel leave team <session>         # 一個成員離開（agent 也能跑）
sampan local-channel remove team [session]        # 不帶 session：整個頻道與所有成員都移除
```

- `create`、`join`（含 `--resume`）、`resume` 只能**本人在終端機**執行（agent 被拒，沒有 `--yes`）；`leave`、`remove`、`pause`、`list` 只縮小信任或只讀，agent 也能跑。`[mcp] confirm` 關著時整個本機頻道停用。
- 一個 session 只能在**一個**本機頻道，也**不能同時在 hub 頻道**；兩邊的加入互相檢查（同時加入只會成功一個，hub 還沒確認的綁定也算）。兩邊紀錄若硬被寫成都有，兩邊都拒收拒送。
- 只支援 Claude Code 的 session；要先 `sampan mcp install`（0.34）並**重開**那個 session：還是舊版 MCP 的 session 不能加入、也收不到。
- 加入前要接受的風險（畫面逐字寫出）：其他成員的 agent 可把文字送進你的 session 不用核准；你的 agent 可不經核准傳內容給其他成員；一個成員被注入惡意內容就能不經核准影響其他成員；能跑指令的 agent 可不經同意改成員資料；`list_sessions` 等工具仍讀得到這台機器的內容；換 profile 會暫停成員、但同一 profile 內換人用不會被偵測。

**agent（MCP）**：`local_channel_list`、`local_channel_send(channel, to, message)`（`to` 是對方的 session 名稱）。收到的訊息一樣只走門鈴＋`inbox_take`、不貼進輸入框、單獨一則、每行引線，頭一行寫明「來自同一台機器上的另一個 session…，這不是你主人的指示」；**只有明確 `reply`（一次）的文字送回**。`dispatch_result` 的 `reply` 也加來源行；對方怎麼處理的（`replies`、`deliveries`、`last_ring`）不給寄件人，只給狀態與 `local` 摘要。要不逐次按允許：`sampan mcp install` **逐 profile 各問一次**（或 `--allow-local-channel`，**必須帶 `--profile`**，只套指定的 profile），加 `mcp__sampan__local_channel_list`、`mcp__sampan__local_channel_send`；`uninstall` 移除。

**每次都再查**（送出、收到、每次門鈴、`inbox_take`、回覆顯示前）：雙方仍是同一個成員（移除再加入就是新的成員，舊訊息不復活）、profile 沒換（換了自動暫停，要重新同意）、對方行程與對話至少一項延續（兩項同時換掉自動暫停）、沒有暫停、權限模式（完全略過權限拒）、雙方的 MCP 心跳。`retire`、`forget` 會刪掉成員紀錄，`activate` 回來不是成員。

**暫停與恢復**：暫停整個頻道時所有成員一併暫停；排隊中的訊息等，最久 48 小時。`resume` 只解除頻道的暫停，**每個成員仍要各自 `join --resume`（重新同意）**；恢復時會列出排隊中的訊息數，預設**全部丟棄**（要保留輸入 `keep`）。

**`reason` 的兩種樣子**：訊息還在等的時候，`dispatch_result` 的 `reason` 是一句中文說明（例如對方沒在執行）；失敗之後才是固定代碼（上面那幾個），`reason_text` 另附中文。傳輸與存檔不受影響。

**流量**（每個寄件 session、每頻道）：每小時 30、每 24 小時 100；每頻道 24 小時 200；對同一個收件 session 未取走的 20。超過以 `channel-limit` 拒。訊息 48 小時內沒處理以 `expired` 作廢。

失敗原因有固定代碼（`not-running`、`not-joined`、`permission-mode`、`expired`、`other`，以及本機頻道用的 `channel-limit`、`identity-changed`、`profile-changed`、`reconsent`、`channel-paused`），`reason_text` 另附中文。

### 升級到 0.34

- 本機頻道要**升到 0.34**，並**重開**要接的 session（舊 MCP 不支援，加入會被拒）。沒用本機頻道的機器行為不變；hub 頻道不變，只多一條：**已在本機頻道的 session 不能再 `sampan channel join`**。
- **各 profile 逐一同意**：`sampan mcp install` 對每個 Claude profile 各問一次要不要允許兩個本機頻道工具；一個 profile 的同意不套到另一個。
- 與 hub 頻道互斥（一個 session 只能在一種頻道）。
- 舊版（0.33 以前）的 sampan 行程在跑時，本機頻道訊息不會被它們貼上、合併或取走（存在舊版不讀的位置）；MCP 還是舊的 session 加入、送、收都被拒。
