# 使用說明

[English](en/usage.md) · 繁體中文 · [回 README](../README.md)

## 先懂三件事

- **一個 tmux session = 一個 agent。** 每個 session 裡跑一個 Claude Code（某個 profile）或 Codex，做一件事、放在一個專案目錄。
- **sampan 有一本登記表**，記住每個 session 的名稱、agent、profile、目錄，以及**它正在進行的那段對話**。所以 agent 結束、tmux 關掉、甚至重開機之後，都能接回同一段對話，就像沒停過。
- **Claude 的 session 名稱固定成 tmux 名稱（或你設的別名）**：sampan 每次開 Claude（新開、接回／`R`、重開／`S`、換帳號、搬目錄、接手）都帶 `--name <名稱>`，所以提示列、`/resume`、終端機標題和 Remote Control 看到的名稱不會在換帳號或接回後變成自動產生的標題。如果該 profile 開了啟動時的 Remote Control（settings.json 的 `remoteControlAtStartup`，沒有就看舊的 `.claude.json`），sampan 還會帶 `--remote-control <名稱>`；沒開就不會替它打開。接回、重開、換帳號、搬目錄、接手之後，sampan 還會替有開 Remote Control 的 session 做一次「RC 校正」，見下面「常見情境」。Codex 不受影響。
- **名稱、別名、id 是三樣東西。** 每個 session 有一個固定的 id（建立時產生，畫面和 `sampan status` 顯示前 8 碼），改名、搬資料夾、換 profile 都不會變；在 tmux 裡直接改 session 名稱，sampan 也認得是同一個（id 與所在資料夾跟著走）。名稱在這台機器上不能重複；別名是給人看的名字（可含空白與中文，最長 50 字，沒設就是名稱），用在 Claude 的 `--name` 與 Remote Control 名稱，畫面上顯示成「名稱 · 別名」。指令與 MCP 工具指定 session 時，可以給名稱、完整 id，或 id 的前 8 碼以上（不唯一時會列出候選）。
- **每個 session 有三種狀態：**

  | 狀態 | 意思 | 怎麼變成這樣 |
  |---|---|---|
  | 執行中 | tmux 裡的 agent 正在跑 | `n` 開新、接回、接手 |
  | 已停止 | agent 已結束，對話保留著，需要時接回 | `s` 停掉、關機、重開機 |
  | retired | 這件事做完了，以後不用接回；停放：已停止、不收訊息（0.27 起，retire 會先停掉閒著的 session） | `r` retire（`a` 可恢復）；規則見[session 生命週期](lifecycle.md) |

## 怎麼用（大部分時候只要打 `sampan`）

打 `sampan` 會開一個畫面：左邊是 session 清單，右邊是游標所在那一個的資訊卡（狀態、目錄、對話、最後活動、context 用量、最後一句話，以及這一列能按的鍵），下面是訊息區。有在 tmux 裡跑的 session，右邊會即時顯示它的畫面（每秒更新、只能看不能打字；要操作就按 Enter 進去）。清單最右邊有 **context** 與 **模型** 兩欄（和 `sampan status` 同一份資料；context 帶 ⚠ 的用黃字（Claude 是 250k 起，Codex 是達到它自己 window 的 80%），因為接回後第一次互動會整段重讀；模型欄只在有人用 `sampan model` 設過時才出現，沒設的寫 `-`）。窄的終端機先藏模型、再藏 context，名稱不會被擠掉；寬螢幕時，資訊卡在這樣就放得下兩欄的情況下會讓出寬度（最窄 36 欄）。所有問題、進度、結果都在這個畫面裡，做完一個動作會回到清單；按 `q` 才離開（清單上單按 Esc 不會離開）。

| 想做的事 | 在 `sampan` 裡按 | 會發生什麼 |
|---|---|---|
| 進到某個 session 工作 | 移到那一列，Enter | 進到它的 tmux（已在 tmux 裡就直接切過去）。已停止的會先接回再進去 |
| 看全部按鍵 | `?` | 列出主畫面每個鍵和一句說明，按任意鍵回到清單（搜尋中 `?` 是文字） |
| 跳到某一列 | `1`–`9`（數字是畫面上第幾個 session 列；資料夾列、收合起來看不到的不編號） | 游標跳到那一列；10 以上在 1 秒內連打兩位數，例如 `1`、`2` 是第 12 列 |
| 依名稱搜尋 | `/`，再打文字 | 不分大小寫，名稱或別名含有該文字的列留下來；Enter 開啟游標那一列，Esc 取消，空的搜尋框按 Backspace 離開搜尋。搜尋時數字當文字用，不會跳列。搜尋不管收合，資料夾裡的會在名稱前面用灰字標出資料夾路徑（`客戶/甲 · 名稱`）；結束搜尋時游標所在的 session 若在收合的資料夾裡，會自動展開讓它看得到 |
| 依狀態篩選 | `Tab` 往後、`Shift+Tab` 往前，在「全部、等人、線上、執行中、閒置、已停止、異常」之間切換；`!` 直接跳到「等人」，再按一次回到「全部」 | 只列出那一類：等人 = 燈號是等人或待看（見下一列）；線上 = 有 agent 在跑的（忙、閒、等人都算，已停止、retired、異常的不算）；執行中 = 燈號是執行中；閒置 = 執行中且 idle（就是 `S` 會重開的，待看的也算在內）；已停止；異常 = profile／agent 不符、未登記、沒有 agent、多個 agent、無法判斷、等待信任確認。retired 只在「全部」。標題列顯示目前的篩選和筆數（`sampan … › 閒置（12）`）。資料夾只列裡面符合的 session，括號裡的數字也只算符合的，一個都沒有的資料夾不顯示；「Codex 其他對話」只在「全部」出現。可以再用 `/` 搜尋（在篩選結果裡找），數字跳列只數畫面上的列。篩選不會記住，重開 sampan 回到「全部」。勾選只留在畫面上看得到的 session，資料夾列上的 `s`／`S` 也只動符合篩選的 session |
| 看燈號 | 清單上每個執行中的 session 名稱前面有一個 `◆`（不是勾選用的 `●`） | `◆` 的顏色：執行中（agent 正在回答）、等人（agent 停下來等你回答，或「待看」）、閒置（做完了、也看過了，灰色）。**待看** = 閒著、而且有新輸出是你還沒看過的：它最後一次動作比下面四個時間都新才算——上次有人 attach 進去（Enter 進去也是）、你按 `c` 標成已讀、用 `t` 送出訊息給它（決定送出、排進佇列就算處理過，不等對方收到）、這個 session 最近一筆派工的回覆被取走；有人正 attach 著就不算。游標或預覽停在這一列再久都不算看過：待看要你真的處理才會消失。待看顯示成「待看」、亮等人的燈。已停止、retired、異常的不亮燈。第一次開 0.14 的畫面時，當下所有執行中的 session 都算看過，不會一開就全亮。看過的時間存在狀態資料夾的 `seen.json`，讀不到就當沒看過 |
| 標成已讀 | `c`（游標在 session 列上、資料夾列上或勾選了好幾列） | 把「待看」的 session 標成看過，燈從等人變閒置，不用進去。只動「待看」的：agent 自己在等你回答的「等人」要回答它才會消失。沒有待看的會在底部說一聲。（游標停在那一列再久也不會自動算已讀） |
| 顯示／隱藏預覽 | `v` | 切換右邊（或下面）的即時預覽；選擇記在狀態資料夾的 `ui.json`，下次開畫面照舊 |
| 傳訊息給 session | `t`（游標在 session 列上，或勾選了好幾列） | 在畫面底部問訊息。只有一列：照 `sampan send` 送，對方忙就排隊。勾了多列：照 `sampan send-batch` 當一批送，不是「執行中而且閒著」的跳過並列出，不排隊。訊息以 `/` 開頭時多問一句「直接送（不加標頭）？ y/N」，y 才直接送（見「傳訊息給 session」）。你在畫面前按 Enter 就是核准，不再問；結果出現在訊息區和 `D` 的派工清單 |
| 全選 | `*` | 勾選畫面上看得到的每個 session 列（收合資料夾裡的、資料夾列本身不勾）；都已勾選時再按一次就全部取消。典型用法：只重開開著的 → `Tab` 到「閒置」、`*`、`S`、`y`；把停掉的全部接回 → `Tab` 到「已停止」、`*`、`S`、`y`（要勾 session 列；在資料夾列上按 `S` 照舊不接回已停止的）。篩選在做完動作回到清單後照舊。勾選的 session 因為狀態改變而離開篩選時勾選會取消，下一個 `s`／`S`／`g`／`f` 只提示「請重新勾選」，不會改去動游標那一列 |
| 開一個新的工作 | `n` | 問名稱、agent／profile，再用選目錄畫面挑工作目錄（從 `[ui] start_dir` 開始；沒設時用 `~/Projects`（存在的話），否則家目錄），開好後直接進去 |
| 暫時收起來（省記憶體、清畫面） | `s`（空白鍵可勾多個） | 在畫面底部問確定；agent 正常結束，tmux 也一起關掉。對話保留，之後 Enter 或 `R` 接回 |
| 重開（停掉再接回同一段對話，不進去） | `S`（空白鍵可勾多個；在資料夾列上是底下全部） | 畫面底部列出會重開的和略過的（`將重開：A、B　略過：C（忙）　確定？(y/N)`），按 y 開始。閒著的正常結束後在背景接回；正在回答中的、sampan 自己所在的 pane、retired 的略過並在最後列出原因。已停止的只有在它那一列（或勾了它）按 `S` 時才在背景接回，只經由資料夾列選到的已停止 session 維持停止。確認行太長時名單會縮短成前幾個加「等 n 個」，`確定？(y/N)` 一定看得到。記在 `actions.log`（`[重開]`） |
| 整理成資料夾 | `g` 包成新資料夾、`f` 搬進資料夾；資料夾列上 Enter 收合／展開、`e` 改名、`X` 刪除 | 只改 `folders.json`，不動任何 session，見下面「資料夾」 |
| 一次接回好幾個 | `R` | 勾選清單（重開機或 tmux server 被關掉之後，預設勾「最後一次存檔時在跑的」；其他時候預設勾最近 7 天有動過的；標題寫出這次用哪一條，沒勾的那一列資訊卡會寫原因），接回後進到第一個。什麼都沒勾就按 Enter 會說「沒有勾選任何 session」 |
| 把 tmux 外的終端機（任何終端機程式）裡的 Claude 收進來 | `A` | 勾選要接手的，逐一取名；你自己在原本那個終端機分頁打 `/exit`，sampan 等它結束後在 tmux 接回同一段對話，然後進去 |
| 改名 | `e` | tmux 與登記表一起改，agent 照常跑；id 與資料夾歸屬不變 |
| 設別名 | `L` | 設（或清掉）這個 session 的別名；不動 tmux、不動 id，下次啟動時才套用到 Claude 的名稱與 Remote Control |
| 換帳號繼續（例如額度用完） | `P`（只有 Claude） | 列出 profile 讓你選，確認後 claude 結束、用新的 profile 在同一個目錄接回同一段對話；新帳號第一次進這個目錄時自動信任（規則同 `m`）。已停止的 session 直接用新 profile 接回。新 profile 沒裝原本有的 plugin 時會先列出來，但照樣可以換。卡在額度選單、等不到 claude 結束時，sampan 不亂按鍵，會請你自己按 Esc 再打 `/exit`，之後再按 `P` 一次。標記 2 個以上、或游標在資料夾列上按 `P`，是一次換好幾個（見「常見情境」） |
| 換工作目錄 | `m` | 用選目錄畫面挑新目錄（從它現在的目錄開始；那個目錄已經不在時，從 `[ui] start_dir` 開始，和 `n` 一樣），確認後 agent 結束、在新目錄接回同一段對話 |
| 這件事做完了 | `r` | 閒著的 session 會先問「會停掉 X 並標成 retired」，按 y 才停（停成功才標記）；忙的不動（印「忙，沒動」）；已停止（沒有 tmux session）的直接標記；tmux 讀不到時拒絕、什麼都不改；有 tmux session 但沒有讀得到的 agent（只剩 shell、停在信任提示）的交給 `sampan retire` 判斷，拒絕時會說原因。之後不會出現在接回清單、不收訊息。retired 但還在跑的那一列，卡片寫「retired・執行中」（黃字），再按一次 `r` 就補停 |
| 從登記表移除一個不用的 session | `X`（只有已停止或 retired 的列） | 在畫面底部問確定（之後不會再列出，也不會被 `R` 接回）；移除後印出手動接回的指令。對話紀錄不會刪，舊的登記表留在 `history/` |
| 看各帳號的額度、改名、停用、新增、裝狀態列 | `o` | 開帳號畫面，見下面「帳號管理」。清單上方會有每個帳號一行（`名稱 N 個執行中・5h …・週 …（時間）`） |
| 看派工、取消還沒送出的 | `D` | 列出派工（編號、從、給、狀態、建立時間、原因，新的在上）；游標移到排隊中的按 `x`，在畫面底部問確定後取消；已送出、等回覆的按 `x` 問確定後不再等回覆，結果是「寄件者已取消」（訊息收不回）；已結束的只會說明為什麼不能取消。沒有派工時只顯示「沒有派工」。有排隊或等回覆的派工時，清單下方會多一行 `派工：N 排隊、M 等回覆（D 看清單）`；畫面開著時 sampan 每 3 秒在背景推進這些派工（送出、讀回覆、補發完成或失敗通知）；離開畫面時若正好在送，會等它送完（最多約 35 秒，畫面會寫「等派工送完再離開…」） |
| 管理 plugin 與 marketplace 來源 | `p` | 進到 plugin 管理畫面，見下面「plugin 管理畫面」 |
| 立刻存一次登記表 | `w` | 平常每 5 分鐘會自動存（畫面底部的按鍵說明放不下就沒列，照樣能用，按 `?` 看全部） |
| 更新 sampan | `U`（有新版時按鍵說明上面會出現「有新版 v…（目前 …），按 U 更新」） | 在畫面底部問確定，跑 `uv tool install --reinstall git+<更新來源>@v<最新版>`（更新來源是 `SAMPAN_REPO`、設定檔的 `[update] repo`，都沒有就是 GitHub），輸出顯示在訊息區；成功後自動重新開啟 sampan 回到清單，失敗就留在清單。不知道有新版時，`U` 會先當下重新查一次（不看快取）；仍是最新版（或查不到）只會告知，不會問；要重新安裝請用 `sampan update --force` |

