# Owner, parent, root and notifications

New in 0.36. **This version has fields and display only: there is no master switch and an agent gains no new ability.** sampan does not stop, start, reattach or limit any session because of an owner or a parent. The fields are shown on screen and prepared for a later version. On a machine that writes no `[tree]` and no `[notify]`, `list_sessions`, `status`, the screen, a healthy `doctor` and the answer of a successful `new_session` are the same as in 0.34.3. The exceptions: the logout reminder (its last words no longer name a version), `--help` now lists `tree` and `notify`, and an error answer of `new_session` now says why the parent was not recorded.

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

The other `[tree]` keys (limits, cooldowns and so on) are read and kept in this version but **do nothing**; a wrong value falls back to the default and `sampan doctor` says so.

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

Older versions (0.34.3 and before) never read `tree.json`, `notify.json`, `[tree]` or `[notify]`, so going back breaks nothing, and upgrading again finds the data as it was.

## Troubleshooting

- **What doctor says**: on a machine with no `[tree]` section, `sampan doctor` speaks only when `tree.json` cannot be read or has a loop, and otherwise prints what 0.34.3 printed; the full checks (orphan entries, parent chains, owner differences, the `actions.log` comparison and so on) run only when `[tree]` is written.
- **`tree.json` is broken** (cannot be read, not JSON): `list` and `status` act as if nothing were set, `tree` commands and `doctor` say it cannot be read, and every write is refused so the bad file is never overwritten. Do not edit it by hand. Copy the newest good `tree-*.json` from `state/history/` (a backup before each write, the newest 20 are kept) back to `state/tree.json`, or delete the file and set things again (you lose the owner and parent settings). A file written by a later version (`version` higher) can be read but not written.
- **Clearing an explicit owner**: there is no command in this version; back up `tree.json`, then delete that session's entry (or its `owner`) by hand.
- **Orphan entries**: after `sampan forget`, or when a session got a new id, `tree.json` keeps an entry with no session; `doctor` lists them. This version does not remove them by itself: edit `tree.json` by hand (back it up first). A parent that points to a session that no longer exists can be cleared with `sampan tree parent <session> --none`.
- **`notify.json` is broken**: `notify test` does not overwrite it (that would lose the other owners' passes) and says "notify.json 壞了：…；移走它再重新 notify test" (it is broken; move it away and run notify test again); `doctor` reports a fail too when a `[notify.*]` exists. Move `state/notify.json` away and run `notify test` again for each owner.
- **`notify test` did not pass**: the command exited non-zero, timed out, or the code was not typed correctly within 10 minutes (3 tries). The script's output is not shown; to investigate, run the script yourself.

## Known limits

1. There is no master switch and an agent has no new power; the fields are only for display and for preparing later.
2. The guards are not a security boundary: an agent that can run Bash under the same system account can edit `tree.json` directly; any background process that is outside the agent's process tree (tmux, launchd, a double fork or nohup, plus something like `script` to get a tty) is judged to be at a terminal and so can run the person-only commands; `doctor` only catches settings changed the normal way, not forged ones; `actions.log` rotates, and failing to write to it does not stop the action.
3. A terminal cannot tell which person on the machine is typing; within one owner a setting accepts whoever is at the terminal until identity checks exist; a setting between different owners is not open (except a parent that is the root).
4. An explicit owner is only used for display here; the limits and their floor still use the profile's owner (`[limits.owners]`).
5. `new_session` records a parent only when the new session is registered and has the same owner as the caller (or the caller is the root); when the caller cannot be identified it records nothing.
6. `notify test` does not prove who the recipient is, and a pass does not notice a change in the script's content.
7. If someone starts an agent inside the root's tmux and it poses as the root, `new_session` writes a parent across owners as the root (the exception for a parent that is the root); this is a guard against mistakes, not a security boundary.
