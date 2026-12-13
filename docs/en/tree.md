# Owner, parent, root and notifications

New in 0.36 (fields and display); **0.37 adds a master switch and two agent tools, `stop_child` and `restore_child`**. With the switch off (the default) no tool acts and nothing is written for it; `list_sessions`, `status` and the screen print as in 0.36. What does differ, whatever the switch says: `doctor` words, `tree show` (it marks a parent still waiting for confirmation; `--json` has two more keys, `confirmed_at` and `pending`), `tree root` (one more hint line about `never_stop`), the person-only commands below, and `context_k` for big reattaches. With it on, an agent may stop and reattach **its own direct children** under the rules below, without asking the user each time; a person still does everything else.

中文：[docs/tree.md](../tree.md)

## Terms

- **owner**: the person a session works for (a name: letters, digits, `_`, `-`, 1 to 32 characters).
- **parent**: the session that started this one, or answers for it (kept by the registry `id`, so rename, `/clear` and `save` do not lose it).
- **root**: the top session; `[tree] root` gives its id. The root has no parent.

## Config

```toml
[tree]
mode = "multi"       # "single": one person's machine, sessions without an owner count as the same owner; "multi": several people
# owner = "alice"    # single mode: the owner of sessions without one of their own
root = ""            # the id of the root session; sampan tree root prints a suggestion

[limits.owners]      # multi mode: which owner each profile belongs to (existing setting, unchanged)
alice = ["work-a"]   # owner = the list of its profiles
bob = ["work-b"]

[notify.alice]
command = ["/path/to/notify-script", "--to", "alice"]   # an argv list, no shell; the first element is an absolute path
timeout_s = 20                                           # 1 to 120, default 20

[notify.bob]
command = ["/path/to/notify-script", "--to", "bob"]
```

Keys for the tools (0.37), all optional:

```toml
[tree]
enabled = false        # the master switch; also needs the stamp that `sampan tree enable` writes
never_stop = ["<id>"]  # ids that no agent may stop (the root, the parents, any session that directs others); must not be empty to enable
y10_checked = false    # you read "What y10_checked asks you to confirm" below and agree; enable refuses without it
soft_ctx = 250000      # above this an agent cannot reattach a child (a person decides)
hard_ctx = 400000      # above this no agent restore of any kind
idle_min = 30          # a child must have had no activity this long to be stopped
regrace_min = 30       # a child that was just reattached is not stopped for this long
cooldown_min = 30      # a child that was just stopped is not reattached for this long
root_rate = 12         # calls per hour of stop_child + restore_child by the root
parent_rate = 6        # ... by any other parent
floor_per_owner = 3    # read but inactive in 0.37 (the reattach count check uses [limits] reserve_per_owner)
```

`owner_priority` and `rc_checked` are read and do nothing in 0.37. `cross_owner_stop = true` makes `tree enable` refuse and invalidates an existing stamp (cross-owner stops come in a later version). `codex_restore` is read, needs `y10_checked = true`, and still changes nothing: an agent cannot stop a Codex session, so no agent-written stop record exists for one, and `restore_child` refuses Codex targets. A wrong value falls back to the default and `sampan doctor` says so.

## The master switch

`sampan tree enable` (a person, at a terminal) checks: `[mcp] confirm` is true; root/owner and `never_stop` are set and exist; every session has an owner (multi mode); each owner's notification passed `notify test` in the last 7 days; `y10_checked` is true; no sampan process older than the install still runs (restart sessions after an upgrade). It asks you to confirm every parent that has no confirmation yet: ones a session recorded when it opened another one, and ones left by 0.36 or set by hand before (an unconfirmed parent grants nothing; after upgrading from 0.36, existing parents need this once; `sampan tree confirm <session>` or `sampan tree parent <session> <parent>` confirms one at any time). Then it writes an **enable stamp** into `tree.json`, bound to the version, root, mode, owner, `[mcp] confirm`, `y10_checked` and the `never_stop` list. The tools work only when `[tree] enabled = true` **and** the stamp is valid; changing any of those (a new sampan version too) invalidates it and the tools refuse until `tree enable` is run again. `sampan tree disable` clears the stamp. `sampan tree prune [--dry-run] [--runtime]` removes entries of sessions that no longer exist (`--runtime` also clears stop marks and events).