**選目錄畫面**（`n`、`m`）：左邊是目前目錄底下的資料夾，右邊是「最近用過」的目錄（登記表裡用的 session 多的在前），游標那個目錄裡已經有 session 時會列出來；終端機不到 100 欄時只顯示左邊。

| 鍵 | 作用 |
|---|---|
| ↑↓ | 移動 |
| → 或 Enter | 進入游標那個資料夾（Enter 在 `..` 上 = 上一層） |
| ← 或 Backspace | 上一層 |
| 空白 | 選「目前這個目錄」（標題列顯示的那個） |
| `+` | 在目前目錄新建資料夾並進入 |
| `/` | 直接打路徑（`~` 可用；`n` 時目錄要已存在，`m` 時不存在會建立） |
| Tab | 切到右邊「最近用過」，在那裡 Enter／空白 直接選那個目錄 |
| `.` | 顯示／隱藏 `.` 開頭的資料夾 |
| Esc | 取消 |

選到家目錄 `~` 本身時會再問一次（建議用專案目錄）。`sampan ui --plain` 仍是直接打路徑。

**新版提示**：`sampan` 開啟時在背景查 GitHub 上最新的版本 tag（結果快取 6 小時，畫面開著時過期會再查；沒網路就不提示），有新版才顯示提示、按 `U` 更新。`--plain` 只看快取、在開頭印一行；每 5 分鐘的自動存檔不檢查。

## plugin 管理畫面

在清單按 `p` 進來（`--plain` 也有，用輸入編號）。這裡管的是各 profile 的 plugin 與 marketplace 來源；改的內容會一起寫回 `config.toml`，所以設定檔與實際安裝不會分家。**打開畫面不會連網**；只有按 `r`、`u`、`U`，或確認儲存時才會執行 `claude` 指令（連到 GitHub 等來源）。

**兩層**：第一層是 plugin 清單（名稱、狀態：最新／有新版／未裝／不一致），右邊（窄螢幕在下面）是資訊卡，列出來源、各 profile 目前的版本與狀態。游標那個 profile 不能改時，資訊卡會寫原因（例如「目錄不存在」、「來源不同：…」）。按 Enter 進到第二層：每個 profile 一個勾選框，空白勾選或取消，勾完按 `s` 儲存，`q` 或 `Esc` 返回（有改動時會問「放棄變更？(y/N)」）。

| 鍵 | 作用 |
|---|---|
| ↑↓、`1`–`9`、`/` | 移動、跳到那一列、依名稱搜尋 |
| Enter | 進到第二層，選要裝在哪些 profile |
| `r` | 檢查新版：查各來源最新的版本（會連網），之後狀態會標「有新版」 |
| `u` | 更新游標那個 plugin，不另外問：先更新它的 marketplace，再在每個有裝它的 profile 更新；不會新裝或移除任何東西 |
| `U` | 全部 plugin、全部 profile 都更新；因為會動到每個 profile，先問「全部 plugin、全部 profile 都更新？(y/N)」 |
| `a` | 新增 plugin：從已下載的 marketplace 目錄挑，或按 `i` 自己輸入 `plugin@marketplace` |
| Tab | 在「plugin」與「來源」兩個分頁間切換（`--plain` 用 `t`） |
| `q` | 返回清單 |

**儲存**：在第二層按 `s` 會先列出「將會：」要做的每一件事，每一行都寫明 profile（例如 `+ 安裝到 work（…）`、`− 從 work 移除`），再問「確定？(y/N)」，按 `y` 才執行。安裝與移除用 `--scope user`，只動 user scope。

- **設定檔備份**：只有設定檔真的被改寫時，才先備份成 `config.toml.bak-<時間>`（同一次儲存最多一份）；全部失敗就沒有備份。設定檔其他部分（註解、排版）一個位元組都不動。儲存時會重新讀磁碟上的設定檔，所以你在畫面開著時手動改的內容不會被蓋掉。
- **部分失敗**：某個 profile 的指令失敗，其他 profile 照常完成；設定檔只改指令成功的那幾個 profile，失敗的會列出來（「… 沒有改（設定檔也沒動那幾個 profile）」）。
- **重開才生效**：安裝或移除成功後（在來源分頁移除來源而順便解除安裝了 plugin，也一樣），畫面會說哪些 profile 有幾個 session 要重開（「要生效需重開 …：按 R 立刻重開，其他鍵稍後」）。按 `R` 才會重開（stop 後 restore）；不按就不會動，畫面會提醒「稍後要生效：sampan stop --profile <p> 後 sampan restore」。sampan 自己所在的 pane、忙碌中的 session 絕不重開，會列在「這些還在跑舊版，處理後再重開：名稱（原因）…」，稍後用 `sampan stop --profile <p>` 加 `sampan restore`。只更新設定檔清單、沒有真的安裝或移除時，不需要重開。worktree 裡的 session 一樣會送 `/exit`；如果 Claude 接著問要不要保留 worktree（只有那次執行是它自己建立 worktree 時才問），sampan 不替你選，原因會寫「在問要不要保留 worktree」，請進去選「Keep worktree」再 `sampan restore`。

**來源分頁**（Tab）：列出 marketplace 來源，每個來源有一個狀態：

| 狀態 | 意思 |
|---|---|
| 一致 | 設定檔與各 profile 裝的來源相同 |
| 來源不同 | 同名 marketplace 在某個 profile 指向別的來源；那個 profile 的框不能勾，資訊卡寫出對方的來源 |
| 清單外 | profile 裡有，但設定檔 `[marketplaces]` 沒有；只能移除 |
| 沒用到 | 設定檔有，但沒有 plugin 用它 |

在這個分頁按 `a` 新增來源（問 `owner/repo` 或 git 網址），第二層勾選要加到哪些 profile，儲存時一併寫進 `[marketplaces]`。`u` 對游標那個來源，在每個有它的 profile 跑 `marketplace update`；`U` 對全部來源（先問）。從某個 profile 移除來源時，如果那個 profile 的設定檔清單還列著用它的 plugin，會被拒絕（資訊卡寫「清單還有 N 個 plugin 用它（先在 plugin 頁移掉）」），要先到 plugin 頁移掉那些 plugin，否則一次儲存會悄悄把它們解除安裝。

**為什麼網址裡不能放 token**：sampan 會把來源寫進設定檔，也會原樣傳給 `claude`（指令列與日誌都看得到）。帶帳號或 token 的網址會被拒絕（「網址裡不要放帳號或 token，認證交給 git 的 credential helper」）。私有的 repo 請先設好 git 的 credential helper，來源寫乾淨的網址即可。

**操作紀錄**：畫面上的訊息區只留最後一次操作的結果。真正執行了的操作，它印出的訊息都記在狀態目錄的 `actions.log`（預設 `~/.local/state/sampan/actions.log`，`SAMPAN_STATE_DIR` 可改；只有你讀得到），每行開頭是時間和操作名稱，例如 `[plugin 存檔 …]`、`[重開]`、`[接回]`、`[接手]`、`[new …]`、`[stop]`、`[move …]`、`[來源 …]`、`[forget …]`、`[switch …]`、`[資料夾]`。儲存、`u`／`U`、`r`、來源的新增移除與更新、`R` 重開的每一步（包括「還在跑舊版」的名單）、`X`／`sampan forget`、`P`／`sampan switch`、`R`／`sampan restore`／在已停止的那一列按 Enter 接回（先記選了哪些）、`A`／`sampan adopt` 接手、`n`／`sampan new`、`s`／`sampan stop`、`m`／`sampan move` 都會記，這些操作途中遇到啟動提示（信任目錄等）時你選了什麼也會記（一個操作裡帶著另一個時，例如重開裡的停止與接回，記在外層的名稱下）；`--dry-run` 不記；`sampan doctor` 會列出檔案位置和最後一筆的時間；預覽、「確定？」和取消的操作不記。網址裡的帳號、GitHub token 和 `…TOKEN=` 這類寫法會先遮成 `***`。檔案超過 1 MB 時，舊的會改名成 `actions.log.1`。

腳本或排程不要用這個畫面，繼續用 `sampan plugins sync`（見「指令一覽」）。

## 帳號管理

一個 profile 就是一個帳號（Claude 的設定目錄，或 Codex 的 `CODEX_HOME`）。清單最上方每個使用中的帳號一行：`名稱 N 個執行中・5h 42%・週 18%（17:20）`，括號裡是那筆額度讀到的時間；最多每 60 秒更新一次。額度的來源：Claude 要先裝狀態列（見下面）才有資料；Codex 讀它最新一份 rollout 檔裡的紀錄。sampan 不讀帳號憑證、也不為了額度連網。

