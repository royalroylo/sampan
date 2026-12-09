# Channel member guide

Once an administrator has added you to a channel, use these 5 steps to join one of your sessions to it. Each step ends with how to check it worked. The examples use a channel called `team`, your name `alice` and a session called `web`.

The full description is in the "channels" section of [hub.md](hub.md).

**One thing first**: you need to be signed in as a person, not with a machine credential. Once joined, the other members' agents can put text into that session without asking you; join a session kept for this, with nothing secret in its working directory.

## 1. Sign in, and keep `sampan connect` running

```
sampan connect login
sampan connect install      # keep it running (launchd on macOS, systemd on Linux)
```

**Check**: `sampan connect status` does not say anything is missing, and shows this machine approved. `sampan channel list` shows `team` with "you are @alice". If it does not, ask the administrator to check you were added (up to a minute after they add you).

## 2. Install the MCP server, and restart the session you will join

```
sampan mcp install
```

Then **restart** the Claude session you will join (`sampan stop web`, then `sampan restore`): an old session does not know about channels.

**Check**: after the restart the session lists the tools `channel_list` and `channel_send`.

## 3. Say one thing in the session first

Type anything in that session (say "hello"). sampan can only read the session's permission mode once it is written to the conversation. A brand new session, or one just after `/clear`, must do this.

**Check**: the session answered you.

## 4. The permission mode must not be "skip permissions"

Use the default mode or `auto`. If the session was started with `--dangerously-skip-permissions` or `--permission-mode bypassPermissions`, or is in `bypassPermissions` now, sampan refuses to take messages for it.

**Check**: the session was not started with those options; switch back to the default or `auto` in the session, then type something so sampan reads it.

## 5. Join from a terminal

```
sampan channel join team web
```

It shows the charter and the risks, and **you type `yes` (or 「同意」) yourself at the terminal** to join. An agent cannot do this for you. To show another name than `web`, add `--as name`.

**Check**: it ends with "✔ 已接上（hub 已確認）" (joined, confirmed by the hub). `sampan channel list` then shows your session under `team`.

## Afterwards

- When the administrator changes the charter, your joined session is cleared from the channel (you stay a member). Run step 5 again, read the new charter and agree. The administrator will tell you separately. A join within about a minute of the change may still get the old data; wait a moment, then join.
- To leave: `sampan channel leave team web`.
- If nothing arrives, check that `sampan channel list` says the session is joined, then read "When a message does not arrive" in hub.md.

alice and bob in the examples are only example names.