## What `y10_checked` asks you to confirm

The key name is kept from 0.36. `tree enable` refuses until you set it to `true` yourself after reading this, and the stamp is bound to its value. What follows is what sampan cannot check today. It comes from a small test (Claude Code 2.1.332, Codex 0.172.0); it is not a guarantee, and other versions may differ:

**Reattaching** (`restore_child`): the session re-reads its whole conversation, which costs quota and time (hence `soft_ctx` / `hard_ctx`). For a session with Remote Control on, the phone showed the same session after the reattach in the test (same name, history intact); sampan resets the name, and `sampan status` afterwards is worth a look. Agents do not reattach Codex sessions in this version: in the test a reattached Codex session once stopped at an update prompt while sampan reported it as reattached.

**Stopping** (`stop_child`):
- "Nobody is attached" only looks at tmux attach; it cannot see someone using the session through Remote Control. When the session is stopped, the phone shows that session as archived and not writable, and after a reattach the same one came back in the test; what happens to text typed on the phone but not yet sent was not tested.
- A session with a `/loop` schedule makes Claude ask "Background work is running" on exit. From 0.37.1 sampan answers Stay for you (nothing is lost) when it recognises the question on the screen: that stop fails with the reason, and the schedule is still there. When it does not recognise it (a changed layout, a task list so long that it makes the question very tall, a very narrow pane) but its title still starts a line within the last 30 non-empty lines and the input box is gone, or when the screen cannot be read at all: before `/exit` is sent, sampan does not send it and the stop fails with the reason; after `/exit` has gone out, sampan presses nothing and keeps waiting (the screen may come back, and Claude may still exit), and if it has not ended by the timeout the stop fails as a timeout: when the last look still could not read the screen, or saw only the title, the reason says that `/exit` was sent and what that look saw; when the last look was clean, it is the ordinary "did not end within N seconds". In neither case does SIGTERM go out: `--force` sends it only when a last look right before it reads the screen and finds no question, and no title with the input box gone. To get past a stop held back this way: go in and answer the question yourself, or let new output scroll those words out of the last 30 lines; `retire` can take `--no-stop` to only mark the session. To stop such a session, cancel the schedule first, or answer the question yourself. If you choose "Exit and stop tasks", the schedule is gone, a reattach does not bring it back, and the triggers missed while it was stopped are not made up; if you choose "Move to background and exit", the conversation splits into a second copy (a new conversation id) that keeps running in the background, and the original shows as stopped in sampan. sampan cannot tell whether an idle session has such a schedule; it only uses `idle_min` of inactivity as a stand-in, so a session whose schedule fires less often than `idle_min` looks idle, and the stop of that one meets the question above. Other kinds of schedules (for example a dynamic `/loop`) were not tested. A session running background shell work (a Monitor, for example) was reported busy by Claude in the test, so sampan sends it no stop.

Setting `true` says you understand these limits and accept agents stopping and reattaching their own children within the rules above.

## The tools

Both are for an agent session (an MCP server started by an agent); the caller must be a registered session, looked up again at each call. They are not "acting" tools: they do not ask the user each time, so the rules below are the only gate. Every call counts against the hourly limit (a refused one too); a refusal that only says busy or full is not counted.

- `stop_child(session)`: stops a **direct child** of the caller (parent set or confirmed by a person), same owner, not in `never_stop`, idle for `idle_min`, no unfinished dispatch to or from it, none of its own children still running, nobody attached, not a Codex session. A record (a dispatch; `dispatch_result` shows it) is written and a separate background process does the stop with the ordinary stop; it re-checks every rule first and never wipes an input box that has text. The caller is notified at the end.
- `restore_child(session)`: reattaches a child the **caller itself stopped** with `stop_child`, if nothing touched it since (a person starting it counts as touching), its profile has quota, its conversation is not over `soft_ctx`, `cooldown_min` has passed, and the machine has room. For this tool the count limit always blocks whatever `[limits] count_mode` says, there is no override, and a full-machine answer lists the children you could stop. Only the reattach is done; no message is sent.