**額度警告**：任一項用到 80% 起，帳號行改成 `⚠ 週 85%（10/27 09:10 重置）・5h 40%`（最緊的一項排最前面，括號是重置時間）；用完是 `⛔ 5h 已用完（08:28 重置）・週 73%`。

**Codex 常駐服務**：Codex 的額度、session 狀態與對話清單，在 Codex 常駐服務（app-server，用 `codex remote-control start` 啟動）有跑時直接問它，唯讀、單次最多等 3 秒，每 30 秒一次，額度也存起來供之後使用；沒在跑時額度退回讀最新的 rollout 檔，`sampan doctor` 會提示「Codex 常駐服務沒在執行」，主畫面原本放「Codex 其他對話」的位置改成一行「Codex 常駐服務沒在執行（codex remote-control start）」。打開 `sampan` 畫面時若常駐服務沒在執行，會在背景自動跑一次 `codex remote-control start`（`[ui] codex_auto_start = false` 關掉），畫面顯示「正在啟動 Codex 常駐服務…」或失敗原因（「找不到 codex 指令」只在清單裡有 Codex session 時才顯示）；每次開畫面只試一次，只在 `sampan` 畫面，`status`、`doctor`、`restore` 不會啟動。有常駐服務時：
- tmux 裡的 Codex session 的狀態欄用它的即時狀態（等核准與等輸入都顯示 `waiting`，另有 `working`、`idle`、`error`）。
- 主畫面下方多一段「Codex 其他對話（24 小時內）」，狀態用等你核准、等你輸入、錯誤、執行中、閒置、未開啟：常駐服務知道、但不是 tmux session 的對話（多半在 Codex Desktop 開的），最多 10 列，只能看，不能進入或操作（按 Enter 只提示「到 Codex Desktop 操作」）。

Codex session 的 context 用量（超過模型上限 80% 標 ⚠）讀自 rollout 檔，不需要常駐服務。

按 `o` 開帳號畫面：

| 鍵 | 作用 |
|---|---|
| ↑↓ | 移動 |
| `r` | 改名（只改設定檔與登記表，目錄不動；該帳號有 session 在跑時拒絕） |
| `d` | 停用／恢復。停用會問 y/N |
| `f` | forget：把已停用的帳號從設定檔拿掉，連同登記表裡它的 session |
| `i` | 幫游標那個 Claude 帳號裝狀態列（已接上時不動作；移除用 `sampan statusline uninstall`） |
| `a` | 新增帳號 |
| `q` | 返回清單 |

**指令**（`--plain` 與腳本用）：

| 想做的事 | 指令 |
|---|---|
| 列出所有 profile | `sampan profile list`（類型、目錄、帳號、使用中／停用、執行中的 session 數） |
| 帳號管理 | `sampan profile list｜add｜rename｜disable｜enable｜forget`（`add <名稱> [--dir D] [--codex]`），見「帳號管理」；ui 裡按 `o` |
| 讓 sampan 看到 Claude 額度 | `sampan statusline install｜uninstall [--profile P] [--yes]`，見「帳號管理」 |
| 新增 Codex 帳號 | `sampan profile add <名稱> --codex`（建立 `~/.codex-profiles/<名稱>` 並用 `codex login` 登入）；`--dir` 同上 |
| 改名 | `sampan profile rename <舊> <新>` |
| 停用／恢復 | `sampan profile disable <名稱>`、`sampan profile enable <名稱>` |
| 從設定檔拿掉 | `sampan profile forget <名稱>`（只有已停用的；同時移除登記表裡它的 session） |

**停用**：停用的帳號不出現在清單與選單、不能開新 session、`sampan plugins sync` 跳過它；`sampan restore` 遇到屬於它的列不會接回，並說明原因（`sampan profile enable` 後就可以）。預設的 profile 不能停用。有 session 在跑的 profile 不能改名、停用或 forget，先 `sampan stop`。

**sampan 從不刪目錄。** forget 只是把帳號從設定檔和登記表拿掉，目錄與裡面的對話都還在，並印出手動接回的指令。要真的刪掉一個帳號的目錄，自己來，順序是：

1. `sampan profile disable <名稱>`，再 `sampan profile forget <名稱>`。
2. 看目錄裡有沒有連到別處的捷徑（`projects/`、`commands/` 常是 symlink，指向其他 profile 共用的資料）：`find <目錄> -maxdepth 1 -type l -ls`。
3. 只刪目錄裡面的東西；對 symlink 只刪捷徑本身，不要跟進去刪它指向的地方。確認無誤後才刪目錄。

**設定檔裡的樣子**：見[設定檔格式](reference.md)。`[profiles.<名稱>]` 多了 `agent = "codex"` 和 `disabled = true` 兩個鍵。舊的 `[codex]` 設定在記憶體裡會被當成一個隱含的 Codex profile；第一次執行 `sampan profile rename`／`disable`／`enable`／`forget`／`add --codex`（或在 `o` 帳號畫面做同樣的事）時，才轉成 `[profiles.<名稱>]` 寫進去（訊息會印出它的目錄）；整個 `[codex]` 表會被移除，自訂的 `[codex] home` 成為新 profile 的 `config_dir`。新增 Claude profile（`sampan profile add` 不加 `--codex`）和 `sampan init` 不會轉換。設定檔裡只要有任何 `agent = "codex"` 的 profile，`[codex]` 就整個不再作用（`add --codex` 會順手拿掉留下的 `[codex]`）。`[codex] enabled = false` 表示不用 Codex（沒有 Codex profile）；forget 掉最後一個 Codex profile 時 sampan 會寫入這一行。

**Codex 多帳號還不支援**：目前不能替新 session 挑 Codex 帳號，也不能在 Codex 帳號之間切換；sampan 用第一個使用中的 Codex profile。有不只一個 Codex profile 時，所有執行中的 Codex session 都算在第一個使用中的 Codex profile 名下（登記表、帳號行的執行中數字都是）。另外 Claude 與 Codex 的對話格式不同，不能互相切換（`P` 只在 Claude 帳號之間換）。

### 狀態列（讓 sampan 知道 Claude 的額度）

Claude Code 只在狀態列指令的輸入裡提供 5h／週額度，所以要讓 sampan 看到額度，要把它接在狀態列上：

- `sampan statusline install [--profile P] [--yes]`：對每個使用中的 Claude profile（或只指定的）改它的 `settings.json` 的 `statusLine`。你原本已有狀態列指令時，會包成 `<sampan> statusline -- sh -c '<原指令>'`，原指令的輸出照舊顯示；沒有時 sampan 自己印一行（模型・目錄・context・額度）。改之前先列出會怎麼改並確認（`--yes` 不問），並備份成 `settings.json.bak-<時間>`，只動 `statusLine` 這個鍵；`settings.json` 不是合法的 JSON 物件時拒絕。`sampan init` 也會問要不要裝。
- `sampan statusline uninstall [--profile P] [--yes]`：還原成原指令（原本沒有就拿掉這個鍵）。
- 原指令是在 `sh` 下執行的（Linux 上通常是 dash，不是 bash），所以 bash 才有的寫法（`[[ ]]`、陣列、`<(…)` 等）要自己改成 `bash -c '…'`。
- **專案層的 `.claude/settings.json`／`settings.local.json` 若有 `statusLine`，會蓋過使用者層的設定**，那個專案裡的 session 因此不經過 sampan，不會記下額度。要在該專案也記，得自己把專案層的指令同樣包起來，或拿掉它。
- 額度記在狀態目錄的 `usage/<profile>.json`（只有你讀得到）。`sampan doctor` 會回報每個 Claude profile 的狀態列有沒有接上、最近一筆額度。

## 常見情境

**每天開工**：打 `sampan`，Enter 進到要做的那個。要做新的事就按 `n`。

**做到一半想先收起來**：在清單上按 `s`。之後要繼續，移到那一列按 Enter，會接回同一段對話並進去。

**關機或重開機**：關機前可以先 `sampan stop`（所有閒置的 agent 正常結束；忙碌中的不動，會告訴你；輸入框有字的、有 `/loop` 預約的也不停，會說原因，預約不會被丟掉）。重開機後打 `sampan`，按 `R`，確認勾選的，就一個個接回原本的對話。sampan **不會自己接回**，一定要你按。macOS 上，Claude 的登入資訊可能同時有兩份：鑰匙圈一份、`.credentials.json` 一份。Claude 先用鑰匙圈那份（帳號是你的使用者名稱），鑰匙圈打不開時才用檔案那份，用到哪份就更新哪份。所以檔案比較新是正常的：在 SSH 的 shell 裡跑 claude（包括 sampan 的 doctor、plugins 指令）就會更新檔案那份。要擔心的是鑰匙圈那份很久沒人用：它可能已經失效，用到它時那個 profile 就會變成未登入（Remote Control 也連不上）。`sampan doctor` 看到同一個 profile 有兩份時，鑰匙圈那份超過 7 天沒更新才出 ⚠（7 天是推估值，Claude 沒有公開登入閒置多久會失效），處理方法是在桌面開的終端機、不進 tmux，跑 `sampan claude <profile>` 再 `/login`；其他情況只出 ℹ️。鑰匙圈裡同名、但帳號不是你的那份（例如用別的使用者身分跑過 Claude 留下的），Claude 不會用，doctor 不拿它判斷，只用 ℹ️ 列出來並附上刪除指令，要不要刪由你決定。sampan 不讀登入內容，只看鑰匙圈項目的屬性和兩份的修改時間。

**在 tmux 外的終端機（任何終端機程式）開了好幾個 Claude，想統一管理**：打 `sampan`，按 `A`。

**agent 一啟動就問問題**（Claude 的「信任這個資料夾？」、Codex 的更新、信任目錄、hooks 審查）：`n` 開新的、在已停止的那一列按 Enter 接回一個時，sampan 送出啟動指令就直接帶你進 tmux，問題在那裡自己回答。`R` 一次接回好幾個、`m` 搬目錄時，sampan 會把問題和選項顯示在訊息區，游標預設在「進去自己操作」。挑一個選項（↑↓ 加 Enter，或直接按編號），sampan 只把你選的那個送過去，接著問下一個；選「進去自己操作」就進到那個 session 自己處理；Esc「先不管」，最後的結果會列出停在提示的 session。sampan 不會替你選。`sampan new`、`sampan restore` 在終端機裡直接執行也會用編號問一樣的問題（非互動的腳本、排程則完全不看、不按）。

**在 tmux 裡要回到清單**：按 `Ctrl-q`（`[ui] detach_key`，只在 sampan 管的 session 裡有效）或 detach（預設 `Ctrl-b d`）就會回到 sampan 的清單；按 `q` 才離開 sampan。也可以在 tmux 裡開一個專門放 sampan 的 session 或 pane：在那裡選了之後會切過去，sampan 留在原處，切回來看到的還是清單。

