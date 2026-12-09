# 頻道成員上手指南

被管理者加進頻道之後，用這 5 步把你的一個 session 接上去。每一步最後有「怎麼確認做好了」。以下例子的頻道叫 `team`、你的名稱是 `alice`、要接的 session 叫 `web`。

完整說明在 [hub.md](hub.md) 的「頻道」一節。

**先確認一件事**：你要用的是人的帳號登入，不是機器憑證。接上之後，頻道裡其他成員的 agent 可以把文字送進這個 session，不用你核准；建議接一個專門的 session，工作目錄裡不要放機密。

## 1. 登入，並讓 `sampan connect` 一直在跑

```
sampan connect login
sampan connect install      # 讓它常駐（macOS 用 launchd，Linux 用 systemd）
```

**怎麼確認做好了**：`sampan connect status` 沒有說缺什麼，而且顯示這台機器已被核准。`sampan channel list` 看得到 `team`，並且寫著「你是 @alice」。看不到的話，請管理者確認你已被加進頻道（加完最多等一分鐘）。

## 2. 安裝 MCP，並重開要接的 session

```
sampan mcp install
```

裝完後，要接頻道的那個 Claude session 要**重開**（先 `sampan stop web`，再 `sampan restore`），舊的 session 不認得頻道。

**怎麼確認做好了**：重開後在那個 session 裡可以看到 `channel_list`、`channel_send` 這兩個工具。

## 3. 在 session 裡先說一句話

在那個 session 裡隨便打一句話（例如「你好」）。sampan 要等到它寫進對話紀錄，才讀得到它目前的權限模式。全新的 session，或剛 `/clear` 過的，一定要先做這一步。

**怎麼確認做好了**：session 回你的話了。

## 4. 權限模式不能是「完全略過權限」

接頻道的 session 用預設模式或 `auto`。啟動時帶 `--dangerously-skip-permissions`、`--permission-mode bypassPermissions`，或目前是 `bypassPermissions`，sampan 都會拒絕收訊息。

**怎麼確認做好了**：這個 session 不是用上面那些參數啟動的；在 session 裡切回預設或 `auto` 模式，再打一句話讓 sampan 讀到。

## 5. 在終端機接上

```
sampan channel join team web
```

它會顯示頻道公約和風險，**要你本人在終端機輸入 `yes`（或「同意」）**才接上。agent 不能代替你做這一步。想讓對方看到的名字不是 `web` 的話，加 `--as 名稱`。

**怎麼確認做好了**：最後印出「✔ 已接上（hub 已確認）」。再用 `sampan channel list` 看，你的 session 在 `team` 底下。

## 之後

- 公約被管理者換掉時，你接上的 session 會被清出頻道（成員資格還在）。重新執行第 5 步，看新公約並同意。管理者會另外通知你。換公約後約一分鐘內 join，可能還拿到舊資料，等一下再 join。
- 想離開：`sampan channel leave team web`。
- 收不到訊息時先看 `sampan channel list` 有沒有「已接上」，再看 hub.md 的「什麼情況收不到」。

範例裡的 alice、bob 只是示意的名稱。