## Other changes in 0.37

These apply whatever `[tree] enabled` says:

- An agent's shell call of stop, retire, restore, restart, switch, move, forget, rename, activate, `profile forget`, `send --restore|--raw` or `dispatches resend` is refused (people at a terminal only). When the process table cannot tell who is calling, these are refused too (a person can retry in a normal terminal).
- An agent's `send restore` of a conversation over `soft_ctx` needs `context_k` (thousands of tokens it looked at); over `hard_ctx` only a person reattaches it.
- `tools/list` now includes `stop_child` and `restore_child` (they refuse while the switch is off).
- A person's resend of an agent's reattach dispatch that is over `hard_ctx` is told to `sampan restore` it first.
- `sampan rename` on a plain screen row is for people only.
- `send_batch` refuses the same session twice with different `context_k`.


## The effective owner

A session's owner is, in order:

1. the one set explicitly with `sampan tree owner` (in `tree.json`);
2. in `single` mode, `[tree] owner`;
3. the owner its profile has in `[limits.owners]`;
4. otherwise empty.

Two sessions count as the same owner (`same_owner`) when both names are equal; **an empty owner counts as the same person only in `single` mode** (one person's machine). In `multi` mode empty is not the same person.

An explicit owner is only used for display in this version: the session limits and their floor still use the owner of the profile.

## Commands

| Command | What it does |
|---|---|
| `sampan tree show [session] [--json]` | Shows owner (and where it came from) and parent; read only |
| `sampan tree root [session]` | Shows `[tree] root`, or which session to use as root; read only |
| `sampan tree parent <session> <parent｜--none>` | Sets or clears the parent |
| `sampan tree owner <session> <owner>` | Sets an explicit owner |
| `sampan notify test <owner>` | Sends a confirmation code through `[notify.<owner>]`; passes only when you type it at the terminal |
| `sampan notify list` | Each owner's command and when it last passed (stale after 7 days) |

`tree parent`, `tree owner` and `notify test` work only for you, in a normal terminal, and ask you to confirm; an agent or a background job is refused. Running them inside Claude's `!` does not work: run them in a normal terminal. A parent must have the same owner as the child (or be the root), loops are refused and the root has no parent; a setting between two different owners is not open in this version. `tree owner` is also refused when it would give the session another owner than its current parent or children (a parent that is the root excepted); clear the link first with `tree parent --none`. When `tree.json` was written by a later version, `tree show` says it is read only and to upgrade sampan (`status` and `list_sessions` say so too when `[tree]` is written).

`new_session` (MCP) records the caller as the new session's parent when the caller is known, the new session is registered (Claude at once, Codex when it has a conversation) and both have the same owner (or the caller is the root). Without a `[tree]` section a successful answer is the same as in 0.34.3; when the parent cannot be recorded, the `note` of the answer says "上級關係沒記下來：…" (the parent link was not recorded) only when `[tree]` is written, and when the call ends in an error (for example it stops at a prompt) the reason is always appended to the error text.

Owner and parent appear in `sampan status`, the detail card and MCP `list_sessions` only when a `[tree]` section is written; without it nothing changes.

## Notifications

`command` of `[notify.<owner>]` is an argv list, **run without a shell**. When sampan runs it:

- the message is on **stdin**;
- the environment is only these four variables (nothing is inherited): `PATH` (`/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin`), `HOME`, `LANG` (`C.UTF-8` when unset) and `SAMPAN_NOTIFY_OWNER` (the owner's name);
- it runs in its own process group, and the whole group is killed at the timeout;
- what it prints is **neither kept nor shown**: only the exit code and the number of bytes written are used.

**The notify script must finish sending before it exits; when it exits sampan terminates its whole process group** (a child left in the background is killed, so do not hand the sending to the background).

**The notify script must treat stdin as data and never use it to build a shell command** (no `eval`, no `sh -c "… $(cat)"`, no backticks). The message can contain untrusted text.

`notify test` only proves that the channel can send and that somebody answers at the terminal; it does **not** prove who the recipient is. The pass record (`state/notify.json`) keeps a hash of the argv only, so a script file whose content changed is not noticed.

## Going back to an older version

Run `sampan tree disable` first (it also marks any open `stop_child`/`restore_child` record as failed, so an older version never treats it as mail). Older versions (0.34.3 and before) never read `tree.json`, `notify.json`, `[tree]` or `[notify]`, so going back breaks nothing, and upgrading again finds the data as it was.

## Troubleshooting

- **What doctor says**: on a machine with no `[tree]` section, `sampan doctor` speaks only when `tree.json` cannot be read or has a loop, and otherwise prints what 0.34.3 printed; the full checks (orphan entries, parent chains, owner differences, the `actions.log` comparison and so on) run only when `[tree]` is written.
- **`tree.json` is broken** (cannot be read, not JSON): `list` and `status` act as if nothing were set, `tree` commands and `doctor` say it cannot be read, and every write is refused so the bad file is never overwritten. Do not edit it by hand. Copy the newest good `tree-*.json` from `state/history/` (a backup before each write, the newest 20 are kept) back to `state/tree.json`, or delete the file and set things again (you lose the owner and parent settings). A file written by a later version (`version` higher) can be read but not written.
- **Clearing an explicit owner**: there is no command in this version; back up `tree.json`, then delete that session's entry (or its `owner`) by hand.
- **Orphan entries**: after `sampan forget`, or when a session got a new id, `tree.json` keeps an entry with no session; `doctor` lists them. This version does not remove them by itself: edit `tree.json` by hand (back it up first). A parent that points to a session that no longer exists can be cleared with `sampan tree parent <session> --none`.
- **`notify.json` is broken**: `notify test` does not overwrite it (that would lose the other owners' passes) and says "notify.json 壞了：…；移走它再重新 notify test" (it is broken; move it away and run notify test again); `doctor` reports a fail too when a `[notify.*]` exists. Move `state/notify.json` away and run `notify test` again for each owner.
- **`notify test` did not pass**: the command exited non-zero, timed out, or the code was not typed correctly within 10 minutes (3 tries). The script's output is not shown; to investigate, run the script yourself.

## Known limits

1. With `[tree] enabled` off (default) there is no new power for an agent. With it on, the two tools above are the only new power.
2. The guards are not a security boundary: an agent that can run Bash under the same system account can edit `tree.json` directly; any background process that is outside the agent's process tree (tmux, launchd, a double fork or nohup, plus something like `script` to get a tty) is judged to be at a terminal and so can run the person-only commands; `doctor` only catches settings changed the normal way, not forged ones; `actions.log` rotates, and failing to write to it does not stop the action.
3. A terminal cannot tell which person on the machine is typing; within one owner a setting accepts whoever is at the terminal until identity checks exist; a setting between different owners is not open (except a parent that is the root).
4. An explicit owner is only used for display here; the limits and their floor still use the profile's owner (`[limits.owners]`).
5. `new_session` records a parent only when the new session is registered and has the same owner as the caller (or the caller is the root); when the caller cannot be identified it records nothing.
6. `notify test` does not prove who the recipient is, and a pass does not notice a change in the script's content.
7. If someone starts an agent inside the root's tmux and it poses as the root, `new_session` writes a parent across owners as the root (the exception for a parent that is the root); this is a guard against mistakes, not a security boundary.
8. The enable stamp is an accident guard, not a security boundary: it is checked on every use, but an agent with Bash under the same system account could forge `tree.json` (the stamp's `by` field is self-declared).
9. Codex sessions cannot be stopped or reattached by an agent in 0.37.
10. If the background helper dies in the middle, the record fails with "result unknown"; look at the session before trying again.
11. A running session's MCP server reads `config.toml` when it starts: after changing `[tree]` there, run `sampan tree disable` (it takes effect at once) and restart the sessions.
12. If someone types into a child's input box in the moment between the empty-box check and the `/exit` that `stop_child` sends, that text is cleared.
13. The "recently reattached" protection (`regrace_min`) counts from the `restore_child` call, and again from the finish when the background helper completes the reattach.