**Remote Control 的名稱不對（手機 app 的列表顯示舊名稱）**：接回舊對話時，Claude 會沿用舊的 Remote Control 連線和舊名稱。所以只要 profile 開了 Remote Control，sampan 在每次啟動後（接回／`R`、重開／`S`、換帳號、搬目錄、接手）都會做一次「RC 校正」：Claude 回來、Remote Control 連上之後（sampan 看 session 檔的 `bridgeSessionId` 有沒有值，不是畫面上的字），輸入框是空的就打 `/rename <別名>`：手機的列表跟著改名，不斷開、不走選單、列表不多一筆；session 檔的名稱變成別名（或畫面出現 `Session renamed to:`）才算成功。session 檔裡沒有 `bridgeSessionId`（舊版或格式變了）就走舊的做法當後備：打 `/remote-control`，確認游標停在「Disconnect this session」才按 Enter，再打 `/remote-control <別名>`，這條路 app 的 RC 列表會多一個新項目（舊的離線）。每次都做、不先判斷名稱對不對。`new` 不做（新對話一開始就是對的名稱）；在 sampan 自己那個 pane 裡原地接回時 sampan 已先結束，也做不了。畫面上單按 Enter 接回一個 session，會等接回與校正做完（通常幾秒，Remote Control 連不上時最多約 20 秒，畫面會顯示「RC 校正中」）才帶你進去；等待時按的鍵不算數。認不得畫面時 sampan 按 Esc 離開，印出 `RC 校正沒做：<原因>`，其他動作不受影響。要修一個現有 session 的名稱：`sampan restart <名稱>`（畫面上 `S`）會重載 context；只想改 Remote Control 名稱、不重開 Claude 的話用 `sampan rc <名稱>`（0.21，見下）。兩個指令 agent 都可以在自己的 shell 對**別的** session 跑（自己的 pane 與忙碌中的會略過）。手動做法：`/remote-control` → Disconnect this session → `/remote-control <名稱>`。

**連線很慢時方向鍵偶爾變成別的鍵（已知限制）**：方向鍵送出的是 Esc、`[`、`A` 三個字元，連線很慢時可能分好幾次到。主畫面上 `[` 不是任何鍵，所以它之後 3 秒內來的 `A`～`D`、`H`、`F` 都還算方向鍵的一部分（等待時畫面照常更新）。其他畫面（勾選清單、外掛、設定）只等 1 秒，再晚才到的 `A`、`D` 會被當成一般鍵：最壞是開了接手（`A`）或派工（`D`）畫面，按 `q` 回去就好。這些畫面不能再等更久，否則真的按 Esc 的時候會覺得卡住。

**只校正 Remote Control 名稱、不重開（0.21）**：`sampan rc <名稱…>`、`sampan rc --all`、`sampan rc --profile <p>`。對**正在跑、閒著、profile 開了 Remote Control** 的 Claude session，直接在它的畫面裡做「斷開 → 以別名重新連線」，不重載 context、不吃額外記憶體；改完別名後用它一次補上（已停止的 session 下次接回就會自動套用，不需要）。忙的、已停止的、Codex、profile 沒開 Remote Control、sampan 自己的 pane 都略過，最後依原因列出名稱。一次一個、依序做，每個動手前再看一次它忙不忙；輸入框裡有字就不按任何鍵，印出 `RC 校正沒做：輸入框有字`。`--all`／`--profile` 先印計畫並在終端機問 `確定？(y/N)`；沒有終端機（agent 執行）要加 `--yes`，agent 只在使用者要求批次時才可以加。`--dry-run` 只列計畫、不按鍵。結尾一行 `校正 a、略過 b、失敗 c`，有任何失敗結束碼 1；認不得的畫面按 Esc 離開，並把最後 40 行畫面寫進本機的 `actions.log`（不印出來）。**注意**：每校正一個，手機 app 的 Remote Control 列表就多一筆新的（舊的那筆變離線），所以只想改幾個就指定名稱，不要整批重跑。

**Claude Code 升級後 sampan 會不會認不得畫面（0.22）**：sampan 讀 Claude Code 畫面上的字來判斷輸入框是不是空的、停在哪個選單、Remote Control 選單在哪，新版改了字就可能失效（2.1.330 把 Remote Control 選單底下的提示改了，校正就沒做成）。`sampan doctor` 現在每種在跑的 Claude Code 版本印一行：sampan 查證過的版本（程式裡的 `verified.py`：目前 2.1.287、2.1.311、2.1.330、2.1.332）是 ✅；比查證過的最新版還新的是 ⚠️，說明畫面判斷可能失效（認不得時 sampan 一律不按鍵、不貼，不會亂動，但可能送不出訊息或校正不了名稱），先 `sampan update`，還是不行就回報這個版本；舊一點但不在名單的只是 ℹ️。版本讀的是每個執行中 session 自己的 session 檔（所以還跑著舊版的 session 也看得到），沒有 session 在跑才執行 `claude --version`。只提醒，不擋任何動作。

**給 session 一個好認的別名**：`sampan alias <名稱> "RC 校正 一"`（畫面上 `L`），清掉用 `--clear`。別名只在下次啟動時套用，所以改完再 `sampan restart <名稱>` 就會出現在 Remote Control 列表。agent 在 `[mcp] confirm` 開著時不能自己改別名。

**每個 session 用自己的模型（0.20）**：在 Claude 裡打 `/model` 會改整個 profile 的預設。要讓某個 session 用自己的模型（例如 PM 用 Opus、開發用 Sonnet）：`sampan model <名稱> sonnet[1m]`，清掉用 `--clear`，只打 `sampan model <名稱>` 看這個 session 的、只打 `sampan model` 列出所有設了的。設了之後，sampan 每次啟動這個 session 的 Claude（新開、接回、`sampan restart`／`S`、換 profile、搬目錄、`send --restore` 接回）都會帶 `--model <模型>`，只影響這個 session，**不寫 profile 的 `settings.json`**，也不動同一個 profile 的其他 session。沒設就跟以前一樣（用 profile 的設定）。改完不會換掉正在跑的，要 `sampan restart <名稱>` 才套用。模型字串 sampan 不認得也不驗證，原樣交給 Claude（只擋空白、控制字元、超過 100 字、開頭是 `-`）；Claude 不認得的話它啟動時會自己報錯，把模型改對再接回。開新 session 時：`sampan new <名稱> <目標> <目錄> --model sonnet[1m]`（MCP `new_session` 也有選填 `model`）。Codex 沒有這個設定（拒絕）。agent 在 `[mcp] confirm` 開著時不能自己用指令改模型（讀取可以）。`sampan status` 在至少一個 session 設了模型時多一欄「模型」；MCP `list_sessions` 每列有 `model`；畫面上的卡片也會顯示，畫面上不能改（用指令）。降版前：設過模型的 session，舊版 sampan 讀登記表會拒絕（不會覆蓋檔案），先 `sampan model <名稱> --clear`；沒設過的不受影響。

**把整個資料夾的 session 換到另一個 profile**：`sampan switch --folder 客戶/甲 team-b --from main --yes`（或 `sampan switch 名稱1 名稱2 team-b`；畫面上標記多個、或在資料夾列按 `P`）。`--from` 只換目前在那個 profile 的（別人的跳過），`--dry-run` 先看。忙碌或等人、Codex、retired、worktree、自己所在的 pane、已經在目標 profile 的都會跳過，最後用一張表列出每個 session 的結果；對話 id 不變。**`--no-launch`（0.19）**：只搬已停止的 session——搬逐字稿、改登記表，不啟動（執行中的跳過）；一次搬很多個、又不想同時接回、吃光記憶體時用，之後哪個要用再 `sampan restore` 或 `send --restore`。

**升級到 0.17、資料格式與降版**：第一次跑 0.17 的任何指令時，派工自動從 `dispatches.json` 搬進 `dispatches.db`（sqlite；`dispatches.json` 留下一個空殼），先把原檔備份到狀態資料夾的 `backup-0.17-<時間>/`（不會被刪），搬完逐筆比對，不一致就丟掉資料庫、原檔不動；中途被打斷可以接著做。登記表與資料夾的升級（0.15：登記表版本 3、資料夾版本 2，備份在 `backup-0.15-<時間>/`）照舊。遷移失敗時只有派工相關的指令停用（結束碼 2），其他指令照常。`sampan migrate --dry-run` 在複本上試做、印出差異；`sampan doctor` 顯示資料版本與最近備份。**升級後每個 session 都要重開一次**（`S` 或 `sampan restart`）：還在跑舊版 `sampan mcp serve` 的 session 讀不懂新的登記表與派工資料庫，它的 sampan 工具會失敗，重開也順便做 RC 校正；`sampan update`、畫面按 `U` 之後，以及 0.16 升上 0.17 後第一次在終端機跑的指令（或打開的 sampan 畫面：寫在訊息區；agent 透過 shell 跑的指令與 `sampan claude`／`sampan codex` 不算，留給下一個），會印一次提醒哪些 session 要重開，還有 Codex 要再跑一次 `sampan mcp install`（新的 `resend` 要新的工具表）。**降回 0.16**：先用 0.17 跑 `sampan migrate --revert`（把還留著本文的派工寫回 0.16 讀得懂的 `dispatches.json`，還在一起貼送或已被取走、正在處理的寫成失敗「降版時還在處理，請重送」；資料庫改名留著，並加上降版標記），再降版（`--revert` 會印出重裝 0.16 的指令）；降版之後 0.17 的派工相關指令會拒絕並說「已降回 0.16 格式」，要再升級就跑 `sampan migrate`。0.16 下一次寫入派工時，會照它自己的規則刪掉完成超過 7 天的（最多留 200 筆）。要降回 0.14：先降到 0.16，在 0.16 跑 `sampan migrate --revert` 再降（別名與 id 不會留下，再升級時會重新產生）。舊版 sampan 讀到新格式的檔案會拒絕而不是弄壞它。**保留多久**：完成超過 90 天（`[dispatches] keep_days`）的派工清掉本文，留下那一列和編號；不再有 7 天、200 筆的上限。

**多台機器**：`machine.toml` 在 `config.toml` 旁邊，記這台機器的 id 與名稱（預設是去掉 `.local` 的主機名稱）。`sampan machine` 看，`sampan machine --name X` 改名（id 不變；agent 在 confirm 開著時不能改）。MCP `list_sessions` 會回傳最上層的 `machine`，每個 session 帶 `id`、`alias`、`machine`。跨機器引用的寫法 `<機器 id>:<session id>` 目前只有定義，還沒有功能用它。

**不想用全螢幕畫面**（例如在腳本或很窄的終端機）：`sampan ui --plain` 用輸入編號，打 `/文字` 可搜尋（只有一個符合就直接進去，多個會列出編號讓你挑）；每個動作也都有獨立指令，見下面「指令一覽」。

## 指令一覽

每個動作也都有獨立指令，適合腳本或想直接打指令的時候。

