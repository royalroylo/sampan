# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [0.39.0] - 2026-12-19

### Changed
- **A send now looks at the target's context first (0.39, default `warn`)**: for an agent's `send`, `send_batch` and `resend`, a running Claude target over its limit (`[ctx] limit` 250000, label `pm` 400000, or the session's own) gets a warning (MCP `warning`, a `⚠` line in the CLI, `extra["ctx_warn"]` on the dispatch) and the message still goes; `[ctx] mode = "block"` refuses it with no dispatch. A person at a terminal, raw `/clear` and `/compact`, Codex and stopped targets are not checked, and a child sending to its own confirmed parent only warns. A size that cannot be read lets the send through. The warning or refusal names who to turn to (the upstream session, else the owner). Local channels (`local_channel_send`, a block is `other: …`) and `machine/session` messages (the receiving machine rejects a block, at most 100 characters; a resent envelope that was already taken is looked up first and never refused) are checked the same way; the sender of a `machine/session` message is always taken for an agent. Hub channels are not checked.
- **Resting on a session no longer counts as looking at it**: the 3-second preview dwell that marked a row seen is gone, so a 待看 (等人) row stays until you press Enter, `c`, or send it a message with `t`.
- The list shows each level's sessions before its subfolders; folder rows are bold cyan; the cursor wraps around at both ends.

### Added
- **Telling the upstream of a send over a context limit (0.39)**: a warned or blocked send also tells whoever is above the sender's target: the nearest running session over it in the confirmed tree (an entry in `state/ctx-alerts.json`, shown at its **next** `inbox_take` (a section before the receipt, also with no new message, never counted or answered), and in `list_sessions` / `dispatch_result` as `ctx_alerts`; no dispatch, no doorbell, so it is late on purpose; 2 hours, 10 per upstream, one entry per sender and target), else the owner's `[notify.<owner>]` command when it passed `sampan notify test` and is not stale (once per 30 minutes per target, about 5 seconds (the cap is 5 s, plus the short grace the command gets to stop), no message text), else nobody: the line goes to the actions log and `sampan doctor` counts the warnings nobody received in 24 hours. The text never contains the message. A session with no live MCP heartbeat is treated as having no session upstream.
- **`[ctx]` and `ctx.json` (0.39, for the context check before a send)**: `mode` (`warn`/`block`, default `warn`), `limit` (250000) and `[ctx.roles]` (default `pm = 400000`) in `config.toml`, a per-session `ctx.json` in the state folder, the limit lookup, `[ctx]` reloaded by a running daemon, and `doctor` lines for a wrong value, an unreadable `ctx.json` and roles without `pm`.
- **`sampan ctx role <session> <label|--clear>`, `sampan ctx limit <session> <number|300k|--clear>`, `sampan ctx show [session]`**: set a session's own context limit or label (a person at a terminal only, as `sampan wake on`; an agent is refused), and read the limit each session uses and where it comes from. `sampan forget` clears the session's entry.
- **`c` marks a 待看 session as read** without going in (the cursor row, a folder's sessions, or the checked rows). Sending a message with `t` marks the receiving sessions read too.
- **A 線上 tab** after 等人: every session whose agent is running (busy, idle or waiting).

### Fixed
- **`sampan wake on` starts the idle clock**: a session that had long been idle was stopped by the idle stop in the same minute the switch was turned on (idle for 338 minutes counted from its old transcript time). The idle time now counts from the latest of the transcript time, the last wake and the moment of `wake on` (`set_at`, already in `wake.json`; nothing new is stored, an older file reads the same). The stop's own last look, inside the dispatches lock, reads the switches again and measures again, so a `wake on` while the round waits on another session's stop also cancels it. Known limits: the stop's last look holds the dispatches lock, not the `wake.json` lock, so a `wake on` during the ~90 seconds a stop takes does not cancel that stop; and reattaching a switched-on session by hand with `sampan restore` is not a wake and can still be followed by an idle stop within about 5 minutes (its transcript is old).
- **`send --restore` that finds no room is looked at again every 5 minutes** (as a wake already was). In `count_mode = "block"`, when `room_hint` let a reattach through and the final `Gate` refused (the other session still had its reserved place), the dispatch went back to waiting **every round**, rewriting 「排隊等額度」 and a log line each time. Now any wait for room (over the count limit, the memory red light, a refused final check, in any `count_mode`) is looked at again after 5 minutes and the reason says how long is left (「排隊等額度（…）；約 N 分鐘後再看」). Whole group together; a `restore_child` (tree) in the group keeps being judged by the final Gate alone. The 30-minute queue limit is unchanged and a failure text no longer ends on 「…分鐘後再看」; `resend` clears the wait. A terminal `sampan send --restore` on a full machine keeps waiting (as for any reattach, about 5 minutes at most) and prints 「… 排隊等額度（…）；約 N 分鐘後再看」, with `--wait` too; the last look at the room is made at the queue limit itself, a `resend` starts the whole group's wait over, and no tmux server is not counted as a lack of room. `sampan restore` and `restart` are not affected. The extra keys keep their 0.38 names (`wake_room_at`, `wake_room_why`).

### Known limits (0.39 send-size check)
- The size is looked at once, when the message is sent; a target that grows while the message waits is not checked again.
- Hub channels (`channel_send`) and Codex targets are not checked; a stopped target has the reattach rules (`restore_problem`) instead.
- A sender on another machine (`machine/session`) is always taken for an agent: the wire has no terminal mark.
- A `ctx.json` that cannot be read counts as no per-session limits, and a `tree.json` that cannot be read as no tree (no upstream session; in `block` mode a child sending to its parent is judged like any other send); a `ctx-alerts.json` that cannot be read counts as empty. A send never fails because of any of them; `doctor` says so. A `ctx-alerts.json` written by a later version is read only.
- **Different from the 0.39 spec 3.5**: the upstream is not sent a notice dispatch and is not woken. It sees the reminder at its next `inbox_take` / `list_sessions` / `dispatch_result` (2 hours, 10 per upstream, one per sender and target). A person is told at once, but only through a `[notify.<owner>]` that passed `sampan notify test`, once per 30 minutes per target, and for at most 5 seconds. A reminder nobody saw expires into `doctor`'s "nobody received" count. An older MCP server does not show them.
- Local-channel messages are judged while `remote.db` is held (one transcript tail is read); not measured, and expected to be a few milliseconds.
- `[ctx] mode = "warn"` is on for everyone from 0.39.0 (it only warns).

## [0.38.1] - 2026-12-19

### Added
- **The update source is a setting** (a private source for a company): `SAMPAN_REPO` (environment) → `[update] repo` in `config.toml` → the public GitHub repo. Only `https://host/path`; a URL with `user:token@`, `?`, `#` or spaces is refused (a token in a URL would reach `ps`, uv's install record and the screen). `sampan update --set-repo <url>` writes it (a person's command), and the first `sampan init` can write it from `SAMPAN_REPO` (shown in the preview and asked; `--yes` never does). `install.sh` takes `SAMPAN_REPO` too; when a private source cannot be reached it stops with the steps to set the token by hand instead of quietly installing the version it was made for, and it says how to save the source.
- **`sampan token set --host <host> [--user name]`** (a person's command, checked before the config is read): the token comes from stdin, is kept in a private per-host file, and git is told to ask only that file for that host: an empty `credential.<host>.helper` (clears osxkeychain, Git Credential Manager) and a shell helper that answers only `get`, so the `erase` git sends on a 401 cannot delete the token. Every step is undone when one fails; a HOME that is not the user's, the default source and a `--host` that is not the source's host are refused. No network.
- **`sampan doctor`** with a non-default source: is it reachable (one `git ls-remote`, shared with the version line), does git ask only sampan's credential file (the helpers git will use are worked out from `git config --list -z` in order), is that file there, 600 and complete; warns when the installed source differs from the setting and when `SAMPAN_REPO` and the config file disagree. Never prints a token or git's own error text. `sampan update` names a non-default source and where it came from.

### Changed
- Second review round: `install.sh` refuses a `SAMPAN_CONFIG` that is not a plain absolute path (no `.`/`..`; `//` is one slash), starts the by-hand credential file fresh (`rm -f`, so an old 0644 file cannot keep its mode), says the line needs bash or zsh, refuses the same sources sampan does (empty host, empty or non-numeric port, `: [ ]` in the path) and reads `GIT_CONFIG_COUNT=08` as 8. `sampan token set` says "git is needed" when git cannot be started (not a file or git-config failure). `sampan update --set-repo` checks the config loads before touching it, and its restore message names the change as the cause. `sampan doctor` accepts the helper written with the real path of a symlinked folder and survives a HOME it cannot enter.
- Review round: `install.sh` runs the install step (`uv`, which runs git) with the same no-prompt environment as the version lookup (also past `core.askPass`), reads a by-hand token at a prompt instead of on the command line, puts the credential file next to `SAMPAN_CONFIG`, uses the same normal form of the source as sampan (no `.git`, no trailing `/`, lower-case host, a path is required) and says when git is missing. `sampan token set` refuses a wrong source or `--host` before it asks for the token, ends cleanly on Ctrl-C (git settings put back), and tells a credential-file write failure apart from a git failure. `sampan update --set-repo` puts the config file back when it does not load afterwards. `sampan doctor` reads git's settings from HOME (not from the repo it is run in). Known limit (documented): "only a person may run it" does not stop an agent from editing `[update] repo` in `config.toml` or `SAMPAN_REPO` in the tmux environment; `--host` and `sampan doctor` are the guards.
- **`sampan update` and `U` are one `uv tool install --reinstall`** from the source (no `uv tool upgrade` first: it does nothing for an install pinned to a tag and follows the source recorded at install time). Every child process that reaches the network (`git ls-remote`, `uv`) is started without any way to ask for credentials: no terminal prompt, no Git Credential Manager window, no askpass program.
- `update-check.json` records the source it answered for (a file without it is the default source's).
- The `systemd` hint of `sampan init` points to the install guide by name, not by a GitHub address; the tests point `GIT_CONFIG_GLOBAL` at a throwaway file and `tests/guard.py` blocks `git config --global/--system`.

## [0.38.0] - 2026-12-14

Upgrading: the machine where the session lives only (the hub, its database and the wire protocol do not change; other members' machines need not upgrade). After upgrading, **restart `sampan connect`** (`sampan connect restart`): the wake worker runs inside it. Nothing changes for a session until a person runs `sampan wake on <name>` for it at a terminal. See [docs/en/hub.md](docs/en/hub.md#waking-a-stopped-session-for-a-channel-message-038).

### Added
- **Wake on a channel message**: `sampan wake on <session>` / `off <session>` / `list`. Only a person at a terminal (caller is the terminal, stdin and stdout are ttys) can switch it; no MCP tool changes it; `list` is for anyone. Claude sessions only, not retired; a running session must pass the channel permission check. The switch lives in `state/wake.json` (keyed by the registry id, so rename, switch and move keep it; `forget` removes it), never in the registry; an older sampan does not read it, which is the same as every switch off.
- A stopped session with the switch on is reported **idle** in hello's channel bindings, so members' messages are not refused as offline. When one comes, it is taken and `sampan connect` reattaches the session (the same `restore` as `send --restore`, sharing its 2 places), then rings its doorbell as usual (`inbox_take`, `reply`). The permission mode is checked again once it is up: plainly off fails the message with `permission-mode` and counts as a failed wake; unreadable while it is coming up may wait up to 120 seconds, after that it waits like any channel message.
- **Idle stop**: a session with the switch on that has been idle (its own light, nothing on its way to or from it, not in `[tree] never_stop`) for `[wake] idle_stop_min` minutes (default 120, at least 30; the later of its transcript time and its last wake) is stopped by `sampan connect` the way `sampan stop <name>` stops it: `/exit`, the background-work question answered Stay, never forced. Held back three times in a row, the owner is told (at most every 30 minutes); a session that keeps being held back goes last, so it does not keep others from their idle stop.
- **When it cannot be woken** (the count is full, in block mode whatever `count_mode` says, the memory light is red, or no tmux server is running): the message stays queued (no reply to the sender), it is looked at again every 5 minutes until its 48 hours run out, and the owner's `[notify.<owner>]` command is run at most every 30 minutes. sampan never stops another session to make room. The owner is the one in `[limits.owners]`, else `[tree] owner`, else the only `[notify.*]` there is.
- **Repeated failures**: a start that fails or a session that exits right after is tried once more; then the message fails with `not-running` (its text never says resend). Three failed wakes in a row suspend the switch (the owner is told once; messages are then refused like a session without it) until `sampan wake on` again.
- `list_sessions` has `wake` (`on`, `suspended`, `""`) on every session; `sampan status` adds 「醒」 to the state of a session with the switch. `doctor` reports a broken `wake.json`, a wrong `[wake]` value, a switch whose owner has no `[notify.<owner>]`, and a suspension. `[wake] idle_stop_min` is the only new setting.
- **`sampan connect` and `sampan mcp serve` read a changed `config.toml` again** (a profile added with `sampan profile add` no longer needs `connect restart`, and `list_sessions` no longer shows its sessions as stopped): `profiles`, `codex`, `notify`, `wake`, `limits` and `tree` are taken in place; a file that cannot be read, is still being written or has no profile keeps the old values and is tried again. `connect` sends a hello right after. The hub address, the account and the rest still need `sampan connect restart`; `connect status` and `doctor` warn when connect has not taken a change for 2 minutes or has failed to read it for 10.

### Fixed
- A wake (or `send --restore`) was refused with "others still have N unused places" although the other owners had used theirs: the first look reads no tmux panes, so every running agent counted under no owner and each `[limits.owners]` owner seemed to have none. That look now leaves the other owners' reserve out; the check right before the launch has the panes and still holds it (`why="owner"`).
- The test of `sampan tree prune --runtime` wrote its events at a fixed date and failed once 24 hours had passed (a test only; nothing in sampan changed).

### Changed
- `sampan connect`'s own loop no longer reattaches anything; a reattach and an idle stop run in a worker thread beside it, so pull and hello never wait for them. The worker is given 15 seconds when connect ends.

### Known limits
1. The switch is an accident guard, not a security boundary: an agent with Bash under the same system account can edit `state/wake.json` or open a terminal of its own.
2. Codex sessions cannot switch wake on and cannot join hub channels in this version: the Codex CLI starts its MCP servers from one shared app-server daemon outside the session's tmux pane, so sampan cannot tell which session called (left for a later version).
3. A member sees a sleeping session as idle; its first answer takes a minute or two (the reattach). Same-person messages between your own machines (`send` to `machine/session`) do not wake anything, and a published session that is stopped is still shown offline.
4. Switching wake off leaves channel messages already queued for a stopped session waiting until their 48 hours run out (new ones are refused). A reader thread may for a moment see some reloaded config sections before others.
5. The idle stop saves the registry first, like `sampan stop` (the whole machine, as the hourly save does). Its 120-second bound is not enforced on the thread: a stop that hangs delays the next wake.

## [0.37.1] - 2026-12-13

### Fixed
- `sampan stop`, `stop_child`, `retire` and the wait in `restart`/`switch`/`move`: when `/exit` meets Claude's "Background work is running" question (a `/loop` schedule is set), sampan now answers **Stay** and fails with the reason, instead of leaving the question open until the timeout (where a later key press could stop the schedule or split the conversation). The schedule is untouched. sampan presses Stay only when the strict reading recognises the question: the input box is gone (the screen does not read as an ordinary prompt), and the title and all three numbered options each start a line, in that order, within the last 20 non-empty lines, with at most 4 lines under the last option (that 4 comes from a synthetic screen, not from a capture of a real session). The same reading runs before `/exit` is sent (with the question already open, Enter would confirm its default, Exit) and in a `--dry-run`, which reports the question and presses nothing. It is not read once the agent has exited (the screen is then the shell's).
- When the question may be open but the strict reading does not recognise it (its title still starts a line within the last 30 non-empty lines and the input box is not an ordinary one), or when the screen cannot be read at all (an empty capture): **before** `/exit`, sampan sends no `/exit` and fails the stop with the reason; **after** `/exit` has gone out, it presses nothing and keeps waiting (the screen may come back and the agent may still exit), and if the agent has not ended by the timeout the stop counts as a timeout: when the last look still could not read the screen or saw only the title, the reason says so and that `/exit` was sent; when the last look was clean, it is the ordinary "did not end within N seconds"; `stop_child` keeps its stop mark then. Either way no SIGTERM goes out: `--force` sends SIGTERM only when a last look right before it reads the screen and sees no question, and no title with the input box gone. If the key does not close the question, or the screen after it cannot be read, the question counts as still open and `stop_child` keeps its stop mark. To get past a stop that is held back: go in and answer the question yourself, let new output scroll those words out of the last 30 non-empty lines, or, for `retire`, use `--no-stop`. The summary line of `stop` counts drafts, Stay answers, possible and open questions and unreadable screens. The `stop_child` timeout text no longer says `/exit` may be in the input box when it cannot know that.
- Limits of both readings: a very narrow pane that wraps the lines, a changed wording, a task list taller than 30 lines, a draft typed to look like the question, and two short windows (between the look and the key press, and between the key and the next look) are not covered; the question's words quoted at the start of a line near the bottom while the input box cannot be read also hold a stop back. sampan never presses 1 or 2.
- A person's `stop`, `restart`, `retire`, `switch`/`move` (and the `stop` an agent's `stop_child` runs) now refuse a session whose input box holds typed text (the old `C-u` + `/exit` lost the text, or, for a long folded draft, sent it to the model together with `/exit`). Claude Code sessions only. Only a box that is surely a draft counts (a screen that cannot be read is handled by the rule above), and a draft that starts with `/` or a numbered line (`1. `) is not protected (it looks like a menu), so the old `C-u` + `/exit` still wipes it.
- Correction to the 0.37.0 notes on `y10_checked`: an idle session with a schedule is not "stopped, the schedule gone". The exit question stops it (see above), and the schedule is lost only if a person answers "Exit and stop tasks". The text of "What `y10_checked` asks you to confirm" in `docs/tree.md` and `docs/en/tree.md` is rewritten from a small test (Claude Code 2.1.332, Codex 0.172.0); if you already set `y10_checked = true` on the old text, read it again.

### Changed
- `sampan doctor` knows Claude Code 2.1.332 (`verified.py`).

## [0.37.0] - 2026-12-13

Upgrading: machines only; the hub, its database and the wire protocol do not change. **Restart the sessions** (a running session's MCP server is the old one). With `[tree] enabled` off (the default) no tree tool acts and nothing is written for it; `list_sessions`, `status` and the screen print as in 0.36. These differ whatever the switch says: `doctor` wording; `tree show` (marks a parent waiting for confirmation, and `--json` has two more keys, `confirmed_at` and `pending`); `tree root` (one more hint line); the person-only commands and `context_k` below; the longer `tools/list`. See [docs/en/tree.md](docs/en/tree.md).

### Added
- A master switch: `[tree] enabled` plus an **enable stamp** written by `sampan tree enable` (checks `[mcp] confirm`, root/owner, `never_stop`, owners, notifications, `y10_checked`, stale sampan processes; asks you to confirm recorded parents). A new sampan version, or a change of root, mode, owner, `[mcp] confirm` or `never_stop`, invalidates the stamp. `sampan tree disable`, `sampan tree prune [--dry-run] [--runtime]`, and `sampan tree confirm`.
- MCP tools `stop_child` and `restore_child` for an agent's own direct children, under rules (same owner, human-set or confirmed parent, `never_stop`, idle, no unfinished dispatches, no running grandchildren, nobody attached, quota under 80%, hourly rate per caller with refunds for busy/full refusals, cooldowns, `soft_ctx`/`hard_ctx`). They are not "acting" tools: they do not ask the user each time.
- A parent grants nothing until a person confirmed it (`confirmed_at`), whoever it says set it: 0.36's `tree owner` overwrote `set_by` with `human` on parents an agent had recorded, so `tree enable` now asks about every parent without a confirmation, and `tree parent` confirms what it sets. One `stop_child` per target at a time; an open `restore_child` counts as unfinished work.
- `stop_child` writes a dispatch-shaped record and a detached helper does the stop (re-checking the rules, refusing a non-empty input box). `restore_child` is an ordinary restore + wake dispatch through the existing reattach queue; the machine-count limit always blocks for it and has no override.
- New `[tree]` keys now take effect: `enabled`, `never_stop`, `y10_checked`, `soft_ctx`, `hard_ctx`, `idle_min`, `regrace_min`, `cooldown_min`, `root_rate`, `parent_rate` (`floor_per_owner` is read and inactive). `owner_priority`, `rc_checked` and `codex_restore` are read and change nothing (agents never reattach Codex); `cross_owner_stop = true` makes `tree enable` refuse and invalidates an existing stamp. The stamp is also bound to `y10_checked`.
- `doctor` reports the switch and the stamp. `sampan tree disable` also marks open `stop_child`/`restore_child` records as failed (the way back to an older version).

### Changed
- Regardless of the switch: an agent's shell call of stop, retire, restore, restart, switch, move, forget, rename, activate, `profile forget`, `send --restore|--raw` or `dispatches resend` is refused (also when the process table cannot tell who is calling); an agent's `send restore` of a conversation over `soft_ctx` needs `context_k`, over `hard_ctx` it is refused; `tools/list` includes the two new tools.
- A person's resend of an agent's reattach dispatch that is over `hard_ctx` says to run `sampan restore` first (it no longer asks for `context_k`). A plain-screen `rename` is for people only. An MCP `resend` with an unreadable registry no longer errors. Tool descriptions no longer hard-code 250k/400k; limits that are not whole thousands are not rounded down; `send_batch` refuses a duplicate `context_k` key for one session.

### Known limits
1. The stamp is an accident guard, not a security boundary: an agent with Bash under the same system account could forge `tree.json`; the stamp's `by` field is self-declared.
2. Agents cannot stop or reattach Codex sessions in this version.
3. If the helper dies in the middle, the record fails with "result unknown"; look at the session before trying again.
4. The guards of 0.36 still apply (a background process outside the agent's tree is judged to be at a terminal, and so on).
5. A running session's MCP server reads `config.toml` at start: after changing `[tree]`, run `sampan tree disable` and restart the sessions. Text typed into a child's input box between the empty-box check and the `/exit` is cleared. These are left for a later version.

## [0.36.0] - 2026-12-12

Upgrading: machines only; the hub, the hub database (still version 3) and the wire protocol do not change, and older machines keep working in both directions. **Restart the sessions** (a running session's MCP server is the old one). Nothing changes on a machine that writes no `[tree]` and no `[notify]` section: the answers of `list_sessions`, `status`, the screen and `doctor` (when healthy), and the answer of a successful `new_session`, are the same as in 0.34.3. Not covered by that: the logout reminder (its last words changed from a version number to "a later version"), `--help` that now lists `tree` and `notify`, and an error answer of `new_session` that now says why the parent was not recorded. See [docs/en/tree.md](docs/en/tree.md).

### Added
- `state/tree.json` (mode 600, backed up to `history/` before each write): which session has which **owner** (the person it works for) and which **parent** (the session that started it, or answers for it). Keyed by the session's registry `id`, so renaming, `/clear` and `save` do not lose it. Only a person at a terminal writes it (and `new_session`, see below); a machine with no file behaves as before and a read never creates it.
- `[tree]` in `config.toml`: `mode` (`"single"`: one person's machine, every session without an owner of its own counts as the same owner; `"multi"`: several people, owners come from `[limits.owners]` or from `tree owner`), `owner` (the owner of sessions without one of their own, single mode) and `root` (the id of the top session). Other `[tree]` keys are read and kept for a later version and do nothing now; a wrong value falls back to the default and `sampan doctor` says so.
- `sampan tree show [session] [--json]`, `sampan tree parent <session> <parent|--none>`, `sampan tree owner <session> <owner>`, `sampan tree root [session]`. `show` and `root` only read. `parent` and `owner` change `tree.json` only when a person runs them at a terminal and answers the question; an agent, a background job or an unreadable process table is refused. A parent must have the same owner as the child (or be the `[tree] root`), a session cannot be its own ancestor, and the root has no parent.
- `new_session` records the calling session as the parent of the session it opened, when the caller is known, the new session is already registered (Claude at once, Codex when it has a conversation) and both have the same owner (or the caller is the root). Without a `[tree]` section a successful answer of `new_session` is the same as in 0.34.3. When the parent cannot be recorded, the answer's `note` says "上級關係沒記下來：…" (only with `[tree]` written), and an error answer (for example it stops at a prompt) always has the reason appended.
- Owner and parent are shown only when a `[tree]` section is written: two columns in `sampan status`, two lines on the detail card, two fields in `list_sessions`, and a note in the limits report saying where the owner came from. Without `[tree]` the output is exactly as before.
- `sampan doctor` checks `[tree]` and `tree.json`. On a machine with no `[tree]` section it says only when `tree.json` cannot be read or has a loop (everything else prints as in 0.34.3); with a `[tree]` section it checks values the config rejects, a `tree.json` that cannot be read, keys it does not know, a `tree.json` written by a later version, a root that is missing, retired or has a parent, loops, entries or parents whose session is no longer in the registry, a parent chain that does not reach the root, an explicit owner that differs from the profile's owner, `single` mode with several `[limits.owners]`, `multi` mode with sessions that have no owner, and settings in `tree.json` that no `actions.log` line accounts for (it catches only changes made the usual way, not forged ones).
- `[notify.<owner>]` in `config.toml` (`command`, an argv list whose first element is an absolute path, no shell; `timeout_s`, 1 to 120, default 20), and `sampan notify test <owner>` / `sampan notify list`. `test` sends a random confirmation code through the command and passes only when the person types the same code at the terminal; the pass is kept in `state/notify.json` with a hash of the argv. `list` shows each owner's command and when it last passed (marked stale after 7 days). The script must finish sending before it exits (sampan then terminates its whole process group), must treat stdin as data, and gets the message on stdin and a fixed environment (`PATH`, `HOME`, `LANG`, `SAMPAN_NOTIFY_OWNER`), runs in its own process group (killed at the timeout) and what it prints is never kept: only the exit code and the number of bytes appear. `doctor` reports the `[notify]` state (a `notify.json` that cannot be read is a fail, and `notify test` refuses to replace it). `tree owner` is refused when it would split an existing parent link between two owners (a link to the `[tree] root` excepted). A `tree.json` written by a later version is read only and `tree show` says so (`status`, `list_sessions` and `doctor` too when `[tree]` is written); `doctor` also names keys of `[tree]` it does not know.

### No switch, no new power
- There is **no master switch**. Nothing in 0.36.0 stops, starts, restores or limits a session because of an owner or a parent, and an agent gains no new ability: the fields are for display and for preparing a later version. `[limits]` keeps working exactly as before.
- A machine without `[tree]` and `[notify]` gives the same `list_sessions`, `status`, screen and healthy `doctor` output as 0.34.3 (checked by tests), whether or not `tree.json` has entries; the exceptions are the three listed under Upgrading (logout reminder, `--help`, the reason in a `new_session` error).
- Going back to 0.34.3 is safe: it never reads `tree.json`, `notify.json`, `[tree]` or `[notify]`. Upgrading again finds the data as it was.

### Known limits
1. There is no master switch and an agent has no new power; the fields are only shown and kept for later.
2. The guards are not a security boundary. An agent that can run Bash under the same system account can edit `tree.json` directly; any background process outside the agent's process tree (tmux, launchd, a double fork or nohup, plus something like `script` to get a tty) is judged to be at a terminal, so it can run the person-only commands; `doctor` only catches settings changed the normal way, not forged ones; `actions.log` rotates, and failing to write to it does not stop the action. Running `sampan tree parent|owner` or `sampan notify test` inside Claude's `!` does not work: run them in a normal terminal.
3. A terminal cannot tell which person on the machine is typing. Within one owner a setting accepts whoever is at the terminal until identity checks exist; a setting between two different owners is refused (except a parent that is the `[tree] root`).
4. An explicit owner is only used for display in this version: the session limits and their floor still use the owner of the profile (`[limits.owners]`).
5. `new_session` records a parent only when the new session is registered and has the same owner as the caller (or the caller is the root); when the caller cannot be identified it records nothing.
6. `notify test` only proves that the channel can send and that somebody answers at the terminal; it does not prove who the recipient is. The notify script must treat stdin as data and never put it into a shell command. A pass stores a hash of the argv only, so a script file whose content changed is not noticed.
7. If someone starts an agent inside the root's tmux and it poses as the root, `new_session` writes a parent across owners as the root (the exception for a parent that is the root); this is a guard against mistakes, not a security boundary.
8. Going back to an older version: it does not read `tree.json`, `notify.json`, `[tree]` or `[notify]` at all, so nothing breaks; coming back keeps the data. To clear an explicit owner, delete that session's entry from `tree.json` by hand (there is no command for it yet).

## [0.34.3] - 2026-12-12

Upgrading: machines only; the hub, the hub database (still version 3) and the wire protocol do not change, and older machines keep working in both directions. **Restart the sessions** (a running session's MCP server is the old one), then `sampan connect restart` (or run `sampan doctor`, which now says when the connection service still runs the pre-upgrade program).

### Added
- `summary` on `send`, `send_batch`, `new_session` and `resend` (required; optional on the two channel tools; not needed with `raw`): a short text, 300 characters at most (line breaks and tabs are allowed; carriage returns including CRLF, U+2028 and bidirectional marks, like other control characters, are refused), for whoever approves the call. Kept on the sender's dispatch, never sent; shown in `sampan dispatches show` and the watch screen, and in `dispatch_result` marked as the sending agent's own words.
- `channel_send(when_offline="mail")`: a message to a person who looks offline is refused by default (`offline: …`) so the agent asks the user; only with the user's yes does it go as mail (kept at the hub 48 hours at most).
- `sampan connect restart`; `sampan doctor` and `sampan update` say when the connection service still runs a program older than the installed one.
- `sampan doctor`: how long Claude Code keeps conversation records (`cleanupPeriodDays`, per `projects/` folder, the shortest of profiles that share one); under 90 days (or unset, which is 30) it warns with 36500 as the advice. It only reports; a project or managed setting may override the value.
- When the hub answers 401 to this machine's identity, `sampan doctor` and `sampan connect status` now say so ("the hub refuses this machine's identity (401)", since when, and what to do); and a signed-in machine that has not agreed to the notice is reported as a failure pointing at `sampan connect consent`.

### Changed
- A local-channel message the other session took and never answered is "delivered, no reply" (as for hub channels since 0.34.2), not a failure.
- `sampan connect login` that ends without agreement exits **3** (was 2), keeping the sign-in; `sampan connect consent` too.
- Logging out keeps which notice version the same account agreed to (`consent-kept.toml`, mode 600); signing in again as that account (same hub, same account id) asks for nothing and leaves no `consent-mismatch` in the hub's audit. `connect consent` on a machine the hub already recorded no longer sends an agreement.
- `sampan connect login` says what to do without a browser (`--no-open`); `logout` warns that the same person's other machines may need to sign in again.
- launchd install waits for the old service to go and retries bootstrap error 5 once; systemd installs run `daemon-reload`, `enable`, `restart`.
- "No transcript found" (restore, send to a stopped session) says it may have been cleaned up by `cleanupPeriodDays` and what to do next (`sampan new <name>` in the same folder, or `sampan retire <name>`).
- `scripts/hub-drill/person.sh --self-test` also runs the real `sampan connect login` on a terminal against the same hub (declined is exit 3, agreeing later connects, no `consent-mismatch`).

### Known limits
- A machine still waiting for approval that has no notice version kept locally (for example one logged out by 0.34.2 or earlier) still adds one `consent-mismatch` line to the hub's audit when it agrees.
- Why a logout on one machine can make the same person's other machines sign in again is not investigated yet (a later version will deal with it); `logout` only warns.
- A signed-in machine that sends or pulls (not hello) and gets its first 401 has just recorded one more successful contact, so "last connected" can be one round later than the truth; from the second 401 on it is not updated.
- `when_offline` cannot stop an agent from choosing to send mail by itself; it relies on the agent asking the user.
- A 0.34.0 client shows the raw code for a local-channel message with no reply.

## [0.34.2] - 2026-12-11

Upgrading: only the machines that **send** channel messages need it, and only to change what is shown; the hub, the hub database (still version 3) and the wire protocol do not change, and older machines keep working in both directions. **Restart the sessions** (the MCP server of a running session is the old one). A message sent before the upgrade that ended without a reply keeps its old "failed: other" display.

### Changed
- A channel message that reached the other person's session and got no reply is no longer shown as a failure. The sender's side now says "delivered (taken by the other side), no reply": in `dispatch_result` it is `status: "no_reply"` with `delivered: true` and `replied: false` (and one synthesised `deliveries` entry), in `sampan dispatches`, `dispatches show`, the notice and the screen it has its own wording (and, in the screen list, a warning colour instead of an error one). A message that never reached their session (not running, not joined, refused, expired before it went in) is still a failure, and so is one whose other side left the channel or turned confirm off after it went in (their machine answers `not-joined`). Known limits: a failure reply that arrives before the "pasted" receipt is upgraded afterwards without a new notice; a message already judged expired before a late receipt stays expired. `dispatch_result` leaves `delivered` and `replied` out for local channels (what happened at the receiving session is not the sender's to see). The state stays `failed` (an older sampan reads the same data and shows the old text), so nothing about the stored data or the wire changes. The reason cannot be told apart (no `reply` called, the session stopped or `/clear`-ed, or cancelled there), so the text does not guess. It also covers a message that expires after it went into the session, and a failure reply that arrives before the "pasted" receipt.
- Every screen that names a dispatch's state goes through one function (`state_label`), and a test fails when one does not.

## [0.34.1] - 2026-12-09

Upgrading: the new commands run on the hub host, so **the hub host needs 0.34.1** (restart `sampan hub serve`; member machines need nothing). The hub database stays at version 3 and the wire protocol does not change. Back up `hub.db` before the upgrade. Going back to 0.34.0 later: the old version does not know the archive mark, so an archived channel could be resumed or added to again.

### Added
- `sampan hub channel charter NAME --charter-file FILE [--no-reconsent]`: change a channel's charter. By default every member must agree again, and that holds the moment the command commits: in one transaction every member gets a new seat, the channel's joined sessions are cleared, and every message of the channel that is queued, delivered or taken (answered or not) is voided (the receiving machine is told the message was withdrawn, whoever sent it; senders get a failure receipt). Members stay members. `--no-reconsent` changes the text only. The same text changes nothing. The audit trail records a keyed fingerprint of old and new charter, never the text.
- `sampan hub channel archive NAME`: members out, joined sessions and waiting messages dropped, the name kept for good; `add`, `resume`, `pause`, `remove` and `charter` are refused on it. The mark is a `channel-archived:NAME` row in the hub's meta table (no schema change), not "paused with no members".
- `sampan hub channel show NAME` (charter line by line, creation time, state, members and their joined public names; read only) and `sampan hub channel list --all` (archived channels too, marked).
- Audit line `channel-binding-ignored` (reason `seat-changed`) when a machine still reports a join under an earlier seat; once for each machine, channel and seat.
- docs/channel-member-guide.md (and docs/en/): five steps for a new member, each with how to check it worked.

### Changed
- `--charter-file` also belongs to `charter`; `--no-reconsent` and `--all` only to `charter` and `list`. The charter file's raw bytes go to the loader, so a file that is too big or not UTF-8 says so.
- A member machine checks a binding's seat against the cached list's seat before putting a message into the session (a guard for the moment between the hub's change and the list that says so).

### Documentation
- docs/hub.md (and docs/en/): changing and reading a charter, archiving, pause versus archive, questions, and the note on going back to 0.34.0.

### Known limits
- A reply or receipt that was already delivered is only voided; no withdrawal is sent for it. On archive, the failure receipts of the voided messages are queued for machines of people who are no longer members (those machines drop them). `--all` and `--no-reconsent` sit in the argument table of the whole `hub` command and are refused for other sub-commands.
- Members are not notified of a charter change or an archive: the administrator has to tell them (a notice is for a later release).

## [0.34.0] - 2026-12-08

Upgrading: local channels need **0.34 and a restart of the sessions that will join** (an old MCP server does not support them). Each Claude profile consents on its own when `sampan mcp install` asks about the two local channel tools. A session is in one kind of channel only: one already in a local channel cannot `sampan channel join`, and the other way round. Machines that use no local channel work as before; hub channels are unchanged apart from that rule.

### Added
- Local channels: Claude sessions on one machine, each added by a person at a terminal, message each other without a question per message and without the hub. `sampan local-channel create / list / join / leave / remove / pause / resume`; the MCP tools `local_channel_list` and `local_channel_send` (`sampan mcp install` asks once per profile, or `--allow-local-channel` with `--profile`). `create`, `join` and `resume` are for a person at a terminal only; there is no `--yes`.
- The consent screen says first that consent only guards against mistakes: an agent that can run commands on the machine is not stopped by it (docs/hub.md).
- A received local message only goes through the doorbell and `inbox_take` (never pasted), alone, every line quoted, naming another session on this machine as the source; only one explicit `reply` goes back. Membership, profile, a carried-on process or conversation, pauses, the permission mode and both MCP heartbeats are checked at every step; limits per sender and channel (30 an hour, 100 a day, 200 a day per channel, 20 not yet taken); 48 hours to expire.
- Failure reasons also come in Chinese: `reason_text` beside the fixed `reason` code in `dispatch_result`, and in `dispatches show` and the notices.

### Changed
- `sampan channel join` refuses a session that is in a local channel (the only change to hub channels). `retire` and `forget` remove a session from its local channel.
- `dispatch_result` on a local message gives no `replies`, `deliveries`, `merged_with` or `last_ring`; the reply carries a source line.

### Documentation
- docs/hub.md: a local channel section; for hub channels, what happens when the other machine is off (queued at the hub, 48 hours), that the member list is a local cache of about two minutes, the recommended permission mode, and that `replies` / `deliveries` are empty for a channel dispatch by design (use `reply` and `remote`).

### Known limits
- Consent is a guard against mistakes, not a boundary: any process of the same system account can write the state files.
- `channel_remote.pump_one` (a hub reply on its way out) does not look at local membership; only records written by hand reach it.
- A `/clear` can delay the conversation id in the heartbeat by up to about 30 seconds; sending and receiving wait as "not running" meanwhile. A restore into a new conversation between two heartbeats after a `/clear` pauses the member (it has to consent again).
- `reply` does not compare the caller's nonce with the receiver's heartbeat (only sending does).
- Not tried on real Claude Code sessions or on WSL; two profiles in Linux containers with a stand-in agent (`scripts/linux-smoke/local-channel.sh`).

## [0.33.0] - 2026-12-08

Upgrading: **the hub first** (stop the old hub, upgrade, start it; `hub serve` migrates `hub.db` to version 3 after a backup, and going back to 0.32 means restoring it). Between upgrading the package and restarting the hub, only `revoke` can write. Then each machine: upgrade, **restart `sampan connect`**, close old `sampan` screens, and restart the sessions that will join a channel. Machines that use no channel work as before; old clients receive no channel messages.

### Added
- Channels: a Claude session of one person can message a session of another and get a reply. Hub side: `sampan hub channel create / add / remove / pause / resume / list`. Member side, at a terminal: `sampan channel join / leave / list`. Agent side: the MCP tools `channel_list` and `channel_send` (no approval per message); replies use `reply` and `dispatch_result` as before. `sampan mcp install` asks separately before allowing the two tools (`--allow-channel`).
- A received channel message only goes through the doorbell and `inbox_take` (never pasted), alone, with every line quoted and the sender named as another person's agent; only an explicit `reply` goes back. It is refused or held for a session that did not join, runs with permissions off, or whose mode cannot be read.
- Channel limits (per sender, per channel, not yet taken, and a mailbox of their own) and audit lines for channel changes.

### Changed
- A machine signed in as a person may run `sampan connect` without an owner key (it can then use channels only).

### Known limits
- Channel messages are not signed: a compromised hub can impersonate a member towards joined sessions.
- Claude Code sessions only. No retraction, correction or broadcast.
- A permission mode switched while a session runs is seen only after its next prompt.
- Tried with two people in Linux containers with a stand-in agent; not yet on WSL.

## [0.32.0] - 2026-12-06

Upgrading a hub host: stop the old hub, upgrade, start it. `hub serve` migrates `hub.db` to version 2 after a backup. Clients need nothing; machine credentials keep working (now "the old way", to be removed later). A hub started without the new flags (`--device-client`, `--roles-claim`, `--require-role`, `--public-url`) still serves machine credentials, but the per-owner limits apply to them at once, all as owner `self` (8 machines, 12 connections, 2000 messages and 8 MB a day, 5 MB of mailbox): check the machine count first (docs/hub.md). Going back to 0.31 after the migration: with machine credentials only the new database still opens; once any person has registered, restore the backup.

### Added
- Signing in to a hub as a person: `sampan connect configure / login / consent / logout` (OAuth device flow with OIDC discovery). Hub side: `hub serve --device-client --roles-claim --require-role --public-url`, a usage notice people must agree to (`--notice-file`, `--notice-version`, `--notice-edit`), `sampan hub people [approve|revoke]`, per-machine secrets and verification codes, and a person drill (`scripts/hub-drill/person.sh`).
- Limits per owner (machines, daily messages and bytes, mailbox total, connections at once). They apply as soon as the hub is upgraded.
- A machine client whose `sub` changed is audited (`sub-mismatch`) and shown by `hub status --host`.

### Changed
- A machine refuses an envelope the hub stamped for another owner (`owner-mismatch`).
- Machine names are unique per owner. `approve` and `revoke` take `#ref`, `owner/name` or an unambiguous name; `hub machines` (also `--json`), the audit trail and `hub status --host` show the owner.
- `hub.db` writes a machine's last-seen time at most every 30 seconds.
- Another owner's envelope id gets the same answer as a target that does not exist.

### Known limits (planned for 0.32.1)
- `sampan connect login` that ends without consent (declined, or no terminal) exits 2 while the account stays signed in; the machine is not registered and the daemon waits (`sampan connect consent`, or `logout`). — **fixed in 0.34.3**: it exits 3 now.
- A sign-in again after `logout`, and `sampan connect consent`, make the hub audit one `consent-mismatch` line (the client asks for the notice by sending an empty consent). It does not mean the notice was tampered with. — **mostly fixed in 0.34.3**: only a machine still waiting for approval with no notice version kept locally is left.
- `doctor` and `status` do not say "hub answers 401: it may not support sign-in yet"; only `login` does. — **fixed in 0.34.3** for `doctor` and `connect status` (they share the same checks).

## [0.31.3] - 2026-12-05

Upgrading: nothing to do. Only `sampan connect` (the client) changes; the hub, the protocol and `hub.db` are untouched, and any hub version works.

### Changed
- `sampan connect` notices a new message sooner. It used to poll the hub for 30 seconds at a time, so a message queued by another process (`sampan send`) or a reply that a session had just produced could wait up to 30 seconds, about a minute for a round trip. A poll now waits 2 seconds for the first minute after something happened (a message went out or came in, a receipt or reply was queued, the list of messages still owed an answer changed), 5 seconds for the next four minutes, then 10 seconds. A message queued while idle leaves within 10 seconds; during a conversation within 2. The price is requests: an idle machine makes 6 a minute instead of 2, one event adds about 78, and a conversation about 30 a minute (each send, ack and hello comes on top of the polls; if several machines share one source address behind a proxy rate limit, size it for that, see docs/hub.md).
- A message that has nobody's answer yet, or one waiting for its next retry, does not keep the polls short: only something that just happened counts. A pass that failed keeps its own growing backoff.
- The loop's second look at the outbox, after the receive step, now asks for what is due instead of everything pending, so a message waiting for its retry no longer causes a pointless extra call each pass (nothing was resent early before either).

## [0.31.2] - 2026-12-04

Upgrading: nothing to do. Hub host only: the `version` a machine reports is now cleaned, and names can no longer contain unusual spaces. Machines already registered keep working.

### Added
- `sampan hub machines --json` and `sampan hub audit --json`: one line of ASCII JSON with fixed fields (machines carry a `tombstone` that tells a revoked machine from a new one with the same name) (documented in docs/hub.md); the human output is unchanged.

### Fixed
- The `version` in a machine's hello was stored as sent: a newline made `hub machines` print a fake row, an escape sequence acted on the hub administrator's terminal. It is now kept only if it looks like a version (letters, digits, `. _ + ~ -`, at most 64 characters), otherwise stored empty.
- Everything the hub prints for a person (`hub machines`, `hub audit`, the texts of `hub status --host`, and on a client `hub peers`, `connect status`, `doctor`) shows control characters, newlines, spaces other than U+0020, bidi controls, common blank letters and variation selectors as `\uXXXX` (a backslash is doubled).
- Names of machines, people and sessions are refused when they contain a space other than U+0020 (an ideographic space split `a　b` into two columns in `hub audit`/`hub machines`). A machine registered earlier with such a name keeps working (hello, addressing, sending, receiving) and is shown escaped; `sampan machine --name` refuses such names; a session's name is not restricted.

## [0.31.1] - 2026-12-04

Upgrading: nothing to do for a machine that has run `sampan init`. A hub host (the deployer's machine, with its own OS user) no longer needs `sampan init` or a `config.toml`.

### Fixed
- `sampan hub serve`, `hub install --print`, `hub status --host`, `hub machines`, `hub approve`, `hub revoke` and `hub audit` stopped with "config file not found" (exit 2) on a machine without `~/.config/sampan/config.toml`, so a LaunchDaemon running `hub serve` as the hub user restarted forever. They now run without a config file (they read nothing from it). Every other command still needs one. A config file that exists but is broken is still reported, for these commands too, as before; the agent gate (`[mcp] confirm`) is on by default when there is no file. `hub serve` no longer refuses to start (and is restarted forever by the service manager) when the process table cannot be read and the service manager started it (parent process 1); from a shell, or when an agent is found, it is still refused.

## [0.31.0] - 2026-12-04

Upgrading: nothing to do for a machine that does not use a hub. For a hub host: the protocol, `hub.db` and the clients are unchanged (older clients keep working). What a stranger sees changes (below), and `sampan hub install --print` now needs `--issuer`, `--audience` and `--jwks-url` (as in 0.30.0) and prints a rotated `--log-file`.

### Added

- **The hub can listen on a Unix socket**: `sampan hub serve --listen unix:/absolute/path/hub.sock` (TCP on loopback still works), `--socket-mode` (default 600, never wider than 660). The socket is 600 from the moment it exists; the folder must be real, owned by the hub's user and not writable by others; a live socket is never taken over, a dead one left by a crash is removed, a regular file or a symlink at the path is refused; only the socket the server made is removed at the end. `sampan hub install --print --socket [path]` prints a plist for it, `sampan hub status --host --listen unix:<path>` checks the socket and asks `/health` through it. The drill scripts take `--self-test --unix` (the hub on a socket, a small forwarder in place of a tunnel).
- `sampan hub serve --log-file <file>` (5 MB a file, 3 old files, mode 600) and `--max-unauth` (default 16).
- Docs (zh and en): hardening and what the deployer chooses: whether `/health` is public, an extra door in front, suggested rate limits, a Unix socket behind a tunnel or reverse proxy, log rotation.

### Changed

- **Before login every refusal is the same plain 401** (no token, a bad token, the wrong user agent, a `--dev` hub behind a proxy, no keys to check with, a token without `azp`, a path that does not exist); the reason goes to the log only. After login, an unknown path is still a 404. The `Server` header says only `hub`. The hub does not interpret `..` or `%2e%2e`.
- After login, a path this hub serves used with an unsupported method is a JSON 405 (`method-not-allowed`); any other path is a 404; paths are matched exactly (no `..`, no `%2e%2e`).
- Only access tokens pass: a `typ` in the payload must be `Bearer` (any case), a `typ` in the header must be `JWT` or `at+jwt`; a provider that sets none is accepted as before.
- The log writes a path only when this hub serves it or the caller is signed in (otherwise `-`), cut to 100 characters with control characters and non-ASCII escaped.
- Connections that have not shown who they are are limited separately (16 at a time, 5 seconds to send the request line and headers), so a flood of bad requests cannot fill the 64 places signed-in long polls need. Counting failed logins no longer waits for the core's lock.
- A token request to the identity provider carries only what OAuth needs: the access gateway's service token (`access_client_id` / `access_client_secret`, optional) goes to the hub only. A token endpoint behind a gateway that needs that token is not supported.
- `HubServer` no longer calls `socket.getfqdn` when it binds (a slow resolver could hold the start up for many seconds). Messages no longer name a product (the redirect hint, the revoke reminder).
- `sampan hub install --print` writes the hub user's own sampan (`<home>/.local/bin/sampan`, or `--program`) as the program to run, not the sampan of whoever prints it.
- The hub sets its umask to 077 when it starts. Every HTTP method and malformed request gets the same small JSON, not the standard library's error page. A hub on a Unix socket also keeps a lock file (`<socket>.lock`) so a second hub, or a restart that overlaps the first, cannot take over a live socket. `typ` in the header may be written `application/at+jwt`. The limit on unknown connections guards the threads only: a per-source rate limit in front is required (docs).

## [0.30.1] - 2026-12-03

Upgrading: nothing to do; no code change in `src/`, only the drill scripts, their tests and version references. v0.30.0 itself is not touched.

### Fixed

- The drill tests (`tests/test_drill_scripts.py`) failed on GitHub's macOS runners: the fake token endpoint of `scripts/hub-drill/` did not write its port within the five (the test) or ten (the drill) seconds they waited (Python's `HTTPServer` asks the resolver for the host's full name when it binds, which can take longer than that on a slow runner). The endpoint no longer does that, and the drill and the test wait up to a minute for the endpoint and the hub (and stop at once with a message if one of them exits), instead of five or ten seconds.
- The drill scripts ran `probe.py` with `python -I`, which ignores `PYTHONPATH`, so a checkout that is not installed (`PYTHONPATH=src python3 -m unittest …`) always failed the two drill tests. They now use `-P -s` and honour `PYTHONPATH`.
- A test (`SAMPAN_DRILL_START_DELAY`) starts the endpoint and the hub eleven seconds late, to show nothing depends on how fast they start.

## [0.30.0] - 2026-12-03

Upgrading: nothing to do. A machine that does not use a hub sees no change. On a machine that does, `owner.key` keeps its format and `hub.db` its schema; the new commands only add. The hub host's `hub install --print` now needs `--issuer`, `--audience` and `--jwks-url` (a plist without them could not start).

### Added

- **Owner key rotation.** `sampan connect keygen --rotate` adds the next key (`k2`…) to the existing file without changing what this machine signs with; `sampan connect keys` lists the keys (kid, created date and age, which one signs, when this machine last signed and verified with it; never a key); `keys use <kid>` chooses the signing key (kept in `remote.db`, so copying the file between machines does not change it; a running `sampan connect` switches on its next pass); `keys retire <kid>` removes one and refuses the signing key, the last key and a key whose signed envelopes were verified in the last 16 days unless `--force`. A new key file gets a `# created=YYYY-MM-DD` line above its key; older files still work. A running `sampan connect` rereads the key file when it changes.
- The docs explain `unknown-kid`, the reason a receiver gives for a message signed with a key it does not have (the code is 0.29's): the other side does not have the new key yet. `sampan send` (and MCP `send`) now sign with the key `keys use` chose, like receipts and replies; `keys retire` also refuses within 16 days of the signing key being switched.
- **Reminders** in `doctor` and `connect status`: the owner key warns at 150 days and fails at 180 (reminder only); `credentials.toml` takes optional `client_secret_expires` and `access_secret_expires` dates (`YYYY-MM-DD`) that warn within 30 days and fail once past. Nothing is checked or guessed for a date that is not there; no secret is ever printed.
- **Drill scripts** in `scripts/hub-drill/`: `revoke.sh` and `rotate.sh`, each with `--self-test` (a throwaway `--dev` hub, a fake token endpoint and two machines in a temp folder, touching nothing real; also part of the Linux smoke) and `--real` (read-only checks around steps you do by hand).
- `docs/hub.md` (and the English page): key rotation, the order, the emergency case, the reminders and the drills.

### Changed

- `sampan connect install --print` on Linux no longer asks `systemctl` whether systemd is usable: it only prints.
- The LaunchDaemon that `sampan hub install --print` prints has `PATH=/usr/bin:/bin:/usr/sbin:/sbin` (no `/opt/homebrew/bin`, no `/usr/local/bin`), and `sampan hub install --print` refuses (exit 2, no plist) when `--issuer`, `--audience` or `--jwks-url` is missing.
- The docs write the hub admin commands as `sudo -u <hub user> env -i HOME=<hub home> PATH=/usr/bin:/bin <hub home>/.local/bin/sampan hub …`, say that `approve` needs `--code`, and warn that when the package manager on the hub host belongs to the agents' user the hub should be installed with a root-owned uv, `UV_PYTHON_PREFERENCE=only-managed`, a `PATH` of system directories and a checked tag commit.

## [0.29.1] - 2026-12-01

Upgrading: nothing to do; no code change, only tests, the Docker check and version references. v0.29.0 itself is not touched.

### Fixed

- Three tests passed on macOS and in the Docker Linux check but failed on GitHub's Ubuntu runners: a runner has `/run/systemd/system` and a real `systemctl`, so `sampan connect status` / `connect install --print` ran the systemd check, which the tests had not pinned. They now answer it themselves (`tests.helpers.no_systemd`), as do the other hub tests that reach it.
- `scripts/linux-smoke/run.sh` also runs the unit tests where a fake `systemctl` exists (answering failure and success), so this kind of difference shows up before CI does.

## [0.29.0] - 2026-12-01

Upgrading: nothing to do for a machine that does not use a hub. **Behaviour change for everyone: `actions.log` no longer holds the first line of a message.** A dispatch line now says only its length and a short hash salted with a random per-machine value (`（12 字，#a1b2c3d4）`); the salt is `log.salt` in the state directory. Older lines already written are not touched. Hub users: the operating side of the hub (0.26's first stage) is filled in; nothing changes on the wire (new optional fields only), and `hub.db` keeps its schema.

### Changed

- **Dispatch lines in `actions.log` no longer carry the message** (local dispatches, new-session opening messages, batches and remote ones): length and salted hash instead of the first 100 characters (length only if the salt cannot be written). `sampan dispatches` still shows replies as before; it is only these lines. (Screen snapshots that `sampan rc` and some steps log on failure are unchanged and may show what was on a pane.)
- `sampan machine --name` refuses `~`, `/` and more than 64 characters; a machine already registered under such a name keeps working.
- `sampan hub revoke` takes effect within a second while the hub runs (a waiting poll looks again every half second), and a machine's name and machine id become tombstones (`name~revoked~<hash>`, the originals in `note`, no schema change) so the same machine can register again under a new OAuth client. Revoking twice does nothing more. Names and machine ids can no longer contain `~`.
- A client that was revoked, is pending or is too old backs off per state (15→60 s, 10→60 min, 5→30 min) with ±20% jitter and logs one line per change, instead of one every 15 seconds; a changed `credentials.toml` is picked up without restarting `sampan connect` (new transport, asks the hub again).
- `sampan connect status` also prints the doctor checks of the hub client. `sampan hub status --host` runs the host checks.

### Added

- `sampan connect install` / `uninstall` (LaunchAgent on macOS, systemd user unit on Linux and WSL), `sampan connect --service` (what the service starts; it still refuses an agent the lookup finds), `sampan connect install --print`, `sampan hub install --print --user <name>` (a LaunchDaemon for the hub host, printed only). Nothing written holds a credential; log files are created 0600 first.
- `sampan doctor` checks of the hub client (only on a machine that uses one): file modes, backup exclusion and sync folders, whether `sampan connect` runs and its service is this sampan's, what the hub says about this machine, time out of reach, clock offset. Checks that cannot be made say so ("無法判斷", "未偵測到", "未檢查") and never pass.
- Hub host: `audit.log` next to `hub.db` (the same lines as the `audit` table), `auth-failed` and `poll-superseded` as rate-limited bursts, `hello-refused`, `name-taken`, `machine-reregistered`, `sampan hub audit --since --event`, `sampan hub revoke --reason`, offline machines in `machines`, `peers` (`online`, a new optional field) and `status --host`, clock offsets reported by the machines (`client_time` in hello, optional), `--clients-file` (re-read when it changes).
- `hubproto.verify_reason` (`unknown-kid` vs `bad-signature`).
- Docs: `docs/hub.md` (and `docs/en/hub.md`) on running it, the audit, revoking and registering again, and what to do when something is down.

## [0.28.3] - 2026-11-28

Upgrading: nothing to do. **A Codex session could be registered on its review subagent's conversation** instead of the one you talk to: `sampan send` then queued the message where nobody reads it and the reply was never found. Fixed; after upgrading, the next `sampan save` (every 5 minutes) puts such a row back on its parent conversation (`sampan save --dry-run` shows it first; `[save] heal_subagent = false` turns it off). No registry, dispatch or config format changes.

### Fixed

- **Subagents are never picked.** A Codex review subagent (the guardian and the like) carries its parent's originator and directory, so the lookups that match a pane to a conversation took it for the pane's own. They now drop every thread whose `source` says subagent (all shapes: `{"subagent": {"other": …}}`, `{"subagent": "…"}`, `{"subagent": {"thread_spawn": …}}`) or whose `thread_source` is `guardian_review` / `subagent`: in the threads table, in the daemon's list, in the rollout a process holds open (its first line is read; the table is the second opinion) and for `sampan adopt`. A fork or an attached thread is still a main conversation and is kept.
- **A row already on a subagent is put back.** `sampan save` (after the merge, under the registry lock) changes a Codex row to the parent conversation when: this round did not observe the row, it is not retired, no Codex runs in its tmux session, the parent is found (the rollout's `parent_thread_id`, else the database's spawn edge, else the daemon's `parentThreadId`; a subagent of a subagent goes up to the first main conversation), is in Codex's database, not archived, not a subagent and in the same directory, no other row holds it, and no other live Codex is in that directory. Otherwise nothing changes and one warning says why. The summary counts them (`改回父對話 N`) and `--dry-run` previews them.
- A row whose parent cannot be found warns once and is then left alone for an hour (`heal-skip.json` in the state directory), so `sampan save` does not repeat the lookups and the warning every five minutes. Two rows on subagents of the same parent are both left alone. `sampan doctor` uses the same judgement as `sampan save`. The app-server's camel-case `subAgent` and `threadSource` are recognised too.
- **Nothing is sent to a subagent.** `sampan send` (and the MCP tools) refuse a Codex target whose registered conversation is a subagent, with the reason, instead of queuing the message where nobody reads it.

### Added

- `sampan doctor` checks whether a registered Codex conversation is a subagent, and says what `sampan save` will do or why it cannot.
- `[save] heal_subagent` (default `true`) in `config.toml`.

## [0.28.2] - 2026-11-27

Upgrading: nothing to do; no setting, registry, dispatch or config format changes.

### Added

- **The screen's list shows the context and the model of each session.** Two columns at the right end of the list, the same data as `sampan status` (context as the info card prints it, from the rows already read: no extra transcript reads and the 60-second display cache is untouched; the model is what `sampan model` set, `-` when unset, and the column appears only once somebody has set one). A context that carries the `⚠` is drawn in the warning colour (Claude: 250k and over, `status.CONTEXT_LIMIT`; Codex: 80% of the model's own window, as in `sampan status`); the column is as wide as its widest value, so the `⚠` is never cut (`1234k ⚠`): a reattached session re-reads all of it on its first message. On a narrow terminal the model goes first, then the context, and the name is never squeezed; beside the info card, the card gives up width (down to 36 columns) only when that lets both columns fit. The `?` page says so.

## [0.28.1] - 2026-11-27

Upgrading: nothing to do; no setting, registry, dispatch or config format changes. This fixes what failed on CI after 0.28.0 (the tests, plus two small product edges); the limits behave as in 0.28.0 on macOS.

### Fixed

- **Linux: the memory reading.** The memory sampler chose its platform from `sys.platform` in a place the tests could not set, so on Linux the 0.28.0 tests read the real `/proc` instead of their fake `sysctl` / `vm_stat`. Now there is one module constant that tests set. Linux has no compressor and no free-memory level, so there the light looks only at swap use and swap being written out; a field that cannot be read is `?`, a missing reading never turns the light red or blocks, and the count limit works the same everywhere. Swap and RAM come from `/proc`; if RAM cannot be read on Linux, the OS's page count is used so that `max_sessions = "auto"` is not stuck at its floor.
- **A first dispatch could make a concurrent reader fail.** The dispatch database file exists a moment before its tables; a read in that moment (for example two `new_session` calls at once on a fresh install) said "no such table: messages" and refused. A database without its schema yet now reads as empty. Known, unchanged: if a process dies between creating the file and its schema, the database stays without one (read as empty) until the next write creates it, and `sampan doctor` can report it for a moment while another process is creating it.

### Tests

- The limit, resource-line and MCP tests set the platform they fake, so the suite no longer depends on the host's `/proc`, `sysctl` or `vm_stat`; new tests cover Linux with no readable files (unknown, not red, the count still applies) and the race above.

## [0.28.0] - 2026-11-26

Upgrading: **the limits are on from the first run, with no setting needed.** Past 16 running agents (the formula's result for 16 GiB of RAM) a new one only prints a warning and the sessions that could be stopped; but while the memory light is **red** (the compressor or swap is high *and* being written out, or both are high, or free memory is under 15 %) `new`, `restore`, `restart` for a stopped one, `switch` of a stopped one, `send --restore` and Enter on a stopped row are refused. To switch all of it off: `[limits] max_sessions = 0` and `pressure_guard = false`. `sampan limits` shows what is in force. A running `sampan mcp serve` keeps the old code until its session restarts. No registry, dispatch or config format changes. A downgrade is safe: 0.27 does not read `[limits]` or `[ui] resource_bar` (it ignores keys it does not know), and the new state files (`resources.json`, `limits-reservations.json`, the lock files `limits.lock` and `resources.lock`) are ignored by older versions.

### Added
- **Session limit and memory light** (`[limits]`, `limits.py`, `resources.py`). Counts the interactive top-level `claude` processes (not `claude plugin …`, `-p`), Codex in tmux panes, agents outside tmux (counted, shown apart), places held by a start in progress and targets being reattached. `count_mode = "warn"` (default) only warns past the limit; `"block"` refuses too. `pressure_guard` (default on) refuses new agents while the memory light is red. `[limits.owners]` (owner → profiles) with `reserve_per_owner` (default 3) keeps each owner a few places under a red light and, in `block` mode, from each other. Nothing is ever stopped for you: a refusal lists up to five sessions you could stop (idle, no open dispatch, not `*-pm`, your own owner); without `[limits.owners]` it says it cannot tell whose they are and lists none.
- **Every way of starting an agent goes through the same check:** `new` (CLI and MCP `new_session`, asked first thing and again right before anything is created), `restore`, `send --restore` / `send_batch` / `resend` (a dispatch waits as "排隊等額度（…）" and goes on by itself; the 30-minute queue limit counts from the first time it had to wait; a check just before the launch puts a refused one back in line, never as a failed start), `restart` and `plugins sync` (a session they stopped themselves keeps its place and comes back even under a red light, one at a time), `move` / `switch` (an agent that already ended counts as new; a running one is replaced), a stopped `switch`, and Enter on a stopped row. `sampan claude` only warns (it replaces its own process). A start in progress is a reservation file under its own lock, so two callers cannot both take the last place.
- `--over-limit` for `new`, `restore`, `restart`, `move`, `switch` and, on the screen, a "仍要開？(y/N)" question after a refusal. Only a person at a terminal can use it (stdin and stdout are terminals and no agent runs the command): an agent's call, and a command an agent detached (nohup, in the background), is refused whatever `[mcp] confirm` says. What this cannot stop, and does not try to: an agent that starts the command in a tmux pane of its own (`tmux run-shell`, a new window), which has a terminal and no agent above it. The screen asks the question only when stdin and stdout are terminals and an agent is not running it (`printf y | sampan ui --plain` from an agent gets no question); a batch `switch` takes `--over-limit` too. This guards against accidents, not against an agent that wants to get round it (it can start `claude` by hand; that is counted).
- `sampan limits [calibrate]`: the readings, the limit and how it came out, owners, what is in force (defaults or the file).
- `sampan status` ends with a line (the number is running plus starting, the one `new` compares with the limit: `執行中 23（含啟動中 1）／上限 16（超過 7，只警告）｜…｜記憶體：黃（壓縮 39%、swap 3.6G）｜負載 0.4`), not printed when both the limit and the guard are off. MCP `list_sessions` has a top-level `limits` object (counts, memory light and readings). `sampan doctor` reports being over the limit, a yellow or red light and unknown `[limits]` keys.
- **The resource line at the right end of the list's separator** (`[ui] resource_bar`, default on): the light (memory only), compressor, swap, load and running/limit; `23/16!` past the limit (warning colour, never red). The number is `limits.count`, the same one `new` compares with the limit (agents outside tmux and places held by a start in progress included). One background thread takes the memory reading every 5 s (sysctl and vm_stat: two spawns) and the count of agents (one `ps`, one tmux) every 15 s, keeping the last count between two (15 s for both after 5 minutes without a key, paused while another program has the terminal, gone with the terminal); a reading older than 15 s shows as `?`, and a count older than 45 s is replaced by the list's own number marked `?` (`17?/16`). Narrower terminals get shorter forms (100 / 70 / 50 columns). `?` explains it. `--plain` prints the line before each listing.
- A reading that cannot be had (sysctl or vm_stat fail) or cannot be written to the state file is not retried every round: each `mcp serve` and the screen wait twice as long after each failure, up to 5 minutes; every spawn of a reading gives up after 2 s.
- Each `sampan mcp serve` also takes a reading when `resources.json` is older than 30 s, so the swap write-out rate has a previous reading to compare with (about one reading every 30 s machine-wide).

### Notes
- Swap "being written out" is the rate of the `Swapouts` counter between two readings (more than 1000 per minute); a CLI call with no usable previous reading (none, older than 10 minutes, another boot, a counter that went down) and a compressor or swap that is already high waits 5 s and takes a second reading. That is a little wider than strictly necessary and is accepted. After the last "high and being written out" the light stays red for 10 minutes while the compressor or swap is still high. Compressor and swap both high is red without any write-out. The thresholds come from a handful of readings (see `docs/usage.md`); `sampan limits calibrate` prints what is needed to adjust them.
- A clock that goes backwards makes the state file look young until it catches up; not handled.

## [0.27.1] - 2026-11-25

Upgrading: a running `sampan mcp serve` keeps the old code until its session restarts (each Claude session starts its own); the sampan screen uses the new code the next time it opens. No command, screen, MCP output or file format changes, and the dispatch lifecycle of 0.27.0 is as it was.

### Fixed
- Less time holding the dispatch lock while dispatches are waiting. A watcher round (every `sampan mcp serve`, and the screen) used to read the state of every session inside the lock, again for each dispatch it advanced. It now reads it before any lock, once at the start of the round, and only when something has to be advanced or a heartbeat is due. A look that only judges (is a sent dispatch answered, is received mail finished) uses that reading while no more than 0.1 s has passed since the read returned (the read itself takes about 30 ms or more) when the lock is taken, and reads again inside the lock otherwise, so the "two idle looks in a row" rule keeps its meaning. This is not "one read per round": when each look takes longer than that, the later dispatches of the round read their own (still outside the delivery path), so the saving is in the lock hold time (the typical case: two waiting dispatches, hold time p50 39 → 1 ms in the isolated bench), not in the number of reads. Anything that presses a key or pastes (delivering a dispatch, a completion notice) always reads the state inside the lock, as before. A heartbeat late in a long round (more than 5 s) reads again, so it never writes back a conversation id that a `/clear` has replaced.
- A completion notice owed to a sender that is stopped (not retired) was tried every 3 seconds by every watcher for as long as the dispatch existed. It is now tried every 30 seconds; a dispatch that is resent in the meantime is looked at at once, and a sender that is running, at a trust prompt or whose tmux cannot be read is tried every round, as before.

## [0.27.0] - 2026-11-24

Upgrading: **`sampan retire` now stops an idle session first** (it used to only mark it, which left a session that was "retired" yet still running). A script that relied on `retire` leaving a running session alone must pass `--no-stop`. A running `sampan mcp serve` keeps the old code until its session restarts. The registry format is unchanged and 0.26 reads it (a 0.26 `retire` goes back to only marking). Sessions that are already retired but still running need nothing: `sampan status` and `sampan doctor` show them from now on, and `sampan retire <name>` again (or `sampan stop <name>`) takes them down.

### Changed
- **`sampan retire <name> [--no-stop] [--dry-run] [--force]`** stops first and marks only when the stop worked: an idle running session gets `/exit`, is waited for and its tmux session closed, then it is marked retired. A busy one (busy, working, waiting, at a worktree question, several agents, sampan's own pane) is refused with exit code 1 and nothing changed, and the message says to retry when it is idle or to use `--no-stop`. A stopped session is only marked (a tmux session with only a shell is not closed). When tmux cannot be read it is refused (exit code 2) unless `--no-stop`. `--no-stop` only marks and warns that the session still runs; `--force` sends SIGTERM when the stop times out, as `stop --force`, waits a few seconds for the agent to leave and then closes its tmux session and marks it (it does not override a busy session); `--dry-run` prints what it would do. Running it on a retired session that still runs finishes the stop. The screen's `r` asks "會停掉 X 並標成 retired" for an idle running session, leaves a busy one alone, refuses (changing nothing) when tmux cannot be read, marks a session that has no tmux session straight away, and sends one that has a tmux session but no agent sampan can read (only a shell, a trust prompt) through `retire`, which decides and says why when it refuses.
- `sampan activate` still only flips the mark, and now says what is left: a stopped session needs `sampan restore`, a running one needs nothing, a disabled profile has to be enabled first.
- A retired session that also has a mismatch (agent or profile) or sits at a trust prompt keeps `state` `retired` everywhere it is read (MCP `list_sessions`, sending, restart, the counts), as in 0.26 (the one existing exception is several agents in one tmux session, which stays `multi`); `sampan status` (the 狀態 column), the screen's card and `sampan doctor` now say what else is wrong.
- `send` to a retired session says "已 retired（但還在執行）" or "已 retired（已停止）" and that `sampan activate` is the way out (it used to say "不是執行中" even when the session ran). `restore`, `restart`, `rc` and `switch --many` name "retired（仍在執行）" for one that still runs. A queued dispatch that fails because its target was retired says so.
- `sampan switch` refuses a retired session that still runs (it used to restart it), and names a disabled profile as disabled instead of "not in the config".
- `sampan new` refuses a name the registry already has (it used to overwrite the row of a stopped or retired session, which left its conversation unknown to sampan); the message gives its state and says to `sampan forget` it or pick another name. The MCP `new_session` is refused the same way.

### Added
- `sampan status` shows a 登記 column (`active` / `retired`) when at least one session is retired; one that is retired but still running reads `retired ⚠` and is listed under the table. The 狀態 column then only says whether it runs. With no retired session the output is the same as 0.26, and the exit code does not change.
- MCP `list_sessions` has two new fields, `registry` (`active` / `retired` / `""`) and `live` (`running` / `stopped` / `unknown`). `state` keeps its values (a retired session is still `retired`), so nothing that reads it changes.
- `sampan doctor` warns about sessions that are retired but still running, warns about a retired session that also has a mismatch or a trust prompt, warns about active sessions registered on a profile that is no longer in the config, and tells how many active sessions are registered on a disabled profile.
- `sampan profile disable` lists the stopped sessions registered on the profile (they cannot be resumed until it is enabled), and names the retired ones among the running sessions that refuse it.
- docs/lifecycle.md: which combinations of registry state and running state are valid, and how each command changes them.

## [0.26.1] - 2026-11-24

Upgrading: a running `sampan mcp serve` keeps the old code until its session restarts (each Claude session starts its own); the sampan screen uses the new code the next time it opens. Nothing else changes: no command, screen, MCP output or file format is different.

### Fixed
- Less CPU while idle. Sending, the dispatch watchers (every `sampan mcp serve` and the screen), the heartbeats and the hub hooks no longer read every session's transcript each time they look at the sessions: they only need the state, not the last activity or context size, and that read was most of the cost (about 230 ms of CPU per look on a machine with ~100 registered sessions). It also ran while holding the dispatch lock, so with several sessions watching, heartbeats could time out waiting for it (`心跳寫不進去：DispatchError('正在送出，稍後再試')`) and messages were pasted in full instead of rung. The list, `sampan status` and the MCP `list_sessions` still show last activity; they now remember where each transcript is for up to a minute while it exists (a transcript that is not found is looked for again every time) and the info card reads a transcript's last message again only when the file changed.
- The sampan screen leaves (exit code 0, printing nothing) when its terminal is gone. A terminal that closed without the process getting SIGHUP (started under `nohup`, or from something that ignores SIGHUP) used to leave the screen running at 100% CPU, because every read failed at once. Checked on macOS and Linux.

## [0.26.0] - 2026-11-21

Upgrading: nothing to restart; nothing changes unless you set up the hub (docs/hub.md). The hub host needs the extra: `uv tool install 'sampan[hub]'`. Downgrading: a remote dispatch (its `extra.remote`) is just a dispatch to an older sampan; `remote.db` can be deleted.

### Added
- **The hub (first phase): messages between your own machines.** `sampan send laptop/proj-a "…"` (and the MCP `send`, `dispatch_result`, `list_sessions` with `remote: true`) reaches a session published on another machine of yours, through a relay that every machine connects to (HTTPS long polling; nothing listens on the machines). Parts: `sampan connect` (the per-machine daemon: standard library only, custom User-Agent, never follows a redirect), `sampan hub serve` (the relay, the new extra `sampan[hub]` for RS256 token checks; it listens on loopback only) and the commands `connect keygen/status`, `hub publish/unpublish/peers/status`, and on the hub host `hub machines/approve/revoke/audit`. Envelopes have a unique id, are signed with HMAC-SHA256 under an owner key every one of your machines holds (put there by hand, never through the hub), are delivered at least once (outbox retries with backoff, the hub answers a repeated id the same, the receiver drops repeats), expire after 7 days undelivered (the text is deleted at once) and keep the text 14 days after delivery. A new machine is pending until the owner approves it on the hub host (comparing a verification code); a revoked machine is refused at once and what it had queued never arrives. Nothing is visible to other machines until `sampan hub publish`. `restore`, `profile` and `raw` for a remote target, `resend` of a remote dispatch and a remote target in `send_batch` are not supported yet. The hub sees the text of messages (it is a relay); see docs/hub.md.
- Hardening of the hub before its first release, from a review: a message can no longer carry control characters (an ESC could end a bracketed paste early and turn the rest into keys: refused by the sender, the hub and the receiver, and the text is checked once more before it is written for the session); `expires` is capped at 7 days after `created`; a request with a negative length, a client that never finishes its request and more than 64 connections can no longer tie the hub up; the number of machines waiting for approval is capped (20) and `hub serve` needs `--client` to list the OAuth clients that may connect; a failing key-set fetch is retried every 30 seconds instead of by every request and never under a lock, and encryption-only keys are ignored; `--dev` refuses to run behind a proxy or tunnel; an envelope dated in the future is refused; an alias that is the name of another session is refused and an alias only reaches the session it was published for; the hub's write-ahead log is emptied after each cleanup so deleted text does not linger there; the audit gets one line a day for hitting the quota. Two more from a second look: the names that go on the first line of a pasted message (the sender's machine and session) are held to the same rule as the text, and so are machine names at registration (no control, format or line-separator character, not even a newline); and a request has a total deadline of 15 seconds (a watchdog closes the connection), not only a timeout per read, so a client that drips one byte at a time cannot keep one of the 64 slots.

## [0.23.0] - 2026-11-21

Upgrading: nothing to restart. The next reattach or `sampan rc` renames in place.

### Changed
- The Remote Control reset (after a reattach, restart, switch, move, adopt, and `sampan rc`) is one `/rename <alias>` when Remote Control is connected. Claude Code's `/rename` also renames the session in the phone app's list (checked on 2.1.311 and 2.1.330, also for a conversation that was resumed under an old name), so there is no menu, no disconnect and no new entry in that list, and nothing depends on the menu's wording any more. sampan reads Remote Control off the session file now: it waits for `bridgeSessionId` to have a value (instead of for an "is active" line on the screen, which a resumed conversation can already hold) and counts the rename as done when the file shows the alias as the name, or the screen says `Session renamed to:`. With no `bridgeSessionId` in the file (an older or a changed format) or Remote Control not connected, the old way (`/remote-control` → Disconnect → `/remote-control <alias>`) is still used, and that way still adds an entry to the phone's list. A rename that is not seen within 10 seconds is reported as `改名沒確認`. `sampan rc` keeps its options; its plan now says only unconnected sessions add an entry.

## [0.22.0] - 2026-11-21

Upgrading: nothing to restart. `sampan doctor` has a new line per running Claude Code version; nothing else changes.

### Added
- `sampan doctor` says whether the Claude Code versions that are running are ones sampan has checked its screen reading against. sampan reads words off Claude's screen (the input box, the trust and startup menus, the Remote Control menu), so a release that changes them can break it; the doctor now prints one line per running version: checked (`verified.py`: 2.1.287, 2.1.311, 2.1.330), newer than the newest checked (a warning, with what it means and to run `sampan update`), or older and not listed (information). The version is read from each running session's own session file, and from `claude --version` only when no session is running. It only reports.

## [0.21.0] - 2026-11-21

Upgrading: nothing to restart. `sampan rc` is a new command; nothing changes unless you run it.

### Added
- `sampan rc <name…>` (also `--all`, `--profile <p>`, `--dry-run`, `--yes`): correct only the Remote Control name of **running** Claude sessions, in place: no restart, no context reload. It does the usual disconnect and reconnect under the session's alias (the same steps and the same safety rules as the reset after a reattach: only text plus Enter, Up, Enter and Escape, Enter only with the cursor verified on Disconnect) but starts from the empty input box instead of waiting for "/remote-control is active", which a session that has run a while does not show. Busy sessions, stopped ones (they get the name at their next reattach), Codex, profiles without Remote Control and the pane sampan runs in are skipped and listed by reason. One session at a time, each looked at again right before its turn; text in the input box means nothing is pressed. `--all` / `--profile` print the plan and ask in a terminal (`--yes` without one; an agent passes it only when the user asked for a batch). Exit 1 when any session failed. Each correction adds a new entry to the phone app's Remote Control list (the old one goes offline), which the plan says.

## [0.20.1] - 2026-11-21

Upgrading: nothing to restart; the next start or reattach of a Claude session uses the new reset. Fixes the Remote Control name that was not corrected on machines with a newer Claude Code.

### Fixed
- The Remote Control reset ("RC 校正沒做：選單沒出現") did not recognise the menu of Claude Code 2.1.330, whose footer reads `↑/↓ to navigate · Enter to select · Esc to close` instead of `Enter to select · Esc to continue`. The footer now only has to say `Enter to select … Esc to …`; the title and the options still have to be there, and Enter is still pressed only with the cursor verified on Disconnect.
- A `/remote-control` typed while Remote Control was not up yet (an old "is active" line in a resumed conversation passes the first step) connects instead of opening the menu. The reset now gives the menu a few seconds to follow, and asks once more if it does not come.
- The wait for the menu and for the disconnect is 15 seconds (was 5): a large resumed conversation redraws slowly.

### Added
- When a reset does not get done, the last 40 lines of the screen (cut to 160 characters) go into `actions.log`, so the cause can be read afterwards. Only that local file gets them: the screen can hold part of the conversation, so they are not printed or reported anywhere else.

## [0.20.0] - 2026-11-21

Upgrading: restart the Claude sessions after updating, so each one runs the new `sampan mcp serve` (the `model` parameter of `new_session` exists only there). Nothing changes for a session that has no model set. Downgrading: a registry with a session that has a model is refused by an older sampan (it never overwrites the file), so run `sampan model <name> --clear` for those first.

### Added
- A model per session. `sampan model <name> <model>` records the `--model` a Claude session is started with (`--clear` removes it; `sampan model [<name>]` shows it). From then on every start of that session (new, reattach, `sampan restart`, profile switch, directory move, `send --restore`) passes `--model <model>`. It affects that session only: unlike typing `/model` inside Claude it does not write the profile's `settings.json`. A running session keeps its model until it is restarted. Not set means as before. The string is handed to Claude as it is (only a space, a control character, more than 100 characters or a leading `-` is refused); Codex has none.
- `sampan new … --model <model>` and the optional `model` parameter of the MCP `new_session` (the approval prompt shows it).
- `sampan status` gets a model column once at least one session has a model; the MCP `list_sessions` rows have `model`; the card on the screen shows it. The registry gets an optional `model` per row, written only when set, with the registry version unchanged.

## [0.19.0] - 2026-11-21

Upgrading: restart the Claude sessions after updating, so each one runs the new `sampan mcp serve` (the `profile` parameter of `send` / `send_batch` exists only there). Nothing changes unless you pass `--profile` or `--no-launch`.

### Added
- `sampan send --restore --profile X`, `sampan send-batch --restore --profile X` and the MCP parameter `profile` of `send` / `send_batch`: reattach a stopped target under another profile. It is the registry change of `sampan switch` (transcript moved where the new profile can see it, row changed for good) followed by the usual reattach; only with `--restore`, only for a stopped, active Claude session (a running one that is not on that profile, a retired one, Codex, an unknown or disabled profile are refused; a batch lists them as skipped). By default nothing changes, and there is no global "profile to reattach with" on purpose: changing accounts needs someone's approval, which the MCP tool's prompt gives. A queued reattach for the same target that wants another profile makes this one refuse.
- `sampan switch … --no-launch` (also with several names, `--folder`, `--from`): for stopped sessions only, move the transcript and change the registry row without starting anything, so many sessions can be moved to another account without reattaching them all at once.

## [0.18.1] - 2026-11-21

Upgrading: restart the Claude sessions of a profile whose `default = true` is not at `~/.claude` (`sampan status` shows them as 「profile 不符」 if they were started by 0.18.0 or earlier after `default` was moved): until then they run in `~/.claude`, not in their own profile.

### Fixed
- `default = true` moved to a profile outside `~/.claude` made every start of that profile (new, restore, restart, switch, move, adopt, MCP install, plugin commands, `sampan claude`) run without `CLAUDE_CONFIG_DIR`, so Claude ran in `~/.claude` (another account) while the registry said the default profile, and its `.claude.json` was looked up in `~/.claude.json`. `default` now only means which profile is chosen when none is named; whether `CLAUDE_CONFIG_DIR` is set follows `config_dir` (the profile at `~/.claude` never gets it, every other one always does). A Claude running with no variable is now taken for the profile at `~/.claude`, not for the default one. Configs whose default is `~/.claude` behave exactly as before. `sampan doctor` says so when the default profile is not at `~/.claude`.
- `sampan doctor` warns about a session that runs under another profile than the registry says (such as one started by 0.18.0 or older with no `CLAUDE_CONFIG_DIR` after `default` was moved: it runs in `~/.claude`) and says to `sampan restart` it; `sampan init` writes a comment next to `default = true` saying what it means.
- `sampan doctor` showed only the last 0.15 backup; it shows the newest backup of any migration (`backup-0.17-…` too).
- A restore, restart, switch, move or adopt of a Claude in a profile without Remote Control (`remoteControlAtStartup`) said nothing about the Remote Control name; it now says in one line that the profile has it off and how to connect that session anyway.

## [0.18.0] - 2026-11-21

Upgrading: restart the Claude sessions after updating, so each one runs the new `sampan mcp serve` (the `restore` parameter of `send` / `send_batch` exists only there). `--restore` is off unless you pass it.

### Added
- `sampan send --restore`, `sampan send-batch --restore` and the MCP parameter `restore` of `send` / `send_batch`: when the target is stopped (not retired) its conversation is reattached first, the Remote Control name is reset like after `sampan restore`, and the message goes out once the target is idle. Off by default, because a reattach costs memory. The reattach runs in the background (the MCP tool still returns the dispatch id at once); at most 2 targets are reattached at a time, the others wait (「排隊等接回（同時最多 2 個）」, no 30-minute limit); several dispatches for one stopped target reattach it once. A failed reattach (trust prompt, 120 seconds without going idle, the agent ended again, a conversation or folder that cannot be found, sampan killed while sending the launch line) marks the dispatches failed with the reason; `resend` starts over. A retired target is refused with a hint to `sampan activate` it, and `--restore` cannot be combined with `--raw`. A terminal command with `--restore` stays until the message is out or the reattach failed (about 5 minutes at most), because a terminal has no watcher to carry on. Notes: a reattach costs memory (a Claude is a few hundred MB or more), which is why it is off by default and why only 2 targets are reattached at once; the first message after a reattach usually has no doorbell (the target's `sampan mcp serve` has no heartbeat yet), so it is pasted in full.

## [0.17.1] - 2026-11-16

Upgrading: restart the Claude sessions after updating, so each one runs the new `sampan mcp serve`.

### Fixed
- Claude's prompt suggestion (the next reply it guesses, in dim) that starts with a number, such as 「1. 要 2. 下一個PR做 3. 隨時」, was read as a numbered option of a menu, so a send to that idle session waited and failed with 「對方畫面停在選單或提示」. A dim numbered line alone in the input box now counts as an empty prompt; a numbered line in normal text, or with other lines in the box, is still a menu.

## [0.17.0] - 2026-11-13

Upgrading: the first 0.17 command moves your dispatches into `dispatches.db` by itself and keeps a backup (`backup-0.17-<time>/`); `sampan migrate --revert` goes back to the 0.16 format. Then run `sampan mcp install --allow-inbox` and restart the sessions sampan lists, so each one runs the new `sampan mcp serve` and can take mail without a permission prompt. This release also fixes a 0.16.1 bug: a freshly started Claude's grey placeholder was read as unsent text, so sends to it waited in the queue.

### Added
- Dispatches are kept in a sqlite database, `dispatches.db` in the state folder, instead of `dispatches.json`: one row per message, plus deliveries, reply parts, doorbells and heartbeats. `dispatches.json` is left as a stub (`{"version": 3, "dispatches": [], "moved_to": "dispatches.db"}`) that sampan 0.16 and older refuse to touch. The first 0.17 command migrates by itself under `dispatches.lock`, with a journal it can resume from (`migrate-0.17.json`) and a backup in `backup-0.17-<time>/`; it compares message by message and throws the database away on any difference.
- The doorbell: when the target is a Claude session whose `sampan mcp serve` has a valid heartbeat (written at most every 30 seconds, valid for 2 minutes, same process, same conversation, version 0.17 or later), sampan types one line into its prompt instead of pasting the text. The agent takes everything with the new MCP tool `inbox_take` and answers each message with `reply`; a turn that ends with messages unanswered fills them in with the last text of that turn. Without a valid heartbeat, or when a doorbell goes unanswered, the full text is pasted as before. A doorbell is unanswered as soon as the target is idle and the turn after it ended without a take, or when it is not in the target's transcript 15 seconds after it was rung (and not left in the prompt either); 10 minutes is only a cap (an idle or stopped target never holds a doorbell longer). The target's own `sampan mcp serve` watcher also settles its mail (an unanswered doorbell, a taken delivery whose turn ended), so mail from a sender that never looks again (a terminal `sampan send` without `--wait`) is not stuck: an unanswered doorbell becomes no-answer, a taken and answered delivery closes after two idle looks, and the sender is notified once. It never types into its own session, so the full-text fallback is pasted by the next advancer: the `sampan` screen, `sampan dispatches`, or any later send to that session. Until then the message shows as queued with 「門鈴沒人應，改用貼全文」; later mail is not blocked. In plan mode Claude asks before `inbox_take` (unless allow-listed) and usually does not call `reply` (it treats plan mode as read-only), so the answer comes back filled from the last text of the turn.
- `sampan mcp install --allow-inbox` adds `inbox_take` and `reply` to `permissions.allow` in each Claude profile's `settings.json`, so a doorbell does not stop at a permission prompt (it asks on a terminal when the flag is not given; backup `settings.json.bak-sampan-<time>`; `uninstall` removes the entries). Codex tables for the two tools are written as `approve` while `[mcp] confirm` is on. `sampan doctor` says per profile whether taking mail needs an approval.
- `sampan dispatches resend <id>` and the MCP tool `resend` put a failed, cancelled or done dispatch back in line with the same id, keeping its old reply parts and its place in line. Like `cancel`, the CLI is refused for an agent while `[mcp] confirm` is on and the MCP tool asks every time.
- `sampan dispatches search [keyword] [--from] [--to] [--since] [--until] [--state] [--limit]` (literal keyword; dates in Taipei time; senders by name, alias or id), `sampan dispatches inbox <session>`, and `sampan dispatches --by-target` (queued and waiting counts with the heartbeat). `sampan dispatches show` prints the finer status, every reply part and every delivery.
- A finer `status` on every dispatch (queued, rung, taken, partial, pasted, replied, unanswered, failed, cancelled); `state` keeps its five values. `dispatch_result` also returns `status`, `status_label`, `replies`, `deliveries`, `last_ring` and `merged_with`; its old fields are unchanged. New fixed reasons: 「已按門鈴，等對方取信（<碼>，<HH:MM>）」, 「對方沒有可用的 sampan MCP，改用貼全文」, 「門鈴沒人應，改用貼全文」, 「對方停在權限提示（可能是 inbox_take 沒允許）」, 「已取走，對方還在做」, 「已有回覆段落，對方還在做」, 「已取走，這一輪結束卻沒有回覆」, 「排在前面的派工還沒送完」.
- `[dispatches] keep_days` (default 90): a finished dispatch older than this loses its text, reply and `extra`; its row and id stay.
- `sampan doctor` reports a state folder on a Windows drive (`/mnt` under WSL; sampan refuses to send there), sessions with no valid heartbeat, a dispatch database or registry it cannot read, and a Codex tables list that lacks `resend`, `inbox_take` or `reply`.
- After `sampan update`, after `U` on the screen, and once after the 0.16 to 0.17 migration (at the next command run at a terminal, or in the message area of the sampan screen; never in a command an agent runs, nor in `sampan claude` / `sampan codex`), sampan says which sessions still run an old `sampan mcp serve` and need a restart, and that Codex needs `sampan mcp install` again.

### Changed
- Messages queued for one target, from any sender, are delivered together in time order, one delivery at a time. A pasted group starts with a header asking for each answer to begin with `〔回覆 <派工id>〕`; the reply is split at those line-start markers, and a message without a marker gets the whole reply. Direct sends (`raw`) keep their place and are never merged. Whoever advances one message moves the target's whole line.
- Codex targets always get the full text (no doorbell in 0.17.0), and a second message to a Codex target now waits until the first is answered; before, it went into `codex queue` at once.
- Cancelling a message that had already reached the target gives the reason 「寄件者已取消」 (was 「不再等回覆」); a reply that arrives after a cancel or resend is kept as history only.
- Finished dispatches are no longer pruned after 7 days and capped at 200 rows; `keep_days` clears only the bodies.
- `sampan migrate --revert` now writes the dispatches back into a `dispatches.json` that 0.16 reads (a message still in a group paste or taken through the inbox is written as failed, 「降版時還在處理，請重送」, since 0.16 could never find its reply), renames the database aside and leaves a mark; until `sampan migrate` is run again the commands that touch dispatches refuse with 「已降回 0.16 格式」 and the others work. A failed 0.17 migration stops only those commands (exit 2).

### Removed
- `sampan migrate --revert` no longer goes back to 0.14. To downgrade to 0.14, downgrade to 0.16 first and run `sampan migrate --revert` there.

## [0.16.1] - 2026-11-06

### Fixed
- Claude Code draws the empty-prompt placeholder (e.g. `Try "…"`) word by word in dim with plain spaces between the words; sampan read it as unsent text and queued sends to a freshly started Claude with 「對方輸入框有未送出的字」. Now any prompt whose non-blank characters are all dim counts as empty.
- The `R` checklist now says what its default checkmarks mean in its title (`[x] = 預設勾選：7 天內有活動`, or `關機前在跑的，最後存檔 …` after a reboot); before, only the terminal `sampan restore` printed it, and an unchecked row looked unexplained. An unchecked resumable row's card says why (for example `超過 7 天沒動，所以沒預設勾`) and how to check it.
- Enter with nothing checked in the restore checklist (or the terminal prompt) says `沒有勾選任何 session，沒有接回` instead of looking like a cancel.

## [0.16.0] - 2026-11-06

### Added
- `?` on the main list (outside search) shows every key with one line on what it does, in groups, two columns when the terminal is short; any key goes back. The bottom key line starts with `? 說明` and is now built from the same table (`v 預覽` moved to the page to stay within 120 columns).
- `sampan stop -v` / `--verbose` lists every stopped session in the save that runs before stopping.

### Changed
- After a reboot (or a killed tmux server), `R` / `sampan restore` pre-selects the sessions that were running at the last save, instead of everything active in the last 7 days. With the same tmux server still up, or no save on record, the `recent_days` rule stays, and the header says which rule was used. `sampan stop` saves again after stopping, so sessions stopped on purpose while others keep running are not pre-selected.
- The save before `sampan stop` (and `restart`) prints the stopped sessions as one count line (`存檔：已停止 7（-v 看清單）`); real warnings are still printed in full.
- Unknown session names are errors in `stop`, `restore` and `restart` alike: `❌ 找不到 session：<name>`, and exit 2 when none was known (restart used to fold them into its 略過 list, stop said nothing). An argument that is several registered names joined by spaces (zsh does not split `$L`) says so and nothing runs.

### Fixed
- `sampan restore <names>` without a terminal no longer cancels silently: the named sessions are reattached without asking. With no names (or only `--all`) and no terminal it says why and exits 2.
- MCP `folder_move` resolves and checks session names under the registry lock it writes under, so a rename in between cannot write a stale name.
- The test suite no longer leaves temp folders behind (tens of thousands had piled up in the system temp dir): every temp directory goes under one root per run, removed at exit, and a run that leaves one outside it fails.
- On the main list, the last byte of an arrow key still counts as the arrow up to 3 s after its `[` (the screen keeps refreshing meanwhile), so a slow link no longer turns ↑ into `A` (adopt). Other screens keep the 1 s wait; the docs list this as a known limit.

## [0.15.2] - 2026-11-01

### Fixed
- A Codex session reattached with restore / `R` / restart / `S` (or moved) is no longer reported as 「停在提示或尚未接回」 while it is in fact back at its prompt. Codex 0.166 resumes a thread through its daemon: until the next turn no rollout is open and the threads table shows nothing new, and the daemon lists the thread only after a while, so sampan missed it within its 10 s wait. A Codex at an idle prompt whose command line is the `codex resume <id>` sampan typed now counts as reattached; one at a menu (an update prompt) still does not.

## [0.15.1] - 2026-11-01

### Fixed
- Pressing Enter on a stopped session no longer looks frozen. The reattach waits for the RC reset, which waits up to 20 s for Remote Control to come up (longer after the tmux server was killed); nothing was shown meanwhile, and the Enter pressed again started a second reattach. sampan now prints `… <name>：RC 校正中（最多約 20 秒）` before the reset, drops the keys typed while any action runs, and when the reset is not done says that `S` (or `sampan restart <name>`) will do it again.

## [0.15.0] - 2026-10-31

### Added
- Stable session ids: every session gets an id (a uuid4, shown as its first 8 characters) that survives renames, folder moves and profile switches. The CLI and the MCP tools accept a name, a full id, or a unique prefix of at least 8 characters (ambiguous: an error that lists the candidates). `sampan status` has an id column (the conversation id column is now 對話). A rename done directly in tmux is recognised as the same session, because each tmux session carries `@sampan_id`: its id and folder follow.
- Aliases: `sampan alias NAME ALIAS` / `--clear` and `L` on the screen. An alias is free text (not empty, no control characters, at most 50 characters), shown as 「名稱 · 別名」, and is used for Claude's `--name` and the Remote Control name at the next launch. Unset means the session name. Refused for an agent while `[mcp] confirm` is on.
- Remote Control reset: after reattach (`R` / restore), restart (`S` / `sampan restart`), switch, move and adopt, when the profile has Remote Control on, sampan types `/remote-control`, presses Enter once the cursor is verified on "Disconnect this session", then types `/remote-control <alias>`. It runs on every launch and never judges whether the name is right, so the phone app's RC list gets a new entry each time. If the screen is not recognised it presses Esc and prints `RC 校正沒做：<原因>`; the operation is otherwise unaffected. `new` does not do it. Pressing Enter on a stopped row now waits until the reattach and the reset are done before taking you in. An agent can run `sampan restart <name>` for other sessions to fix a wrong name.
- `sampan migrate [--dry-run | --revert]`. `--dry-run` tries the upgrade on a copy and prints the difference; `--revert` writes the 0.14 formats back (see Upgrading). `sampan doctor` shows the data versions and the last backup.
- `machine.toml` next to `config.toml` (an id and an editable name, default the hostname without `.local`), `sampan machine` and `sampan machine --name X` (refused for an agent while confirm is on). MCP `list_sessions` returns the top-level `machine` and, per session, `id`, `alias` and `machine`. The cross-machine reference `<machine id>:<session id>` is defined, nothing uses it yet.
- Switching several sessions at once: `sampan switch NAME… PROFILE`, `--folder PATH` (subfolders included), `--from PROFILE`, `--dry-run`, `--yes`; `P` on the screen with 2 or more rows marked or on a folder row. Busy or waiting, Codex, retired, worktree, own-pane, already-on-target and not-`--from` sessions are skipped, and one table lists the result of each. Refused for an agent while confirm is on (except `--dry-run`).

### Changed
- `registry.json` is version 3 (adds `id` and `alias`) and `folders.json` is version 2 (folders and sessions are held by id, with parent folder ids), so renaming a session or a folder no longer loses its folder: only the entry touched changes. `dispatches.json` stays version 2; its records now carry `to_id`, `from_id` and `machine`, so a rename while a dispatch is in flight keeps the reply and the notice. `actions.log` names sessions as `name#<id8>`.
- Older sampan versions refuse the version 3 / 2 files rather than reading and damaging them.

### Fixed
- A session renamed in tmux (outside sampan) used to look like a new session and lose its folder and dispatches.
- An unreadable `folders.json` no longer blocks commands: it is kept as it is with a warning while the registry still migrates.

### Upgrading
- The first 0.15 command migrates `registry.json` to version 3 and `folders.json` to version 2 automatically. It first copies the state files into `backup-0.15-<time>/` in the state directory (never deleted), then compares sessions, names, conversation ids and folder membership before and after, and puts the backup back if anything differs. It can be run again safely; `sampan migrate --dry-run` shows what it would do.
- **Restart every session once after upgrading** (`S` on the screen, or `sampan restart`). A session still running an older `sampan mcp serve` cannot read the new registry, so its sampan MCP tools fail until it is restarted; the restart also does the Remote Control reset. During the transition, 0.14 servers still match dispatches by name.
- To go back to 0.14: run `sampan migrate --revert` with 0.15 first (registry back to version 2, folders to version 1, after a backup), then downgrade. Ids and aliases are not kept; ids are made again at the next upgrade.

## [0.14.2] - 2026-10-31

### Changed
- When a caller session is owed several completion or failure notices at once, sampan sends one line covering all of them instead of one message (and one turn) per dispatch: replies grouped by target, each failure with its reason, each batch with its counts, e.g. 〔sampan：b 已回覆派工 a1b2、c3d4；給 d 的派工 e5f6 失敗：對方 session 已停止；用 sampan 工具 dispatch_result 看內容〕. A single notice keeps the old text.

### Fixed
- The Remote Control name now stays the tmux name also for a resumed conversation (restore, restart, switch, move, adopt). `--name` alone named only new conversations; a resumed one showed an auto name or an old title. When the profile has `remoteControlAtStartup` on (settings.json, else the legacy .claude.json), sampan now also passes `--remote-control <tmux name>`, in the command it runs and in the resume command it prints. A profile with it off is unchanged; sampan never turns Remote Control on.
- Dispatches and notices are delivered to a Claude session whose status is `shell` (Claude 2.1.287 reports it while a background shell task runs after the turn has ended, with the prompt empty). sampan waited for `idle`, so such a session got nothing until its last background task ended, then every queued dispatch and notice at once. Its light is 執行中. Stop and restart (`s`, `S`, the 閒置 filter) still skip it, since stopping the session would kill the task.
- A lone Esc no longer quits the screen's list (only `q` does). Over a slow SSH link an arrow key's escape sequence can arrive in pieces; it used to quit the list, or act on its last byte as a key (`A` is adopt). sampan now reads such a sequence whole (arrows, Home/End) or drops it. Keys typed while attached to a session are dropped on the way back to the list.

## [0.14.1] - 2026-10-31

### Changed
- sampan now starts Claude with `--name <tmux name>` on new, restore / `R`, restart / `S`, switch, move and adopt (and in the resume command it prints), so the session name in Claude (prompt line, `/resume`, terminal title, Remote Control) stays the tmux name instead of an auto-generated title that changed after a switch or resume. Codex is unchanged.

### Fixed
- A dispatch to a Codex session is no longer marked failed with 「對方這輪結束了，但沒有回覆文字」 while Codex is still working. For Codex, sampan now decides a turn is over only from its rollout (`task_complete`), not from the screen looking idle, which could be misread mid-turn. A turn Codex aborted (`turn_aborted`) now fails with 「對方這輪被中斷了」. Claude is unchanged. A finished turn is recognised as soon as its `task_complete` is in the rollout, even while the screen still reads as working.

## [0.14.0] - 2026-10-31

### Added
- Direct send: MCP `send` takes `raw` (CLI `sampan send --raw`, and `t` on the screen for a message that starts with `/`). The text goes as written, without the 〔sampan 轉送…〕 header, so Claude runs a built-in command such as `/compact` or `/context` instead of reading it as a message. One line starting with `/`, at most 500 characters, no control characters, Claude only (Codex is refused). It is asked every time like the other acting tools. The dispatch is done once the command shows in the transcript and the target is idle again: with the reply text if there is one, otherwise 「指令已執行（沒有文字回覆）」; a `/clear` that starts a new conversation is done, not "not found"; a command that opens a menu (a bare `/model`) fails with a reason, and sampan presses no key for it.
- Batch send: MCP `send_batch` (a list of session names, `message`, `raw`, `wait`) and CLI `sampan send-batch NAME… -m MSG [--raw] [--wait] [--timeout N]` or `--folder PATH` (subfolders included). One approval for the whole batch. Only running, idle sessions are sent to; busy, waiting, stopped and unknown ones, and `raw` to Codex, are skipped and listed with the reason, never queued. One notice when the whole batch has finished (also when an item failed or was cancelled). `dispatch_result` accepts the batch id (`skipped` there is a count; `send_batch` returns the list); `cancel_dispatch` refuses a batch id, cancel the items one by one. `sampan send-batch` is refused for an agent while `[mcp] confirm` is on, like `sampan send`; `sampan dispatches show` does not take a batch id. **Codex: run `sampan mcp install` again** so it asks for `send_batch` too; until then Codex is refused that tool.
- Lights on the screen: a `◆` before each running session, 執行中 / 等人 / 閒置, and 待看 (counted as 等人): idle with output nobody has looked at since the last attach, a preview held for 3 seconds, or the last collected dispatch reply. The seen times are kept in `seen.json`; on first launch every running session counts as seen. Folder rows show a count per light (`2 等人　1 執行中`), folded or not.
- Screen keys: `!` jumps to the 等人 filter and back, `v` shows or hides the preview (remembered in `ui.json`), `t` sends a message (one row queues like `sampan send`, several marked rows go as a batch, a message starting with `/` asks whether to send it directly).
- `dispatches.json` keeps the fields it does not know, so a later version can add fields without making older sessions restart.

### Upgrading
- **Restart sessions after upgrading** (`S` on the screen) before their sampan MCP tools send or read dispatches again: `dispatches.json` is now version 2, and an older `sampan mcp serve` refuses it instead of reading it and writing it back without `raw` and `batch` (seen in testing: a batch's notice turned into one notice per item).

### Changed
- The Tab filters are now 全部 / 等人 / 執行中 / 閒置 / 已停止 / 異常: the old 忙碌 is 執行中 and no longer holds sessions waiting for you (those are 等人). 閒置 means the same as before (what `S` restarts). The folder count 「N 忙」 is replaced by the per-light counts. The key help line is shorter to fit the new keys.
- A forwarded `/compact` used to be typed under the header and never ran; send it with `raw` to run it.

### Known limits
- Direct send is Claude only. A Codex session stopped at an approval prompt cannot be told from an idle one, so it shows as 閒置 with no light.

## [0.13.10] - 2026-10-30

### Fixed
- `sampan mcp install` / `uninstall` no longer run `claude mcp get` to see whether a Claude profile has sampan: they read `mcpServers.sampan` from the profile's `.claude.json`, and run `claude` only to add or remove it. Each `claude` run can renew the login, and from a shell that cannot open the keychain (an SSH login) that rewrote every profile's `.credentials.json`. When the file cannot be read or has another shape, `claude mcp get` is still asked.
- `sampan doctor` no longer warns because `.credentials.json` is newer than the keychain copy: Claude renews whichever copy it used, so any `claude` run where the keychain cannot be opened makes the file newer. It warns only when the keychain copy has not been renewed for over 7 days (an estimate; such a copy went unused and may have lapsed), with the fix: a desktop terminal outside tmux, `sampan claude <profile>`, `/login`. Otherwise it is a note that says a newer file is normal.

## [0.13.9] - 2026-10-30

### Fixed
- `sampan doctor` judged a profile's keychain login by the first item of that name, whatever its account. Claude reads and writes only the item under your user name (`$USER`), and a keychain can hold another item of the same name under another account (left by a Claude run as another user); doctor then compared a weeks-old copy with `.credentials.json` and warned, and `/login` never cleared it. Doctor now looks up the item under Claude's account, names an item under another account as a note Claude never uses, with the `security delete-generic-password` command to remove it (yours to run), and its texts no longer say where Claude can open the keychain.

## [0.13.8] - 2026-10-30

### Fixed
- A Codex in tmux on the shared Codex daemon was never registered once sampan had been polling that daemon: its new threads are stamped originator `sampan` instead of `codex-tui`, and sampan only took `codex-tui` (or source `cli`) as a TUI thread. `save` added nothing, `status` showed no conversation id, and a dispatch to that session stayed at 還在啟動. Threads stamped `sampan` now count as the TUI's, in the threads table and in the daemon's loaded threads; Codex Desktop threads still never match.

## [0.13.7] - 2026-10-30

### Fixed
- A Claude startup menu (the trust prompt above all) is answered only once the cursor is on the chosen option: after moving, sampan reads the screen again and presses Enter only when ❯ is there, sending the move again up to 3 times and otherwise pressing no Enter and saying so. An arrow key sent the moment the trust prompt drew was lost, Enter landed on "No, exit" and Claude quit, while MCP `new_session` reported the folder as trusted. `new` and `move` now say 已信任 only after the prompt has left the screen.

### Added
- `sampan doctor` (macOS) reports a Claude profile whose login is both in the keychain and in `.credentials.json`: a warning when the file is newer (a desktop start would use the stale keychain copy), otherwise only a note; `/login` from a desktop-started session makes the keychain copy the newer one and the warning becomes a note. Claude uses the keychain when it can open it (a tmux started from a desktop terminal) and the file when it cannot (one started over SSH), so one copy goes stale; after a reboot the profile can read as logged out, and Remote Control cannot connect. Only the keychain item's attributes are read, never the secret, with a 5 second limit.
- `sampan doctor` warns about `~/.tmux.conf` (or `~/.config/tmux/tmux.conf`) options the installed tmux is too old for, such as 3.5's `extended-keys-format` on Ubuntu's 3.4, which put an error screen on every attach. Nothing is started; `set -q` lines and `%if` blocks are not judged.
- restore / `R` / Enter on a stopped row, `adopt`, `new`, `stop` and `move` write what they did to `actions.log`, like a restart, including the answers to startup prompts; an action inside another is logged once under the outer name, and dry runs are not logged.

### Docs
- Rebooting: why a profile can come back logged out (keychain vs `.credentials.json`) and what to do. WSL: an older tmux and a `.tmux.conf` brought from a Mac.

## [0.13.6] - 2026-10-29

### Added
- MCP: a `folder_move` tool (put sessions in a folder, created when missing; `/` is the top level; one unknown name, a bad folder name or a broken `folders.json` and nothing changes), `new_session` takes an optional `folder`, and `list_sessions` says each session's `folder`. An agent limited to the MCP can now group sessions. `folder_move` asks like the other acting tools. **Codex: run `sampan mcp install` again** so it asks for `folder_move` too; until then Codex is refused that tool, and `sampan doctor` says so.

### Fixed
- MCP `new_session` in a directory Claude has not trusted sat at the trust prompt and still reported success, so the opening message never started. With `[mcp] confirm = true` and Claude Code as the caller (the user saw the `cwd` in the tool's permission prompt) sampan now trusts that directory, only when the prompt shows exactly that `cwd`, as `move` and `switch` do; any other startup prompt, and every prompt with `confirm = false`, gets no key and the tool returns an error saying where it stopped and how to go in; so does a Claude that never came up in time.
- `sampan doctor` reports a listed marketplace that never got added and listed plugins that never installed (it said the setup matched the list), with `sampan plugins sync --profile <p>` as the fix.
- `sampan status` lines its columns up by display width, so Chinese names no longer shift the table; long names are kept whole.
- `sampan adopt` finds a Codex 0.164 that was `codex resume`d outside tmux through the Codex daemon's loaded threads (lsof sees no rollout and its threads row is old). Never a thread a Codex in tmux is on, and no guess while another Codex in that directory is unknown; a guessed conversation is marked and not preselected. The skip text for an unknown Codex now says what to do: send the first prompt in a new one, or one message after a resume.

### Docs
- WSL: plugins and private-repo credentials (including Windows' Git Credential Manager for GitHub), user-level MCP servers and the Linux Node, moving a Windows Claude conversation in by hand (Codex conversations cannot be moved yet).

## [0.13.5] - 2026-10-27

### Fixed
- `sampan doctor` no longer reports Claude's own official marketplace (`claude-plugins-official` from `anthropics/claude-plugins-official`) as unlisted, nor suggests removing it, when the config does not list it and no plugin uses it; `plugins sync` no longer warns about it and `--prune` keeps it. The same name with another source is still reported.
- `sampan new` from the command line says the session runs in the background and how to go in, once it is up (it used to return to the shell without a word after a startup prompt was answered).
- `sampan status` calls a stopped session 已停止, as the screen does (it said 該跑沒跑, which read like a fault after a deliberate stop).
- `sampan init` on Linux prints a cron line to paste (with the path of the sampan that ran it) and the link to the systemd timer example, not only "use cron or a systemd timer".

### Docs
- Install: a WSL section (where to run the installer, separate Claude login, `wsl.exe --shutdown`, new tab after a restart, systemd for the timer); the systemd timer example is tried on WSL2. Platforms: Linux tried on WSL2 with the real Claude Code.

## [0.13.4] - 2026-10-27

### Added
- `sampan forget` takes several names, handled one by one; one failing does not stop the rest, and the worst exit code is returned.
- `sampan mcp install` / `uninstall --profile <name>` (repeatable) handle only those profiles, Codex by its profile name; an unknown name refuses before anything runs.

### Fixed
- `sampan dispatches --wait` without `show` (alone or with `cancel`) was silently ignored; it is now an error (exit 2).

## [0.13.3] - 2026-10-27

### Changed
- Every dispatch line in `actions.log` (`[send]`, `[cancel]`) ends with the sampan process that wrote it, 〔sampan <version>，pid <pid>〕: several sampan processes advance dispatches (the screen, each agent's MCP server, commands), and the version is the one that process loaded, so an old one still running after an upgrade shows up.

## [0.13.2] - 2026-10-27

### Fixed
- `sampan send` (and the MCP `send`) no longer waits forever with 「對方畫面停在選單或提示」 when an idle Claude shows its suggestion of what to type next (e.g. the slash command just run, in grey) in an empty prompt box: a prompt line drawn only dim, grey (SGR 90 or 38;5;8), or with Claude's cursor cell first and the rest dim or grey, counts as empty; a typed slash command still counts as its menu and typed text as a draft. Extended colour parameters (38, 48, 58) are no longer read as attributes.

### Changed
- After pasting a dispatch (or a completion notice) into Claude and pressing Enter, sampan looks at the prompt box again for about 3 seconds. Only while the prompt line still starts with the text sampan pasted (or Claude's 「[Pasted text …]」) and the pane is not in copy mode does it press Enter once more; it never pastes again. If it still did not go the dispatch fails as 「已貼進輸入框但沒按到 Enter（…）：按了兩次 Enter，訊息還留在輸入框」. The dispatch list stays locked for those seconds.
- A dispatch still queued 30 minutes after it was made fails (「排隊 30 分鐘還送不出去（最後一次：…）」) when its last reason is a screen sampan cannot use or a `codex queue` error, instead of waiting forever; the sender is notified like any failure. Waiting for a busy, waiting or stopped target, or for a Codex thread, has no limit, as before.

## [0.13.1] - 2026-10-27

### Fixed
- A stopped (or retired) Codex session on the `sampan` screen showed the Codex daemon's `idle` for a thread it had loaded before exiting; it now shows `-`, like `sampan status`.

## [0.13.0] - 2026-10-27

### Added
- `Ctrl-q` jumps out of a session sampan manages and back to the `sampan` screen (detaches a client attached from outside tmux; switches back when sampan switched over from inside tmux); in other tmux sessions the key reaches the program. sampan binds it in the running tmux server (never `~/.tmux.conf`) when its screen opens and before attaching, and marks its sessions with the `@sampan` session option. `[ui] detach_key` changes the key, `""` turns it off; a binding of the key that sampan did not write is never overwritten, and `sampan doctor` warns about it.
- `Tab` / `Shift+Tab` on the `sampan` screen filter the list by state: 全部, 閒置 (running and idle, what `S` restarts), 忙碌 (running, not idle), 已停止 and 異常 (mismatch, unregistered, no agent, several agents, unknown, waiting for trust); retired ones only under 全部. The title shows the filter and its count (`› 閒置（12）`), folders list and count only their matching sessions and are hidden when none match, 「Codex 其他對話」 shows only under 全部, `/` searches within the filter, and an empty result says so (「沒有閒置的 session」). Checkmarks never stay on a session the filter hides, and `s` / `S` on a folder row act only on its matching sessions; when checkmarks go that way, the next `s` / `S` / `g` / `f` says to check again instead of acting on the cursor row. The filter stays across actions, not between runs; not in `--plain`.
- `*` checks every session row shown (folded folders' sessions and folder rows excluded); when all of them are checked already it clears every checkmark. `Tab` to 閒置, `*`, `S` restarts just the running ones.

### Changed
- The key help line lists `Tab 篩選　* 全選` and no longer lists `↑↓ 移動` and `R 接回` (both still work).

## [0.12.0] - 2026-10-27

### Added
- Session folders, several levels deep, kept in `folders.json` in the state directory (0600, atomic, written under the registry lock). They only organise the display: no folder action stops, forgets or changes a session or writes the registry, and `sampan save`, `sampan restore` and the reattach after a reboot never read or write the file. Reading corrects itself for display only (unknown sessions dropped, sessions not in the file at the top level, missing folders added); a file that cannot be read, is not JSON or has an unknown version gives the flat list with one notice (「資料夾設定讀不到：…，先照原樣列出」) and is never overwritten.
- Folders on the `sampan` screen: subfolders then sessions at each level, both by name, sessions in no folder last; folder rows `▾ 名稱 (n)` / `▸` with 「n 忙」 when folded; sessions indented. Enter (or → / ←) folds and unfolds and the state is remembered; space checks folders too; `g` wraps the checked items (or the row under the cursor) into a new folder at their deepest common parent; `f` moves them into a folder picked from a list (「（最外層）」, 「新資料夾…」, then every folder except the moved ones and what is inside them); `e` / `X` on a folder row rename it or delete it (its contents move up one level); `n` puts the new session in the folder under the cursor. A taken name asks 「同一層已經有「X」，合併進去？(y/N)」. Search lists matching sessions only, with their folder path dim before the name. The card of a folder row shows its path, session count, the count per state and its keys. Folder actions are logged in `actions.log` (`[資料夾]`). `--plain` lists the sessions in the tree's order with the folder path before each name.
- `sampan folder list|add|rename|rm|move` edits the folders from a terminal or a script (`--merge` to merge into a taken name), and `sampan new … --folder <path>` puts a new session in a folder (created when missing) once it started. `sampan rename`, `sampan forget` and `sampan profile forget` keep `folders.json` in step, only warning when that fails.
- `S` on the `sampan` screen restarts without going in: idle running sessions are stopped normally and reattached to the same conversation in the background; a stopped one is reattached when `S` is pressed on its own row (or it is checked). On a folder row `S` (and `s`) acts on every session under it, folded ones too, and leaves stopped ones stopped unless their own row is checked as well. The confirm line names what will restart and what is skipped and why (`將重開：A、B　略過：C（忙）　確定？(y/N)`), and the `s` / `S` confirm lines shorten long lists (「等 n 個」) to fit the screen width, so the question always shows; busy ones, the pane sampan runs in, retired ones and unknown states are skipped and listed with their reason at the end. The info card shows `S 重開` (`S 背景接回` on a stopped row). `--plain` has `S` too, with the same question. The key help line now lists `S 重開` and `g 包資料夾　f 搬進資料夾`; the digits, `w`, `Enter` and `A` are left out of it for room but still work.
- `sampan restart <name>...` does the same from a terminal without asking, prints the skipped ones with their reason and returns the worst exit code.

### Changed
- Approval of `send`, `new_session` and `cancel_dispatch` (`[mcp] confirm = true`, the default) now goes through the agent's own permission prompt instead of sampan's MCP elicitation form. The three tools carry `_meta["anthropic/requiresUserInteraction"] = true`, so Claude Code asks on every call in the terminal (also in auto and bypass modes, no "don't ask again"); in Remote Control it is expected to show the full prompt with no one-tap approve, not yet verified on a phone; Codex asks through `approval_mode = "prompt"`. Fail closed: with `confirm = true` the tools run only for clients `claude-code` and `codex-mcp-client` (others get 「這個 client 不會先問使用者；要用請在 config 設 [mcp] confirm = false」) and only when `sampan mcp serve`'s direct parent process is `claude` or `codex` (JSON-RPC piped in from a shell is refused; the check looks only at the process name, so like `tmux send-keys` or editing `[mcp] confirm` it does not stop an agent that deliberately fakes the name, e.g. `exec -a claude`, or works around sampan), and for Codex only when the tool is `approval_mode = "prompt"` in both the `CODEX_HOME` Codex runs with and sampan's Codex home (else 「Codex 的 sampan 工具沒設成每次詢問（<path>）：跑 sampan mcp install」). `codex exec` with approval policy `never` refuses these tools (verified) rather than running them. Whether Codex under `--dangerously-bypass-approvals-and-sandbox` still asks is undocumented.
- The sampan approval form is gone, including its "edit the message" field: say No in the prompt and ask the agent to change the message.
- With `confirm = true`, an agent (not a person at the terminal) running `sampan send`, `sampan new … --message` or `sampan dispatches cancel` is refused with exit 2 (「agent 請改用 sampan MCP 的工具（會先問使用者）；要讓 agent 直接用指令，在 config 設 [mcp] confirm = false」). A person at a terminal is unaffected. Still not stopped: an agent typing into tmux panes itself (`tmux send-keys`); Claude Code's sandbox can, sampan does not set it up.
- `sampan mcp install` writes `[mcp_servers.sampan.tools.<tool>] approval_mode = "prompt"` for the three tools into Codex's `config.toml` (with `confirm = false`, or on `uninstall`, it removes only the tables set to `prompt`; user-set `approve` tables are left). It backs the file up first as `config.toml.bak-sampan-<YYYYmmdd-HHMMSS>`, changes only sampan's tables (every other byte, CRLF and comments included, is kept), and reads and writes UTF-8. If the user picks "always allow" in Codex, which rewrites it to `approve`, `sampan doctor` reports it and `sampan mcp install` puts `prompt` back. Changing `[mcp] confirm` takes effect for Claude when its MCP server restarts and for Codex after `sampan mcp install`.
- The source line of a dispatch now reads `〔sampan 轉送｜來自 <who>｜派工 <id>｜直接回覆文字即可，sampan 會帶回〕`, telling the receiving agent to answer in text; completion and failure notices are unchanged.

### Fixed
- The info card's key line on the `sampan` screen wraps between keys instead of splitting one (「s 停全部」 no longer breaks across lines).

## [0.11.1] - 2026-10-27

### Fixed
- `sampan send` (and completion notices) no longer keep a dispatch queued as 「對方畫面停在選單或提示」 when an idle Claude shows its session title in the top rule of the input box (「──── <title> ─」, Claude Code 2.1.3xx); the box is recognised and its dim suggestion still counts as empty.

## [0.11.0] - 2026-10-26

### Added
- `sampan send <name> <message|-> [--wait] [--timeout s]` hands a message to a running registered session as a dispatch, starting with a source line (「〔sampan 轉送｜來自 終端機｜派工 <id>〕」). Claude gets it pasted from a tmux buffer and Enter, only while it is idle and its prompt box is empty (a draft keeps it queued, never cleared); Codex gets it through `codex queue`. A pane in tmux copy mode keeps it queued too. `--wait` prints the reply to this message (exit 0), the reason of a failure (exit 1), or 「還在做」 after the timeout, 600 s by default (exit 124, the dispatch stays); Ctrl-C leaves it as well (exit 130); without `--wait` a queued one is exit 0 too. A `/clear`, another conversation or a stopped target fails the dispatch with 「找不到回覆」 or the reason; another message typed before any answer fails it with 「對方沒回這則就換了下一則」, a turn that ended without reply text with 「對方這輪結束了，但沒有回覆文字」; text from elsewhere is never returned. Delivery is at most once: the record is written as `sent` (「送出中」) before any key or `codex queue`, so a sampan killed mid-delivery never sends it again, and a `codex queue` timeout fails as 「可能已送出，請確認」 instead of being retried. Run by an agent through its shell tool, `sampan send` is labelled as that session (or 「未登記的 session」), not 「終端機」, and sending to itself is refused.
- `sampan new <name> <target> <dir> --message <message|->` sends the first message as the agent's startup prompt (`claude "$(cat <outbox file>)"`, `codex "$(cat …)"`), after any trust prompt, and records a dispatch that starts as `sent`; it is not failed while the new session is still starting (a Codex without a conversation yet, a Claude not seen yet, a trust prompt): its reason says 「對方 session 還在啟動」. Without `--message` nothing changes.
- `sampan dispatches [--all]` lists dispatches (columns aligned by display width); `sampan dispatches show <id> [--wait N]` advances one and prints its state, reason and whole reply (exit 124 when still going after `--wait`); `sampan dispatches cancel <id>` cancels one still queued, or stops waiting for the reply of a sent one (「不再等回覆」). Sending, delivery and cancelling are logged in `actions.log`.
- `sampan mcp serve`: a stdio MCP server (standard library only) with the tools `list_sessions`, `send` (`wait` up to 60 s), `new_session`, `dispatch_result` (`wait` up to 60 s) and `cancel_dispatch`. The caller is found from the server's parent processes (the tmux pane of the nearest claude / codex and its registry row); it is looked up again before each tool that acts or reads a dispatch. An unregistered caller can use the tools but gets no completion notice, and is recorded as 「未登記的 session（<agent>）」 (or 「未登記的 session」 when no agent or no process list is found), never 「終端機」. `dispatch_result` and `cancel_dispatch` only accept the caller's own dispatches. `new_session` runs the same checks as `sampan new` before asking; names with newlines or control characters, and the reserved names 「終端機」 and 「未登記的 session…」, are refused by `sampan new`, `rename` and `adopt` too. Dispatch records carry `from_kind` (`terminal` / `unregistered` / `session`; inferred for old records), and only a `session` is matched by name for notices and MCP ownership. While it runs, the server advances its caller's dispatches every 3 seconds; a dispatch not waited for sends the caller a completion notice (with Enter) when it is done, or a failure notice 「〔sampan：給 <target> 的派工 <id> 失敗：<reason>〕」 when it fails (none once `dispatch_result` has shown the result); programs it runs get stdin from `/dev/null`, never the JSON-RPC stream. `cancel_dispatch` also stops waiting for a sent dispatch.
- `[mcp] confirm` (default `true`): `send`, `new_session` and `cancel_dispatch` ask through an MCP elicitation form every time (approve, decline, or edit the message; the field is optional and an empty one sends the original, since a client need not prefill it); the agent's message is shown below a fixed separator line, declining creates no dispatch, and a client that does not declare elicitation is refused with 「這個 client 不支援核准表單；要用請在 config 設 [mcp] confirm = false」. `list_sessions` and `dispatch_result` never ask.
- `sampan mcp install` / `uninstall [--dry-run]`: registers `sampan mcp serve` with every enabled Claude profile (`claude mcp add --scope user`, with that profile's `CLAUDE_CONFIG_DIR`) and with Codex (`codex mcp add`, `CODEX_HOME` when not `~/.codex`); already-installed ones are skipped and results are logged in `actions.log`. `sampan doctor` shows where the sampan MCP is installed (nothing when nowhere). The docs record that Codex supports elicitation forms but auto-approves them under `--dangerously-bypass-approvals-and-sandbox`.
- The `sampan` screen watches dispatches: while it is open a background thread advances every pending dispatch every 3 seconds (never on the ui thread; its commands run with stdin closed), and a line `派工：N 排隊、M 等回覆（D 看清單）` shows under the list when some are queued or waiting. `D` opens the dispatch list (id, from, to, state, created, reason); `x` on a queued one asks, then cancels it; on a sent one it asks, then stops waiting for its reply; a finished one says why it cannot. Leaving the screen in the middle of a delivery waits for it to end (about 35 s at most). `D` with no dispatches says 「沒有派工」.

### Changed
- The Docker live smoke (`scripts/linux-smoke`) covers `sampan send`: the fake claude draws a Claude-style prompt box, takes a bracketed paste plus Enter, records what it receives and answers in its transcript. It checks that one multi-line CJK prompt with quotes, `$HOME` and backticks arrives byte for byte, that `--wait` prints the reply, and that a draft in the box keeps the dispatch queued with nothing pasted.
- The launchd auto-save now runs every 5 minutes (minute 0, 5, ... 55) instead of every hour. An hourly plist counts as an old schedule: `sampan doctor` warns and `sampan init` offers to reinstall it.
- A `history/` snapshot of the registry is kept only when a session really changed; a save that differs only in `seen_at`, `pid` or `server` no longer adds one (the registry itself is still written every time), so the newest 20 snapshots span much more than 20 saves.

## [0.10.0] - 2026-10-25

### Added
- Opening the `sampan` screen now starts the Codex daemon (`codex remote-control start`) in the background when it is not running, once per opening and never on the ui thread (15 s limit). The main screen shows 「正在啟動 Codex 常駐服務…」 meanwhile, or 「Codex 常駐服務啟動失敗：<reason>」 if it failed (no `codex` command, a non-zero exit, a timeout); 「找不到 codex 指令」 only shows when the list has a Codex session. `status`, `doctor` and `restore` never start it. Turn it off with `[ui] codex_auto_start = false` in `config.toml`.

## [0.9.1] - 2026-10-25

### Fixed
- tmux Codex sessions no longer lose their thread id when the Codex TUI is attached to the shared daemon (Codex 0.164+): the thread is stored as source `vscode` with originator `codex-tui`, and the daemon (not the TUI process) holds the rollout open. The threads table match now accepts `codex-tui` threads (Codex Desktop threads stay excluded), and a pane still unresolved asks the daemon for the single live `codex-tui` thread in its directory (several → the usual 「無法判斷」 warning). This also stops the 「Codex 其他對話」 block from listing a tmux session's own thread again.
- The 「Codex 常駐服務沒在執行」 note on the main screen now shows only when the list has a Codex session; it no longer appears for Claude-only use.
- The last-message line (「最後一句話」) skips Claude's compaction summary, and an injected leading self-closing tag such as `<artifact-content-authored-by-others/>` is treated as injected text.

## [0.9.0] - 2026-10-25

### Added
- Quota warnings: the account line shows `⚠` from 80% and `⛔` when a quota is used up, with the reset time (Claude and Codex).
- Read-only monitoring of the Codex daemon (`codex remote-control start`): Codex quota (saved to the state directory), tmux Codex session status, a 「Codex 其他對話（24 小時內）」 block on the main screen for threads that are not tmux sessions, and a `sampan doctor` line. Codex context use (⚠ above 80% of the model limit, read from the rollout file, no daemon needed) is shown for Codex sessions too. The ui reads the daemon in the background every 30 seconds (3 s per query); without the daemon quota falls back to the newest rollout file and the main screen shows a one-line 「Codex 常駐服務沒在執行」 note instead of the block.

## [0.8.1] - 2026-10-25

### Fixed
- The profile screen (`o`) no longer cuts a two-digit running count: 「12 個執行中」 showed as 「12 個執行」. The column now widens to its widest row.
- `sampan plugins sync` lists only plugins whose version or commit changed (a GitHub plugin that moved to a new commit without bumping its version shows `1.0.0（abc1234 → def5678）`), prints 「沒有變動」 for a profile where nothing changed and nothing failed, and shows the restart hint only when something changed or was removed.

## [0.8.0] - 2026-10-25

### Added
- Profile management: `sampan profile list | rename | disable | enable | forget`, and `profile add [--dir D] [--codex]` now also adds Codex accounts. Disabled profiles are hidden, cannot start sessions and are skipped by `plugins sync`; `restore` explains why their rows are not resumed. sampan still never deletes a profile directory; the usage guide says how to remove one by hand.
- `[profiles.X]` accepts `agent = "codex"` and `disabled = true`. An old `[codex]` table acts as an implicit Codex profile and is converted to `[profiles.<name>]` by the first `sampan profile rename / disable / enable / forget / add --codex`; once any Codex profile is in the file `[codex]` is ignored, and `[codex] enabled = false` means Codex is off.
- `sampan statusline install | uninstall [--profile P] [--yes]` (also offered by `sampan init`): wraps the `statusLine` command so sampan can record Claude's 5h / weekly quota in `usage/` in the state directory. `sampan doctor` reports it.
- Account lines at the top of the main list (running sessions, 5h and weekly quota; Codex quota is read from its newest rollout), and an accounts screen on `o` (rename, disable / enable, forget, install the status line, add).

### Changed
- Documentation: release pins move to v0.8.0.
- Codex is now a profile like Claude's. Multi-account Codex (choosing the account for a new session, switching between Codex accounts) is not supported yet: sampan uses the first enabled Codex profile.
- `actions.log` also records profile actions.
- `sampan codex` refuses to start when there is no enabled Codex profile, instead of running `codex` anyway.

## [0.7.3] - 2026-10-24

### Changed
- Documentation: release pins move to v0.7.3.

### Added
- `actions.log` also records the answer to each startup prompt (trust, update, hooks review) during a restart or
  `switch`, and `sampan doctor` shows where the log is and when it was last written.

## [0.7.2] - 2026-10-24

### Changed
- Documentation: release pins move to v0.7.2.
- `sampan stop` (and `R` restarts) send `/exit` to sessions in a `.claude/worktrees/` directory too, instead of always
  skipping them. Claude asks Keep / Remove worktree only when that run created the worktree; when the question shows up,
  sampan presses nothing and leaves it to you. A resumed session in a worktree now restarts like any other. A worktree
  session already showing the question, or whose screen can't be read, gets no keys at all, and `--force` never sends
  SIGTERM to a worktree session.
- The "still on the old version" list after a restart shows each session's reason (busy, asking about the worktree,
  sampan's own pane…), since the lines explaining it may have scrolled away.

## [0.7.1] - 2026-10-24

### Added
- `actions.log` in the state directory: the messages printed by plugin saves, `u` / `U`, `r`, marketplace changes,
  restarts (each step, and the sessions left on the old version), `forget` and `switch`, one line each with the time
  and the action (previews and cancelled actions are not logged). User names and tokens in URLs, GitHub tokens and
  `…TOKEN=` style assignments are masked; the file is 0600 and rotates to `actions.log.1` at 1 MB.

### Changed
- Documentation: release pins move to v0.7.1.

### Fixed
- The restart question after a plugin save was shown twice.
- After a save the restart question was asked over the layer-2 screen of before the save; it is now asked on the
  redrawn plugin list.

## [0.7.0] - 2026-10-24

### Added
- Plugin management screen: `p` in the ui. Two layers (a plugin list with an info card, then per-profile checkboxes), `r`
  checks for newer versions, `u` / `U` update, `a` adds a plugin, `/` and digits search and jump. Saving shows a preview
  of every change per profile and asks first; the config is backed up as `config.toml.bak-<stamp>` only when it is
  really rewritten, a failure in one profile leaves the other profiles' changes in place and changes the config only for
  profiles that succeeded, and a restart hint offers `R` (busy sessions and sampan's own pane are never restarted).
  Opening the screen never touches the network. `sampan plugins sync` remains for scripts.
- Marketplace sources tab (Tab; `t` in `--plain`) with the states 一致 / 來源不同 / 清單外 / 沒用到: add a source (`a`;
  URLs carrying a user name or token are refused, use git's credential helper), remove it from profiles (refused
  while that profile's config still lists plugins from it), and update one or all (`u` / `U`). Rows that cannot be
  changed show their reason in the card.
- `sampan forget <name> [--dry-run]` and `X` in the ui: remove a stopped or retired session from the registry after
  confirming. It prints the command to resume it by hand; conversation files are never deleted and the previous registry
  is kept in `history/`.

### Changed
- Documentation: release pins move to v0.7.0.
- `U` in the ui no longer offers to reinstall when nothing newer is found; it only says so. Reinstalling is
  `sampan update --force`.
- `sampan restore <name>` on a retired session now says `<name> 是 retired；先 sampan activate <name>`.
- Long messages in the ui now wrap instead of being cut off.
- ARCHITECTURE: the network invariant also lists what is pressed in the plugin screen (`r`, `u`, `U`, save); new modules
  are listed under Layers.

## [0.6.5] - 2026-10-24

### Added
- Switch a Claude session to another profile (another account, e.g. when one has used up its quota) and continue the
  same conversation: `P` in the ui, `sampan switch <name> <profile> [--dry-run]` on the command line. A running session
  exits and is reattached under the new profile in its own directory (trusting it automatically, as `move` does); a
  stopped one is reattached under the new profile directly. Plugins the new profile does not list are named first. If
  the new profile cannot see the transcript, it is moved there (never copied, so there is one copy only); an existing
  transcript of the same conversation in the new profile is never overwritten.

### Changed
- Documentation: release pins move to v0.6.5.

## [0.6.4] - 2026-10-23

### Fixed
- A Claude or Codex started as the pane's own command (`tmux new-session -s x claude`, no shell in between) is now
  seen: before, the session showed "沒有 agent", `save` warned `session 檔指向 … 不在那個 pane 裡` and never
  recorded its conversation, and `stop` could not stop it.
  `stop` reports such a session as closed (it closes with its agent), and `move` refuses it with a hint
  (`sampan stop` + `sampan restore` first), because no shell is left in the pane to relaunch in. `move` also checks that the pane it
  types the relaunch into is the one that went back to the shell.

### Changed
- AGENTS.md: agents open sessions with `sampan new` rather than raw `tmux new-session`.
- Documentation: release pins move to v0.6.4.

## [0.6.3] - 2026-10-23

### Security
- The state directory (and its `history/` and `hooks/`) is kept at `700` and every file sampan writes there (registry, history
  snapshots, `save.log`, lock, update-check cache, hook records) at `600`, whatever the umask; looser files left by an older
  version are fixed on the next write. The hourly launchd job runs with umask `077`, so its logs are private too (takes effect
  when the plist is rewritten, e.g. by `sampan init`). Tightening is best-effort: where chmod is refused (a state dir you do
  not own, some filesystems) the write still succeeds. A new `config.toml` from `sampan init` is created `600` (an existing one
  is never changed). SECURITY.md no longer asks you to `chmod` by hand.

### Fixed
- An action that fails in the ui no longer closes it: the message area shows `❌ <action> 失敗：<error>` and the list stays.
- `sampan stop` prints the "tmux unreadable" warning once instead of twice.

### Changed
- CI: Dependabot keeps the GitHub Actions and the Linux smoke base images current; the Linux smoke image pins uv (0.11.3) instead of `latest`.
- Tests: the guard also blocks network / mutating `git` subcommands inside shell strings.
- Documentation: the update check is described the same way in README and SECURITY.md (`U` checks again when no newer
  version is known yet, `sampan update` always checks again); the registry reference says times
  are stored in UTC; the usage guide says `m` starts at `[ui] start_dir` when the session's directory is gone; release pins
  move to v0.6.3.

## [0.6.2] - 2026-10-23

### Fixed
- `U` in the ui no longer trusts a stale update cache: when no newer version is known it checks again right then, and if it is
  still up to date (or the check fails) it offers to reinstall the current version.

### Added
- `sampan update [--yes] [--force]`: checks the newest version right then (no cache) and updates after asking; `--force` reinstalls
  even when up to date, `--yes` skips the question. It needs no config file.

### Changed
- Documentation: README notes that `sampan init` asks questions and should be run by you in a terminal; release pins move to v0.6.2.

## [0.6.1] - 2026-10-23

### Changed
- `sampan init` refuses to run when stdin is not a terminal (exit code 2, nothing written); `--yes` takes every default instead.
- The SessionStart hook is asked about only with `sampan init --hook`; repairing a broken hook is still offered. `sampan doctor` no longer reports an absent hook.
- `install.sh --yes` now runs `sampan init --yes` (only when there is a terminal; with no terminal init is skipped), and a failing `sampan init` no longer aborts the installer (it prints a note and carries on).
- `~/.claude-profiles/*.retired.*` directories are skipped by `sampan init` and `sampan doctor`.
- Documentation: README says that Claude Code is required and Codex CLI is optional, and the README has a short
  "What it changes on your machine" section plus a tip to alias `sampan` to `sp`.

### Added
- Session list: each row has a number (its place in the full list). Type `1`-`9` to jump to it; two digits typed within 1 second make
  one number (`1`, `2` is row 12). `/` searches by name (case-insensitive substring); Enter opens the selection, Esc cancels,
  Backspace on an empty query leaves search. Digits typed while searching go into the query.
- Plain menu (`sampan ui --plain`): `/text` searches; one match attaches, several are listed with their numbers and you pick one right away (Enter goes back).
- `AGENTS.md`: guidance for AI coding agents (what to tell a user, what to run, what never to run).

## [0.6.0] - 2026-10-23

First public release. Versions up to 0.5.3 were released privately under the name "berth"; their entries below are kept as history.

### Added
- `install.sh`, a one-line installer for macOS and Linux (`curl -fsSL https://raw.githubusercontent.com/royalroylo/sampan/main/install.sh | sh`):
  offers to install uv, tmux (and on Linux ps, lsof, git), installs `sampan`,
  prints the PATH line if needed, and runs `sampan init` (skipped, with a message, when Claude Code is missing or there is no terminal).
  Tested on Ubuntu 24.04 in Docker (`scripts/linux-smoke/install-test.sh`); not yet on macOS.
- Linux install section in the docs (apt/dnf commands, cron and systemd-timer examples for auto-save) and a "Testing on Linux" section in `CONTRIBUTING.md`.
- English README (`README.en.md`), documentation pages in `docs/` (zh-TW) and `docs/en/` (English), `LICENSE` (MIT), `SECURITY.md`, `CONTRIBUTING.md`, `ARCHITECTURE.md`, an issue template
  and package metadata (license, URLs, classifiers).
- `[ui] start_dir` config key: where the directory chooser of `n` starts.
- Platform guard: on systems other than macOS, `sampan init` skips the launchd schedule and says so, `sampan doctor` skips the
  Homebrew and launchd checks, and the tmux install hint is generic. Linux is experimental.
- `python -m sampan` works like the `sampan` command.
- `lsof` is looked up on `PATH` and then in the usual locations; when there is none, Codex conversation detection reports
  "unknown" instead of failing.
- The test suite refuses to run real `tmux`, `claude`, `codex`, `launchctl` or `uv`, and a test keeps private names out
  of the repository.

### Changed
- The command and package are `sampan` (`uv tool install git+https://github.com/royalroylo/sampan@v0.6.0`),
  the project lives at <https://github.com/royalroylo/sampan>, config is `~/.config/sampan/config.toml`, state is
  `~/.local/state/sampan/`, the environment variables are `SAMPAN_CONFIG` / `SAMPAN_STATE_DIR`, and the launchd
  label is `io.github.royalroylo.sampan-save`.
- Timestamps in the registry are stored in UTC and shown in local time. Registries written by older versions are read
  as before, and their times are shown unchanged.
- Self-update pins the newest version tag instead of reinstalling from the default branch; wording that assumed a
  particular terminal application or project directory is now neutral.
- `sampan move` run from the command line no longer sends keys blindly: it answers a trust prompt only when the path shown is
  exactly the destination, and every other prompt gets no keys. All prompt handling goes through one relay shared with the UI.
- All Claude and Codex screen markers and parsers live in one module (`screens.py`); session states are an enum
  (`State`) with a `StatusRow` record instead of display strings and dicts; the UI is split into a package
  (`sampan.ui.*`); code comments and docstrings are in English.

### Fixed
- When tmux cannot be read, sessions are shown as "unknown" instead of "stopped" with a resume offer.
- Registry history snapshots are pruned by modification time rather than file name.
- `sampan status` exits 1 when tmux cannot be read.
- Setting a session to an invalid state is rejected, and an unknown UI action raises instead of being ignored.

## [0.5.3] - 2026-10-21

### Fixed
- Pressing Enter on the session berth itself is running in now closes berth and resumes the conversation in that pane.

## [0.5.2] - 2026-10-21

### Fixed
- A stopped row that cannot be resumed but whose tmux session still exists (for example because a different program holds
  the pane) now opens that session on Enter.

## [0.5.1] - 2026-10-21

### Changed
- `n` and Enter on a stopped row go straight into tmux once the start command is sent, so a startup menu can be answered
  there. `R` and `m` still forward such menus to the berth screen.

## [0.5.0] - 2026-10-21

### Added
- Background check for a newer version. When one exists, the list shows a hint, and `U` updates with `uv` after an in-place
  confirmation and reopens berth.

## [0.4.5] - 2026-10-21

### Changed
- Documented that detaching from tmux returns to the berth list.

## [0.4.4] - 2026-10-21

### Added
- Colour in the UI: states, idle / busy / waiting, card field names and keys, and messages by outcome.

## [0.4.3] - 2026-10-21

### Added
- `stop`, `move` and `restore` report progress as they run (exit sent, who finished, who is still awaited, who resumed).

## [0.4.2] - 2026-10-21

### Fixed
- Sessions closed by `berth stop` stay in the registry; the next `save` no longer mistakes them for sessions the user
  closed and removes them.

## [0.4.1] - 2026-10-21

### Added
- Documentation for opening berth automatically on SSH login.

## [0.4.0] - 2026-10-21

### Changed
- README reorganised: three core ideas, "how to use", common situations, and a command reference.

## [0.3.2] - 2026-10-20

### Added
- `w` in the UI saves the registry immediately (same as `berth save`).

## [0.3.1] - 2026-10-20

### Added
- `berth rename`: renames the tmux session and the registry row together; the agent keeps running.

## [0.3.0] - 2026-10-20

### Added
- `berth adopt`: take over Claude / Codex agents running outside tmux and resume them in tmux.

## [0.2.1] - 2026-10-20

### Changed
- The automatic save now runs on the hour instead of at a fixed interval.

## [0.2.0] - 2026-10-20

### Added
- Marketplaces may be given as git URLs.
- `berth --version`.

### Security
- Credentials in git URLs are no longer shown in output.

[Unreleased]: https://github.com/royalroylo/sampan/compare/v0.34.0...HEAD
[0.34.0]: https://github.com/royalroylo/sampan/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/royalroylo/sampan/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/royalroylo/sampan/releases/tag/v0.32.0
[0.31.3]: https://github.com/royalroylo/sampan/releases/tag/v0.31.3
[0.31.2]: https://github.com/royalroylo/sampan/releases/tag/v0.31.2
[0.31.1]: https://github.com/royalroylo/sampan/releases/tag/v0.31.1
[0.31.0]: https://github.com/royalroylo/sampan/releases/tag/v0.31.0
[0.30.1]: https://github.com/royalroylo/sampan/releases/tag/v0.30.1
[0.30.0]: https://github.com/royalroylo/sampan/releases/tag/v0.30.0
[0.29.1]: https://github.com/royalroylo/sampan/releases/tag/v0.29.1
[0.29.0]: https://github.com/royalroylo/sampan/releases/tag/v0.29.0
[0.28.3]: https://github.com/royalroylo/sampan/releases/tag/v0.28.3
[0.28.2]: https://github.com/royalroylo/sampan/releases/tag/v0.28.2
[0.28.1]: https://github.com/royalroylo/sampan/releases/tag/v0.28.1
[0.28.0]: https://github.com/royalroylo/sampan/releases/tag/v0.28.0
[0.13.3]: https://github.com/royalroylo/sampan/releases/tag/v0.13.3
[0.13.2]: https://github.com/royalroylo/sampan/releases/tag/v0.13.2
[0.13.1]: https://github.com/royalroylo/sampan/releases/tag/v0.13.1
[0.13.0]: https://github.com/royalroylo/sampan/releases/tag/v0.13.0
[0.12.0]: https://github.com/royalroylo/sampan/releases/tag/v0.12.0
[0.11.1]: https://github.com/royalroylo/sampan/releases/tag/v0.11.1
[0.11.0]: https://github.com/royalroylo/sampan/releases/tag/v0.11.0
[0.10.0]: https://github.com/royalroylo/sampan/releases/tag/v0.10.0
[0.9.1]: https://github.com/royalroylo/sampan/releases/tag/v0.9.1
[0.9.0]: https://github.com/royalroylo/sampan/releases/tag/v0.9.0
[0.8.1]: https://github.com/royalroylo/sampan/releases/tag/v0.8.1
[0.8.0]: https://github.com/royalroylo/sampan/releases/tag/v0.8.0
[0.7.3]: https://github.com/royalroylo/sampan/releases/tag/v0.7.3
[0.7.2]: https://github.com/royalroylo/sampan/releases/tag/v0.7.2
[0.7.1]: https://github.com/royalroylo/sampan/releases/tag/v0.7.1
[0.7.0]: https://github.com/royalroylo/sampan/releases/tag/v0.7.0
[0.6.5]: https://github.com/royalroylo/sampan/releases/tag/v0.6.5
[0.6.4]: https://github.com/royalroylo/sampan/releases/tag/v0.6.4
[0.6.3]: https://github.com/royalroylo/sampan/releases/tag/v0.6.3
[0.6.2]: https://github.com/royalroylo/sampan/releases/tag/v0.6.2
[0.6.1]: https://github.com/royalroylo/sampan/releases/tag/v0.6.1
[0.6.0]: https://github.com/royalroylo/sampan/releases/tag/v0.6.0