| 情境 | 指令 |
|---|---|
| 看狀況 | `sampan status`、`sampan doctor`（第一行是 sampan 版本與最新版）。有 retired 的 session 時 `status` 多一欄「登記」（`active`／`retired`，retired 但還在跑的寫 `retired ⚠` 並在表尾列出）；「狀態」欄只講有沒有在跑，沒有 retired 時輸出和以前一樣 |
| 看同時執行的數量與記憶體 | `sampan limits [calibrate]`（唯讀）；`sampan status` 表尾也有一行。見「數量上限與記憶體紅燈」 |
| 更新 sampan | `sampan update [--yes] [--force]`：當下查最新版（不看快取），有新版就問要不要更新；`--force` 已是最新也重新安裝；`--yes` 不問。不需要設定檔，更新完直接結束 |
| 互動畫面 | `sampan`（等於 `sampan ui`）：見上面「怎麼用」。tmux 裡選了會切過去、sampan 留在原 pane；tmux 外會在前景 attach，detach 後回到清單。`sampan ui --plain` 改用輸入編號，規則相同 |
| 開新的工作視窗 | `sampan new <名稱> <claude:profile｜profile｜codex> <目錄>`（名稱不要用 `.`、`:`、換行或控制字元，也不能是「終端機」或以「未登記的 session」開頭；`rename`、`adopt` 同規則） |
| 以某個帳號開 claude／開 codex | `sampan claude [profile] [claude 參數…]`（不帶 profile 會列選單；第一個字不是 profile 也不是 `-` 開頭會報錯，不會當成提示詞送出）、`sampan codex` |
| 存下目前每個 session 的對話 id | `sampan save`（排程每 5 分鐘也會跑） |
| 讓 agent 正常結束（先收起來，要用時再 restore） | `sampan stop [名稱…] [--profile <p>] [--force] [--keep-tmux] [-v]`：結束後若那個 tmux session 只剩這一個 pane，就一起關掉；有其他視窗或 pane 則保留。停之前會先存檔，已停止的只給數量（`存檔：已停止 7（-v 看清單）`），警告照樣全部列出；`-v` 列出每一個。Claude 的輸入框有還沒送出的字會拒絕（不清掉它）；session 有 `/loop` 預約、`/exit` 遇到「Background work is running」時，sampan 選 Stay 並讓這次停止失敗，預約還在（`restart`、`switch`、`move`、`retire` 同樣） |
| 重開指定的 session | `sampan restart <名稱…>`：閒置的先停再背景接回原對話（不會把你帶進去），已停止的直接接回；忙碌中的、sampan 自己所在的 pane、retired 的略過，並在最後列出名稱與原因。全部都不能重開時回傳 1 |
| 只校正執行中 session 的 Remote Control 名稱 | `sampan rc <名稱…>`、`--all`、`--profile <p>`、`--dry-run`、`--yes`：不重開 Claude；忙的、已停止的、Codex、沒開 Remote Control 的、sampan 自己的 pane 略過並列出原因；有失敗結束碼 1 |
| 重開機後接回 | `sampan restore [名稱…] [--all] [--dry-run] [--over-limit]` |
| 接手在 tmux 外（例如終端機程式的分頁）跑的 claude／codex | `sampan adopt [--dry-run]`（或 ui 按 A）：列出 tmux 外的 claude／codex（目錄、最後活動、最後一句話），勾選後逐一問 session 名稱；你自己在原視窗 `/exit`（Codex：`/quit`），sampan 等它結束後才在新的 tmux session 接回同一段對話並登記。sampan 不對原視窗按任何鍵；判斷不出對話 id 或 profile 的不能選（Codex：新開的要先送出第一個 prompt、剛 `codex resume` 的要先送一則訊息，sampan 才認得出是哪段對話） |
| 改 session 名稱 | `sampan rename <名稱> <新名稱>`（或 ui 按 e）：tmux session 與登記表一起改，agent 照常執行、不送任何按鍵。名稱不能含 `.` 或 `:` |
| 設／清別名 | `sampan alias <名稱> <別名>`、`sampan alias <名稱> --clear`（或 ui 按 L）：別名下次啟動時套用 |
| 設／清／看模型 | `sampan model <名稱> <模型>`、`sampan model <名稱> --clear`、`sampan model [<名稱>]`：下次啟動時套用，只影響那個 session |
| 設／看送訊息前的 context 門檻（0.39） | `sampan ctx limit <名稱> <數字｜300k｜--clear>`、`sampan ctx role <名稱> <標籤｜--clear>`（只有你自己在一般終端機能改）、`sampan ctx show [<名稱>]`（唯讀）：門檻取值順序是該 session 自己的 → 標籤對 `[ctx.roles]` → `[ctx] limit`，見 `docs/reference.md` 的 `[ctx]` |
| 這台機器的 id 與名稱 | `sampan machine [--name X]` |
| 資料格式升級／降版 | `sampan migrate [--dry-run｜--revert]`：平常第一次跑 0.17 就自動做（先備份）；`--dry-run` 只試做看差異；`--revert` 把派工寫回 0.16 的格式，降到 0.16 前跑 |
| 好幾個 session 換 profile | `sampan switch <名稱…> <profile>` 或 `sampan switch --folder <路徑> <profile>`，可加 `--from <profile>`、`--dry-run`、`--yes`、`--no-launch`（ui：標記多個或資料夾列按 P）。見「常見情境」 |
| session 換 profile（換帳號）繼續同一段對話 | `sampan switch <名稱> <profile> [--dry-run]`（或 ui 按 P）：執行中的照 `sampan move` 的流程在原目錄、用新 profile 接回；已停止的改登記表後直接接回（加 `--no-launch` 就只改登記表、不接回）。逐字稿在新 profile 讀不到時（各 profile 的 `projects/` 沒共用）會**搬**過去而不是複製，永遠只有一份；新 profile 已經有同一段對話的逐字稿時不動，請你先決定留哪份。Codex 沒有 profile，不適用 |
| session 換到別的工作目錄 | `sampan move <名稱> <目錄>`（或 ui 按 m）：結束 agent、在新目錄接回同一段對話、自動信任新目錄（只在提示顯示的路徑就是新目錄時）、更新登記表。目錄不存在會建立；忙碌中、worktree、自己的 pane 不動 |
| 某個 session 以後不用重開 | `sampan retire <名稱> [--no-stop] [--dry-run] [--force]`（0.27 起）：閒著的**先停掉**（送 /exit、等它結束、關掉 tmux session）**成功了才標成 retired**；忙的（`busy`／`working`／`waiting`、在問 worktree、多個 agent、sampan 自己所在的 pane）拒絕，結束碼 1，什麼都不改；已停止的只標記；tmux 讀不到時拒絕（結束碼 2）。`--no-stop` 只標記、不停（舊行為；之後它「retired 但還在跑」，`sampan status`、`sampan doctor` 會警告）；`--force` 停的時候逾時再送 SIGTERM（同 `stop --force`），等 agent 結束後關掉 tmux session 並標記（忙的照樣拒絕）；`--dry-run` 只印會做什麼。再跑一次 `retire` 就補停「retired 但還在跑」的。恢復：`sampan activate <名稱>`（只改標記，並印下一步：已停止的要 `sampan restore`；profile 已停用會提醒先 enable）。對 retired 的 session 打 `sampan restore <名稱>` 會說「<名稱> 是 retired（已停止）；先 sampan activate <名稱>」；`send` 對 retired 的也拒絕（不論在不在跑），出口是 `activate`。`sampan new` 遇到登記表已有同名的 session 會拒絕（要用那個名字先 `sampan forget`）。完整的狀態組合表見[session 生命週期](lifecycle.md) |
| 把沒在跑的 session 從登記表移除 | `sampan forget <名稱>… [--dry-run]`（或 ui 按 X；可一次給多個名稱，逐一處理，有一個失敗其他照做）：只限已停止或 retired 的（還在 tmux 裡的先 `sampan stop`）；ui 裡會先問確定。移除後印出手動接回的指令；對話紀錄永遠不刪，移除前的登記表留在 `history/` |
| 整理 session 的資料夾 | `sampan folder list｜add <路徑>｜rename <路徑> <新名稱>｜rm <路徑>｜move <名稱或路徑>... <目的｜/>`，見「資料夾」 |
| 傳訊息給一個 session | `sampan send <名稱> <訊息｜-> [--raw] [--wait] [--timeout 秒]`，見「傳訊息給 session」 |
| 同一則訊息送給好幾個 session | `sampan send-batch <名稱…｜--folder 路徑> -m <訊息｜-> [--raw] [--restore] [--wait] [--timeout 秒]`，見「傳訊息給 session」 |
| 看／找／取消／重送派工 | `sampan dispatches [--all] [--by-target]`、`sampan dispatches show <編號> [--wait 秒]`、`sampan dispatches search [關鍵字] [--from 名稱] [--to 名稱] [--since 日期] [--until 日期] [--state 狀態] [--limit 筆數]`、`sampan dispatches inbox <session>`、`sampan dispatches cancel <編號>`、`sampan dispatches resend <編號>`，見「傳訊息給 session」 |
| 讓 agent 用工具傳訊息 | `sampan mcp serve`（MCP server，由 agent 啟動），見「讓 agent 用 sampan」 |
| 看各 profile 的 plugin 版本 | `sampan plugins status`（互動管理在 ui 按 `p`） |
| plugin 有新版／拿掉 plugin | 改 `config.toml` 後 `sampan plugins sync`（給腳本用，仍然可用）；`sampan plugins sync --prune --dry-run` 先看要移除什麼 |
| 帳號管理 | `sampan profile list｜add｜rename｜disable｜enable｜forget`（`add <名稱> [--dir D] [--codex]`），見「帳號管理」；ui 裡按 `o` |
| 讓 sampan 看到 Claude 額度 | `sampan statusline install｜uninstall [--profile P] [--yes]`，見「帳號管理」 |

多數會動到 session 的指令都有 `--dry-run`。plugin 換版後，要把該 profile 的 Claude session 整個重開才會生效（stop 後再 restore）。

## 資料夾

session 可以放進資料夾（多層用 `/`，例如 `客戶/甲`）。資料夾只是整理顯示用：建、改名、刪、搬資料夾都不會停掉、忘記或改動任何 session，也不動登記表；資料放在狀態資料夾的 `folders.json`（格式見 reference）。

**在 `sampan` 畫面上**：每一層先列 session、再列子資料夾，都依名稱排（沒放進資料夾的 session 在最上面）；資料夾列用粗體青色，session 列照舊；游標移動到最後一列再往下會回到第一列，第一列往上會到最後一列；「Codex 其他對話」照舊在最下面。資料夾列長這樣：`▾ 客戶 (12)`（括號是底下各層 session 的總數），收合時是 `▸`，後面接各燈號的數量（`　2 等人　1 執行中`，是 0 的不顯示，展開或收合都顯示）；session 依層數縮排。游標在資料夾列時，右邊的資訊卡是路徑、session 數、各狀態的數量和能按的鍵，沒有預覽。

| 鍵 | 在 session 列 | 在資料夾列 |
|---|---|---|
| Enter | 照舊：進去（已停止的先接回） | 收合／展開（記在 `folders.json`） |
| → ／ ← | ← 跳到它所在的資料夾列 | 展開／收合；已收合時 ← 跳到上一層的資料夾列 |
| 空白鍵 | 勾選 | 勾選資料夾 |
| `g` | 把勾的 session 和資料夾（沒勾就是游標那一列）包進一個新資料夾：問名稱，建在它們最深的共同上層 | 同左 |
| `f` | 把勾的（或游標那一列）搬進資料夾：從清單挑，最上面是「（最外層）」和「新資料夾…」 | 同左（整個資料夾一起搬，清單裡沒有它自己和它的子層） |
| `e` | 照舊：改 session 名稱 | 改資料夾名稱 |
| `X` | 照舊：從登記表移除 | 刪除資料夾：問一次 y，裡面的子資料夾和 session 往上移一層，不會停掉 |
| `s`、`S` | 照舊：停、重開 | 停、重開底下所有 session（包括收合起來看不到的；確認行會全部列出） |
| `n` | 新 session 放進游標所在的資料夾 | 新 session 放進這個資料夾 |

- 名稱不能空白、不能有 `/`；同一層已經有同名的時候會問「同一層已經有「X」，合併進去？(y/N)」。
- `g`、`f`、`e`、`X` 做完標記就清掉；每一次都記在 `actions.log`（`[資料夾]`）。
- `folders.json` 壞掉（讀不了、不是 JSON、版本不認得）時清單照樣平坦列出全部 session，畫面底部提示一次「資料夾設定讀不到：…，先照原樣列出」；這時資料夾按鍵只回「資料夾設定壞了，修好或刪掉 folders.json 再試」，不會覆寫壞檔。
- `sampan ui --plain` 照樹的順序列出，名稱前面加資料夾路徑，不能收合；`S` 一樣先問 y。資料夾的整理請用下面的 `sampan folder …`。

**終端機指令**：

- `sampan folder list`：印出樹，資料夾 `▾ 名稱/`（`▸` 是收合的），session 縮排在下面；不在任何資料夾的 session 在最外層。
- `sampan folder add 客戶/甲`：建資料夾，缺的上層一起建。
- `sampan folder rename 客戶/甲 乙 [--merge]`：只改最後一段；同層已有同名時要加 `--merge` 才合併。
- `sampan folder rm 客戶`：刪掉資料夾，裡面的 session 與子資料夾搬上一層（不問，也不會動到任何 session）。
- `sampan folder move s1 客戶/甲 開發 [--merge]`：最後一個是目的（`/` 是最外層），前面的可以是 session 名稱或資料夾路徑；不能把資料夾搬進它自己裡面。
- `sampan new <名稱> <目標> <目錄> --folder 開發`：開成功才放進資料夾（沒有就建）；Codex 已經開好、只是還沒登記（結束碼 1）也算開成功。
- `sampan rename`、`sampan forget`、`sampan profile forget` 會一併更新資料夾裡的名稱；`folders.json` 壞掉時這些指令照常完成，只多一行警告。`folders.json` 壞掉時資料夾指令一律拒絕（結束碼 2）、不覆寫它；修好或刪掉再試。

## 數量上限與記憶體紅燈（0.28）

同時跑太多 agent 會把機器的記憶體耗盡（一個 Claude 連同它底下的 MCP 行程約 0.4–0.5 GB）。sampan 兩層都管，**沒寫 `[limits]` 也照預設生效**：

- **數量上限**：`auto` ＝ 這台機器的 RAM 推出來的數字（16 GiB 是 16，經驗值）。預設只**警告**：超過時新開照常成功，印「已超過上限（17／16）」與可以先停的 session；`[limits] count_mode = "block"` 才會拒絕。現有的 session 不會被停。
- **記憶體紅燈**：壓縮或 swap 偏高**而且正在寫出 swap**、或兩者同時偏高、或寫出停止後 10 分鐘內仍偏高、或可用記憶體 <15%。紅燈時所有會**增加**執行中數量的動作都被拒絕：`new`、`restore`、`restart` 裡本來停著的、停著的 `switch`、`move`／`switch` 在 agent 已結束時、`send --restore`（派工排隊「排隊等額度」，有空位自動繼續，0.39 起每 5 分鐘再看一次，最多等 30 分鐘）、畫面 Enter 接回；`restart`、`plugins sync` 剛停掉的、agent 在跑的 `move`／`switch` 是「取代」，照常放行（紅燈下一個一個接回）。有 `[limits.owners]` 時每位擁有者紅燈下保底 3 個。
- **sampan 從不代你停 session**。被拒絕或警告時會列最多 5 個「可以先停」的：閒著、沒有未結案派工、不是 `*-pm`、你的（沒寫 `[limits.owners]` 就分不出誰的，會明說並不列）。
- **硬要開**：在你自己的終端機加 `--over-limit`（`new`、`restore`、`restart`、`move`、`switch`），或在畫面上被擋後按 `y`（「仍要開？(y/N)」）。agent 呼叫（含 MCP）、脫離終端機的背景指令（nohup 等）不能越過，直接被拒（要 stdin 和 stdout 都是終端機）；如果是你在 Claude 的 `!` 裡跑的，請改在畫面上按 `y` 或另開終端機。agent 在自己開的 tmux pane 裡跑（`tmux run-shell`、開新視窗）擋不住。這是防誤用的護欄，不是安全邊界：手動開的 `claude` 或改設定檔都繞得過去，繞過去開的照樣被計數。
- 全部關掉：`[limits] max_sessions = 0` 加 `pressure_guard = false`（`status` 表尾也不印）。

**右下角的資源列**（`[ui] resource_bar`，預設開）：`◆ 壓縮 39% │ swap 3.6G │ 負載 3.6 │ 執行中 21/16!`。總燈只看記憶體（綠／黃／紅；紅＝新開會被擋）；負載只上色；數量超過寫 `21/16!`（警告色，不會變紅）；`?` 是讀不到或讀數超過 15 秒。窄的終端機有短的寫法（100／70／50 欄），`?` 說明頁有各欄意思。背景每 5 秒讀一次記憶體、每 15 秒數一次 agent（數字不新鮮時改用清單自己的數字並標 `?`），5 分鐘沒按鍵都改 15 秒，離開 sampan 或終端機消失就停。`--plain` 在每次列清單前印一行。

`sampan limits` 印目前的讀數、上限怎麼算出來的、誰在哪個擁有者、生效的是預設值還是設定檔；`sampan limits calibrate` 多印校正用的原始讀數。門檻（壓縮 >40%、swap ≥45%、寫出 >1000 次／分）來自有限的幾次實測，跑一陣子後依 `actions.log` 裡 `[limits]` 開頭的行（寫出速率超過門檻一半時才記）調整。

## 傳訊息給 session

`sampan send <名稱> <訊息>` 把一則訊息交給一個執行中的 session（訊息寫 `-` 就從 stdin 讀，多行、引號、`$` 都照原樣）。sampan 先建一筆「派工」，對方開頭會先看到一行來源：`〔sampan 轉送｜來自 終端機｜派工 7f3a｜直接回覆文字即可，sampan 會帶回〕`（提醒對方用文字回覆，sampan 會把回覆帶回來）。agent 用它的 shell 工具跑 `sampan send` 時，來源寫那個 session（或「未登記的 session」），不會冒充「終端機」；送給自己照樣拒絕。

- 只送給 sampan 登記表裡、狀態是執行中的 session；找不到、沒在執行、送給自己都會拒絕（結束碼 2），不猜。
- **Claude**：收件者的 sampan MCP 有有效心跳時改按門鈴（見下面「門鈴與取信」）；沒有才貼全文：對方閒著（`sampan status` 的活動是 idle）**而且輸入框是空的**，才用 tmux 貼上整則訊息再按 Enter。對方在忙、在等你回答、畫面停在選單或提示、輸入框裡有人打了一半的字（「對方輸入框有未送出的字」）、畫面在 tmux 捲動模式（「對方畫面在捲動模式」）→ 不送、繼續排隊，不會清掉別人的草稿。輸入框裡 Claude 自己的灰字建議（例如剛跑過的 `/compact` 用灰字建議再打一次，或它猜你下一句要回的「1. 要 2. 下一個PR做」）算空的；送出時打的字會蓋掉建議。按 Enter 後 sampan 會再看幾次輸入框（約 3 秒，這段時間派工清單是鎖著的）：提示行開頭還是 sampan 貼的那段字、畫面也不在捲動模式，才再按一次 Enter（不會重貼）；還是沒送出就標成失敗（「已貼進輸入框但沒按到 Enter…」），請自己去那個 session 看。畫面看不懂或已經換成別的東西時不會再按任何鍵。
- **排隊上限**：派工建立（重送的從重送那一刻起算）30 分鐘後還在排隊、而且最後一次的原因是畫面用不了（選單或提示、輸入框有未送出的字、捲動模式、看不出是否閒著）或 `codex queue` 出錯，就標成失敗（「排隊 30 分鐘還送不出去（最後一次：…）」），要通知的照樣通知發派工的 session。只是在等對方（對方正在忙、在等使用者回應、沒在執行、還沒有對話編號）的沒有上限，照舊等到可以送。
- **Codex**：用 `codex queue` 交給它的對話，Codex 自己排在目前這輪之後。0.17.0 的 Codex 收件者一律收全文（沒有門鈴），而且同一個 Codex 的第二則要等第一則答完才送（以前會馬上 `codex queue` 進去）。`codex queue` 逾時（30 秒）算「可能已送出，請確認」的失敗，不會再送一次。
- **門鈴與取信（Claude 收件者，0.17）**：收件者的 sampan MCP 有有效心跳（每個 `sampan mcp serve` 最多每 30 秒寫一次，2 分鐘內有效）時，sampan 不貼全文，只在對方輸入框輸入一行 `〔sampan 門鈴 <碼>〕你有 <N> 則新訊息（來自 <名稱> <數量>、…）。請呼叫 mcp__sampan__inbox_take 一次取完、全部看完再動手；每則做完用 mcp__sampan__reply 回一次（那是最終回覆，不要用來報進度）。工具沒載入時先用 ToolSearch 找 sampan。`。對方 agent 呼叫 `mcp__sampan__inbox_take` 一次取走全部（依時間順序），每則做完用 `mcp__sampan__reply` 回一次；這一輪結束（要連續兩次看到對方閒著）時還沒回的，sampan 拿那一輪最後一段文字補上（整段補給）。取信與回覆不經 sampan 核准；對方在 plan mode 時，Claude 會先問要不要允許 `inbox_take`（除非已加進允許清單），之後通常不呼叫 `reply`（把 plan mode 當唯讀），答案就由那一輪最後一段文字補上（整段補給）；Claude Code 自己要不要問權限，看 `sampan mcp install --allow-inbox`：沒允許時，門鈴會卡在權限提示，派工寫「對方停在權限提示（可能是 inbox_take 沒允許）」。沒有有效心跳（MCP 沒載入、版本低於 0.17、換了對話）就照舊貼全文，原因寫「對方沒有可用的 sampan MCP，改用貼全文」；對方閒著、門鈴之後那一輪已結束卻沒取信（或門鈴按了 15 秒後還不在對方逐字稿、也不在輸入框裡）→「門鈴沒人應，改用貼全文」；對方閒著或已停止時，門鈴最多等 10 分鐘。`sampan doctor` 會列出沒有有效心跳的 Claude session。**限制**：在 subagent 裡呼叫 `inbox_take`，收據寫在 subagent 的逐字稿裡，sampan 看不到主對話這一輪結束，那幾則會變成「已取走，這一輪結束卻沒有回覆」；請在主對話裡取信。 **終端機 `sampan send` 沒帶 `--wait`**：收件者自己的 `sampan mcp serve` 會處理寄給它的信（門鈴沒人應就標成沒人應；取走並已回覆的，連續兩次看到閒著就結案；寄件者只通知一次），但它不會對自己的畫面打字。所以門鈴沒人應時，貼全文要等下一個推進的人：`sampan` 畫面、`sampan dispatches`，或之後任何一次寄給那個 session 的 send；在那之前這則顯示排隊中，原因「門鈴沒人應，改用貼全文」。之後的信不會被它擋住。
- **同一個收件者的訊息一起送**：排給同一個收件者的訊息（不論誰寄的）依時間順序一起送，一次只有一個送達；貼全文時最前面加一行說明，請對方每則用 `〔回覆 <派工id>〕` 開頭分段回覆，sampan 依行首的標記把回覆切給各則（少了標記的拿整段）。直接送（`raw`）留在原位、不併。這時後面的派工會寫「排在前面的派工還沒送完」。
- **送前先看對方的 context（0.39）**：agent 送訊息（MCP `send`／`send_batch`／`resend`，或 agent 自己在 shell 跑 `sampan send`）前，sampan 會量對方（執行中的 Claude）目前的 context。超過門檻（預設 250k，PM 這類標籤 400k，見 `[ctx]`）時，預設只警告：照送，MCP 回傳多一個 `warning`、CLI 印一行 `⚠`。`[ctx] mode = "block"` 時改成不送、不建派工，回「對方 context 約 NNNk，超過 LIMITk」。**人在終端機送的不檢查**；給 `/clear`、`/compact` 的直接送不檢查；Codex 對象與已停止的對象不在這裡檢查（已停止的有接回的 context 規則）；下級送給自己已確認的直屬上級永遠只警告。量不到就放行。警告或拒絕的文字會點名該找誰（上游 session，沒有就找 owner）。`tree.json` 讀不到就當沒有 tree（沒有上游 session；block 模式下子→父也照一般判斷），送訊息本身不會因此失敗。**本機頻道（`local_channel_send`）與另一台機器來的 `機器/session` 訊息也照同一套檢查**（寄件者一律當 agent，沒有「終端機」這個標示）：warn 照送並在回傳帶 `warning`；block 時本機頻道回 `other：…`，`機器/session` 的收件端拒收（原因文字最多 100 字）；hub 重送一則已收下的訊息不會被誤拒。hub 頻道（`channel_send`）0.39.0 不檢查。**上游會（晚一點）知道**：警告或擋下時，對象在已確認 tree 上方最近一個執行中的 session 會收到一則提醒。它不是訊息（不建派工、不響門鈴）：上游在**下一次 `inbox_take`** 看到（放在收據前面一段，沒有新訊息時也有；不計入「N 則」、不用回），`list_sessions`／`dispatch_result` 也會帶 `ctx_alerts`；看過就消失，沒看過 2 小時後過期。沒有這樣的 session 時改通知 owner 的 `[notify.<owner>]` 指令（要通過 `sampan notify test` 且沒過期；同一對象 30 分鐘一次；約等 5 秒）。都沒有人時，`sampan doctor` 會列出「沒有人收到的 context 警告」。通知文字不含訊息內容。個別門檻與標籤用 `sampan ctx limit`／`sampan ctx role` 設（只有人能設），`sampan ctx show` 看現在用什麼。
- **重送**：`sampan dispatches resend <編號>`（MCP `resend`，要核准）把失敗、已取消或已回覆的派工放回隊伍：編號、舊的回覆段落和原本的建立時間都留著，對方對舊送達的遲到回覆只記成歷史。跟 `cancel` 一樣，`confirm` 開著時 agent 從 Bash 跑會被拒絕。取消已經到對方那裡的訊息（已取走、已貼全文）：原因寫「寄件者已取消」。
- 最多送一次：按鍵或 `codex queue` 之前紀錄就先寫成已送出，sampan 送到一半被砍掉也不會重送（那筆之後會變「找不到回覆」）。
- 回覆只認**這則訊息**：在對方的逐字稿找到這則訊息，取它之後、對方回到閒著時的最後一段回答。對方中途 `/clear`、換了對話或被停掉 → 派工變「失敗」並寫明原因（例如「找不到回覆」），不拿別段文字充數。對方沒回這則就有人打了下一則（例如按 Esc 中斷後繼續打字）→「對方沒回這則就換了下一則」；這輪結束了卻沒有回覆文字 →「對方這輪結束了，但沒有回覆文字」。
- 不帶 `--wait`：試送一次，印出派工編號就結束（排隊中也是結束碼 0）；之後由 `--wait` 的指令、`sampan dispatches show`、MCP 工具或開著的 `sampan` 畫面接著推進（沒人盯時派工停在原狀態，下次有人盯再接著做）。
- `sampan dispatches show <編號> [--wait 秒]`：推進一次（帶 `--wait` 就最多等那麼久），印出狀態、原因與**完整回覆**。沒帶 `--wait` 送出的，用它看回覆。`--wait` 只能跟 `show` 一起用，其他用法會報錯。
- `--wait`：每 2 秒看一次，對方回完就把回覆印到 stdout（結束碼 0）；失敗印原因（結束碼 1）；超過 `--timeout`（預設 600 秒）印「還在做，派工 <編號>」（結束碼 124），派工照樣留著；按 Ctrl-C 也一樣留著（結束碼 130）。
- `sampan dispatches` 列排隊中與等回覆的派工（編號、從誰、給誰、狀態、建立時間、原因）；`--all` 連已回覆、失敗、取消的一起列；`--by-target` 依收件者分組，列排隊數、等回覆數與心跳。`sampan dispatches show <編號>` 另外印細分狀態、每一段回覆（工具回覆、標記分段、整段、整段補給）與每次送達。`sampan dispatches search [關鍵字]` 找派工：關鍵字是字面比對（找本文與回覆；本文已清除的只能用其他條件找）；`--from`、`--to`（可重複）認名稱、別名或 id；`--since`、`--until` 是 `YYYY-MM-DD`、台北時間，`--until` 含當天；`--state` 認 queued、sent、done、failed、cancelled，或細分狀態（rung、taken、unanswered…）；最新的在前，預設 50 筆（`--limit 0` 全部）。`sampan dispatches inbox <session>` 看某個 session 的收件匣：排隊、已按門鈴、已取走沒回覆各幾則、心跳、最後一次門鈴和最近 20 則。`sampan dispatches cancel <編號>` 取消還沒送出的；已送出、等回覆的不再等回覆，結果是「寄件者已取消」（訊息已在對方那裡，收不回）。
- 開新 session 時一起送：`sampan new <名稱> <目標> <目錄> --message <訊息｜->`（`-` 從 stdin 讀）。訊息當作 agent 啟動時的第一個 prompt（`claude "$(cat <檔>)"`、`codex "$(cat <檔>)"`），所以資料夾信任等啟動提示照常先問，答完才送出；同時建一筆狀態直接是「已送出」的派工，之後照一般派工看回覆；新 session 還沒被認出來（還在開、停在信任提示、Codex 還沒有對話）時不判失敗，原因寫「對方 session 還在啟動」。下指令的不會收到完成通知，用 `sampan dispatches show` 看。沒帶 `--message` 時行為跟以前完全一樣。
- **直接送（`--raw`、MCP `send` 的 `raw=true`）**：不加「〔sampan 轉送…〕」標頭，原文照送，所以 Claude 的內建指令（例如 `/compact`、`/context`）會當指令執行（帶標頭的訊息不會）。限制：只限 Claude（給 Codex 的拒絕：「直接送目前只支援 Claude」）；必須單行、以 `/` 開頭、最長 500 字、不能有控制字元（Tab、Esc…）。每次都要核准，規則跟 `send` 一樣（MCP 每次問、Codex `approval_mode = "prompt"`、`confirm` 開著時 agent 從 Bash 跑會被拒絕）。sampan 不替它按任何鍵，只貼上再按 Enter。
  - 怎麼算做完：對方回到閒著、逐字稿裡看得到這個指令之後，有回覆文字（例如 skill）就帶回；沒有就是「指令已執行（沒有文字回覆）」，派工 `done`。`/clear` 之後對方換了新對話 → `done`，回覆「對方換成新對話（編號前 8 碼）」，不算找不到。
  - 指令打開了選單（例如不帶參數的 `/model`）→ 派工 `failed`：「指令打開了選單，請自己到那個 session 處理」。sampan 不按 Esc 或方向鍵，選單留給你處理。
- **對方已停止時先接回（`--restore`、MCP `send`／`send_batch` 的 `restore=true`，0.18）**：預設照舊，不是執行中就拒絕。帶了 `--restore`，對方是「已停止」（不是 retired、不是停在信任提示）時，派工照樣建立，排隊；接回由背景做，呼叫端立刻拿到派工編號：先照 `sampan restore` 的規則接回**同一段對話**（登記表原本的 profile，不換；對話或目錄找不到就失敗，不開新對話），等它啟動、閒下來，Remote Control 的 profile 再做一次名稱校正，然後才照一般派工送出。接回會多吃記憶體，所以**同時最多接回 2 個 session**，其餘寫「排隊等接回（同時最多 2 個）」，輪到才開（這種等待沒有 30 分鐘上限）。同一個停著的對方有好幾則 `--restore` 的派工只接回一次。接回出狀況，派工標「失敗」並寫明原因：接回後停在信任提示（sampan 不替你按，到 `tmux attach -t <名稱>` 處理後用 `resend` 重送）、120 秒內沒閒下來、agent 又結束了、接回指令送出時 sampan 被結束了（不重複開）、找不到逐字稿等。retired 的不接回，提示先 `sampan activate`；`--restore` 不能跟 `--raw` 一起用。接回後第一則訊息通常沒有門鈴（心跳還沒有），會貼全文。MCP 的 `send` 馬上回傳；接回與等待由寄件者那邊的 `sampan mcp serve` 背景推進（`wait=true` 也一樣）。終端機下指令 `sampan send --restore`／`send-batch --restore` 沒有背景可以接手，所以指令會**等到訊息送出或接回失敗**（最久約 5 分鐘）才結束，期間印出在等什麼。沒位置（超過數量上限、記憶體紅燈）時，0.39 起每 5 分鐘才再看一次：指令照樣等著，印出「… 排隊等額度（…）；約 N 分鐘後再看」（帶 `--wait` 時也會印），等不到就在上面的最久時間到時結束，訊息留在排隊（30 分鐘的排隊上限照舊，終端機結束後沒人再推進，之後由 `sampan dispatches` 看、用 `resend` 重送）。`sampan restore`、`sampan restart` 不走這條，不受影響。
- **接回時改用另一個 profile（`--profile`、MCP `send`／`send_batch` 的 `profile`，0.19）**：要搭配 `--restore`（單獨帶會被拒）。預設不變，用登記表原本的 profile 接回；帶了 `--profile X`，對方「已停止」時，接回前先照 `sampan switch` 的規則換過去：逐字稿搬到 X（各 profile 的 `projects/` 沒共用時）、登記表**永久**改成 X，再用 X 的帳號啟動。只適用已停止、active 的 Claude session：執行中而且不在 X 的（請用 `sampan switch`）、retired、Codex、不存在或已停用的 profile 都拒絕（送批次時列在「跳過」）；對方本來就在 X 就當沒帶。同一個停著的對方已有排隊中的接回派工要用另一個 profile，這則會被拒（接回只有一個 profile）。換 profile 或接回失敗：派工 failed 並寫原因；登記表若已改成 X 就維持 X，不回滾（跟 `sampan switch` 一樣）。換帳號有人核准才算數：MCP 每次都會跳核准畫面，`profile` 參數看得到；沒有「預設接回 profile」這種全域設定，是故意的。
- **批次送**：`sampan send-batch 甲 乙 丙 -m 訊息`（或 `--folder 客戶/甲`，含子資料夾；名稱與 `--folder` 擇一，訊息寫 `-` 從 stdin 讀）把同一則訊息送給好幾個 session，也可加 `--raw`、`--restore`（已停止的也送：排隊、接回後再送，見上面「對方已停止時先接回」；加 `--profile` 見上面「接回時改用另一個 profile」）、`--wait`（等整批做完，逐筆印出回覆）、`--timeout`。只送給「執行中而且閒著」的；忙的、等人的、已停止的（帶 `--restore` 除外）、找不到的，還有 `--raw` 給 Codex 的，一律**不排隊**，列在「跳過」並附原因（單一 `send` 遇到忙的才排隊；批次是一次掃過去，排隊的反而會在對方做完後突然插進來）。每筆各是一筆派工，共用批次編號 `b` 加 4 碼，例如 `b7f3a`。`sampan dispatches show` 不收批次編號，看各筆要用各自的派工編號。
- 送出、送達、取消都記在 `actions.log`（`[send]`、`[cancel]`），每行最後標出是哪個 sampan 寫的（`〔sampan 0.13.3，pid 12345〕`，版本是那個 process 啟動時載入的；畫面、每個 agent 的 MCP server 和指令都會推進派工，升級後還在跑舊版的也看得出來）。排程的 `sampan save` 永遠不送、不推進派工。

## 讓 agent 用 sampan

`sampan mcp serve` 是一個 stdio MCP server：agent（Claude Code、Codex）透過它的工具 `list_sessions`、`send`、`send_batch`、`new_session`、`dispatch_result`、`cancel_dispatch`、`resend`、`folder_move` 傳訊息給其他 session、開新 session、看回覆、重送、把 session 放進資料夾，規則跟 `sampan send` 一樣；收件那一端用 `inbox_take`、`reply`（見上面「門鈴與取信」）。用 `sampan mcp install` 把它登記到每個啟用的 Claude profile 與 Codex（`sampan mcp uninstall` 移除，兩者都有 `--dry-run`，也都可用 `--profile <名稱>` 只處理指定的 profile，可重複），裝好後重開該 profile 的 session 才看得到工具。**升級到 0.17 後，要先重開 session（畫面按 `S`），它們的 sampan 工具才能再送派工、看回覆**：派工搬進資料庫了，`dispatches.json` 變成版本 3 的空殼，還在跑的舊版 `sampan mcp serve` 會拒絕它（說出不認得的版本、什麼都不寫）；重開之前，別人送訊息給它會改用貼全文。Codex 要再跑一次 `sampan mcp install`，補上 `resend`、`inbox_take`、`reply` 的工具表。

- 預設 `[mcp] confirm = true`：會動作的工具（`send`、`send_batch`、`new_session`、`cancel_dispatch`、`folder_move`、`resend`）每次都由 agent 自己的權限詢問問你。sampan 在這些工具上標記「需要使用者互動」，Claude Code 每次呼叫都會跳自己的權限提示（終端機每次都問，auto／bypass 模式也問，沒有「不再詢問」；Remote Control 照官方文件應該會顯示完整的權限提示、不給一鍵核准，但還沒在手機上實測過）；Codex 靠 `approval_mode = "prompt"`，`sampan mcp install` 會替你寫進 Codex 的 `config.toml`（先備份）。提示裡看得到工具與完整參數；不同意就回「不要」，要改訊息就請 agent 改了再送。看狀態的工具永遠不問。
- 失敗就關：`confirm = true` 時，這些會動作的工具只給確定會先問人的 client（`claude-code`、`codex-mcp-client`）用，其他 client 會被拒絕（「這個 client 不會先問使用者；要用請在 config 設 [mcp] confirm = false」），不是由 `claude`／`codex` 直接啟動的 `sampan mcp serve`（例如從 shell 灌 JSON-RPC 進去）也被拒絕（只看行程名稱，可被假冒，見下方「做不到的事」）；`codex exec` 在 approval policy 為 `never` 時這些會動作的工具會被 Codex 拒絕（已實測），不會不問就執行；Codex 的 sampan 工具沒設成每次詢問時也拒絕（「Codex 的 sampan 工具沒設成每次詢問（<路徑>）：跑 sampan mcp install」）。
- `confirm = true` 時，agent 從 Bash 跑 `sampan send`、`sampan send-batch`、`sampan new … --message`、`sampan dispatches cancel`、`sampan dispatches resend` 會被拒絕（結束碼 2，「agent 請改用 sampan MCP 的工具（會先問使用者）；要讓 agent 直接用指令，在 config 設 [mcp] confirm = false」）；人在終端機跑照舊。
- **取信不用每次按允許（`--allow-inbox`）**：`inbox_take`、`reply` 不經 sampan 核准，但 Claude Code 對 MCP 工具自己有權限提示；沒允許的話，收到門鈴的 agent 會停在提示上等你。`sampan mcp install --allow-inbox` 在各 Claude profile 的 `settings.json` 的 `permissions.allow` 加上 `mcp__sampan__inbox_take`、`mcp__sampan__reply`（先備份成 `settings.json.bak-sampan-<時間>`，其他設定原樣保留）；不帶旗標、在終端機跑 `sampan mcp install` 時會問一次「讓 agent 取信和回覆不用每次按允許？(y/N)」，沒有終端機就不加。`sampan mcp uninstall` 會拿掉這兩條。`sampan doctor` 說每個 profile 取信要不要按允許。Codex 的 `config.toml` 在 `confirm` 開著時，這兩個工具寫成 `approve`（不問）。
- **頻道（0.33，跨人）**：`channel_list`、`channel_send` 讓接上頻道的 Claude session 和別人的 agent 傳訊，不逐則核准；接上只能由本人在終端機 `sampan channel join`。原本的 `send` 不變、也送不到頻道目標。詳見 [hub.md](hub.md)。
- **本機頻道（0.34，同一台機器）**：`local_channel_list`、`local_channel_send` 讓接上本機頻道的 Claude session 和這台機器上另一個 session 傳訊，不逐則核准；加入只能由本人在終端機 `sampan local-channel join`，同意只是防呆。與 hub 頻道互斥。詳見 [hub.md](hub.md)。
- 改 `[mcp] confirm` 之後：Claude 在 MCP server 重啟時才讀到（開新 session，或 `/mcp` 重新連線）；Codex 要再跑一次 `sampan mcp install`。
- 做不到的事：這擋不住自己對 tmux pane 打字的 agent（`tmux send-keys`）。Claude Code 的 sandbox 可以擋，但 sampan 不替你設定。上層行程檢查只看名稱，擋得住單純灌 JSON-RPC 的 agent，但名稱可以假冒（`exec -a claude`、叫 claude 的連結），所以跟 `tmux send-keys`、改 `[mcp] confirm` 一樣，擋不住刻意繞過 sampan 的 agent。
- `send` 不等的話馬上回派工編號；對方做完時 sampan 往呼叫者的 session 送一行通知（`〔sampan：<對方> 已回覆派工 <編號>，用 sampan 工具 dispatch_result 看內容〕`，會按 Enter），失敗時也送一行（`〔sampan：給 <對方> 的派工 <編號> 失敗：<原因>〕`），同意派工就算同意這則通知。同一個呼叫者同時有好幾則通知要收時，合成一行送（`〔sampan：b 已回覆派工 a1b2、c3d4；給 d 的派工 e5f6 失敗：<原因>；批次 b7f3a 完成：…；用 sampan 工具 dispatch_result 看內容〕`），不會一則一則各開一輪。對方 Claude 的狀態是 `shell`（這輪結束了、背景還有 shell 工作在跑）時照樣送。`wait=true` 最多等 60 秒，等到就連回覆一起回。
- `send` 的 `profile`（要搭配 `restore=true`）：接回時改用這個 profile，永久改登記表（同 `sampan switch`）；核准畫面看得到。
- `send` 的 `restore=true`：對方已停止時先接回再送（預設 `false`，接回會多吃記憶體）；核准畫面看得到 `restore`。接回與等待在背景做，工具馬上回派工編號；失敗時派工標 `failed` 並寫原因。不能跟 `raw` 一起用。
- `send` 的 `raw=true` 是直接送（上面「直接送」的規則：只限 Claude、單行、`/` 開頭、最長 500 字），所以 agent 現在可以請另一個 session 執行 `/compact`；核准畫面看得到 `raw` 和完整指令。
- `send_batch`：參數 `sessions`（名稱清單，核准時看得到每個收件人）、`message`、`raw`、`restore`（已停止的也送，規則見上面「對方已停止時先接回」）、`profile`（搭配 `restore`，已停止的改用這個 profile 接回）、`wait`（最多 60 秒）。只收名稱，要依資料夾挑就先用 `list_sessions` 看每個 session 的 `folder`。一次呼叫只核准一次。跳過的（不是執行中而且閒著、`raw` 給 Codex）不排隊，列在結果的 `skipped`（每筆 `session`、`reason`）。整批都做完（成功、失敗或取消）才往呼叫者送**一則**通知（`〔sampan：批次 b7f3a 完成：2 完成、0 失敗、1 跳過，用 dispatch_result 看〕`），不再各筆通知。`dispatch_result` 的 `id` 也收批次編號，回整批；那裡的 `skipped` 是**數字**（跳過幾個），`send_batch` 回的 `skipped` 才是清單。`cancel_dispatch` 不收批次編號，要取消請逐筆用派工編號。
- 呼叫者不是 sampan 管的 session（例如不在 tmux 裡）→ 工具照樣能用，只是收不到完成通知，自己用 `dispatch_result` 查。
- 工具的參數與回傳見 [reference](reference.md#sampan-mcp-serve-的工具)。

## restore 的規則

`sampan restore` 是整個工具裡最保守的一步：

- **不會自動執行**：沒有任何排程或 hook 會呼叫它，只有你手動下指令。
- **逐一確認**：先列出可接回的 session。最後一次存檔時的 tmux server 已經不在（重開機、server 被關掉）時，預設勾選「那次存檔時在跑的」；server 還是同一個、或沒有存檔紀錄時，預設勾選「active 而且最近 `recent_days` 天內有動過」的。標題會寫用的是哪一條。retired 與太久沒動的不勾。`--all` 勾選全部可接回的，仍會先確認。沒有終端機時（腳本、agent 的 shell）：帶名稱就直接接回，不帶名稱會報錯（結束碼 2）。`sampan stop` 停完會再存一次檔，所以還有別的在跑時刻意停掉的不會被當成「在跑」；全部都停掉再重開機時，它們就是最後在跑的那批，會被勾選。
- **一個一個接**，每個都用原對話：`claude --resume <id>`、`codex resume <id>`。
- **不送任何訊息**，也不在提示畫面替你按任何東西：停在啟動提示時，只有在 `sampan` 畫面或互動終端機裡由你選了選項，才送那一個選項（見「常見情境」）；信任提示只有 `sampan move` 在路徑完全相等時才會自動按。沿用既有的 shell pane 時，只會先送一個 `C-u` 清掉那一行還沒送出的輸入，再打接回指令。
- 確認時直接按 Enter（或輸入 `y`）接回預設勾選的；輸入編號改選；`q` 取消。
- **找不到原對話就跳過**，不會改開一個新對話頂替。
- tmux server 還沒起來也可以：restore 會自己建 session；登記表裡的名稱已經有 shell pane 就沿用。

## Codex 注意事項

- Codex 啟動時可能出現更新提示（「Update now」）或「Hooks need review」。sampan 不替你回答，會把它們轉到 sampan 的畫面讓你選（見「常見情境」）；非互動執行時就停在那裡等你。要減少打擾：更新提示選「Skip until next version」（不要選 Update now，它會直接跑 npm 安裝），hooks 審查處理一次（信任或不信任）；關閉啟動時檢查更新的選項請看 Codex 的設定文件（`~/.codex/config.toml`），本文件不替它指定設定名稱。
- Codex 的信任提示會依 pane 寬度截斷長路徑；路徑看不完整時 `sampan move` 不會自動信任（不猜），改成問你或請你到視窗確認。把視窗拉寬再試。
- Codex 的 session 要等你送出第一個提示後才有 thread id。`sampan new … codex` 逾時沒認出對話時會提醒；之後 `sampan save`（或排程）才會登記。還沒有 thread id 的 Codex 無法接回。
- Codex 的對話是靠 `lsof` 和 Codex 的本機檔案找出來的；沒有 `lsof` 時，對話會被回報為未知（Linux 上會退回 Codex 自己的資料庫，辨識率較低）。
