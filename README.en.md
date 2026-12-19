# sampan

English · [繁體中文](README.md)

Manages tmux sessions with one agent per session (Claude Code or Codex).

sampan remembers which conversation each session is running. After an agent exits, tmux closes or the machine reboots,
you can put every session back into its original conversation, one by one. It also keeps the plugins of several Claude
profiles in sync.

Every session has a fixed id and an optional alias (renaming or moving it to another folder loses neither its folder nor its dispatches); after a reattach, restart or account switch sampan resets the Remote Control name, and a whole folder of sessions can be switched to another profile in one go.

The main screen warns with ⚠ / ⛔ when a quota runs low, and reads the Codex daemon (`codex remote-control start`) read-only for status, quota and other conversations; if it is not running it is started once automatically when you open the screen, and if it still is not running sampan falls back to reading Codex's rollout files.

## Requirements

- macOS (Linux is experimental, see [Platforms and limits](docs/en/platforms.md))
- tmux
- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Claude Code (`claude`), required
- Codex CLI (`codex`), optional; skip it if you do not use Codex

No third-party Python dependencies. The package and the command are both `sampan`.

## Install

```
curl -fsSL https://raw.githubusercontent.com/royalroylo/sampan/main/install.sh | sh
```

Or by hand, two lines:

```
uv tool install git+https://github.com/royalroylo/sampan@v0.39.0
sampan init
```

`sampan init` asks questions — run it yourself in a terminal.

For what the one-liner does, reading it first, a private source, Linux, a new machine, PATH and what `sampan init` does, see the [install guide](docs/en/install.md).

Tip: sampan is a long name to type, and on macOS `sam` plus Tab collides with `/usr/bin/sample`. Add `alias sp=sampan` to your shell rc (sampan does not ship an `sp` binary).

## What it changes on your machine

- Config goes in `~/.config/sampan/`; the registry and history in `~/.local/state/sampan/`.
- macOS: one launchd job runs `sampan save` every 5 minutes. It only saves.
- The first run of 0.15 upgrades the registry and folders files to the new format, after a backup into `backup-0.15-<time>/`; the first run of 0.17 moves the dispatches from `dispatches.json` into `dispatches.db`, after a backup into `backup-0.17-<time>/` (`sampan migrate --revert` writes them back in the format 0.16 reads; run it before downgrading to 0.16).
- Claude's `settings.json` is not touched unless you run `sampan init --hook` (or accept repairing a hook installed earlier).
- Only when you agree (answer y to `sampan mcp install`'s question 「讓 agent 取信和回覆不用每次按允許？」, or pass `--allow-inbox`) does it add two entries, `mcp__sampan__inbox_take` and `mcp__sampan__reply`, to `permissions.allow` in each Claude profile's `settings.json`, after a backup `settings.json.bak-sampan-<time>`, leaving everything else as it was; `sampan mcp uninstall` removes only those two.
- The channel tools `channel_list` and `channel_send` (messaging another person's agent, see [docs/en/hub.md](docs/en/hub.md)) are added to `permissions.allow` only after **a consent of their own** (`sampan mcp install`'s second question, or `--allow-channel` passed by you); `sampan mcp uninstall` removes them too.
- The local channel tools `local_channel_list` and `local_channel_send` (sessions on one machine messaging each other, see [docs/en/hub.md](docs/en/hub.md)) also need **a consent of their own, asked once per profile** (`sampan mcp install`, or `--allow-local-channel --profile <name>` passed by you); consent is a guard against mistakes, not a boundary.
- It types into tmux panes only when you act: open, resume, stop, move or send (`sampan send` / `send-batch`, only into an empty prompt). A direct send (`--raw`) pastes one line starting with `/` and presses Enter, and no other key. A send with `--restore` to a stopped session reattaches it first (only the launch line, as `sampan restore` does, then the Remote Control name reset); a trust prompt or any other prompt is never answered for you.
- Only when you run `sampan mcp install` does it add the sampan MCP to each profile's and Codex's config (`claude mcp add --scope user`, `codex mcp add`); `sampan mcp uninstall` removes it. Both also edit Codex's `config.toml`: with `[mcp] confirm` on (the default) `install` adds the settings that make Codex ask before sampan's acting tools, and `install` with confirm off and `uninstall` remove only the ones set to `prompt` (tables a user set to `approve` are left); only sampan's own `[mcp_servers.sampan.tools.*]` tables change, each time after a backup `config.toml.bak-sampan-<time>`.
- Network: while the UI is open it checks sampan's version tags on GitHub at most every 6 hours; `U` checks again right away when no newer version is known yet, and `sampan update` always checks again.
- `sampan init` asks questions and must be run by you in a terminal. It refuses to run without one unless `--yes` is given.

More in [SECURITY.md](SECURITY.md).

## Usage

Type `sampan`. The session list is on the left, an info card for the row under the cursor on the right.

| Key | Action |
|---|---|
| Enter | Go into that session (a stopped one is resumed first) |
| `1`-`9` | Jump to that row (type two digits quickly for row 10 and up) |
| `/` | Search by name (Enter opens, Esc cancels) |
| `n` | Start new work |
| `s` | Put it away (the agent exits normally, the conversation is kept) |
| `R` | Resume several at once |
| `m` | Change working directory |
| `p` | Open plugin management (each profile's plugins and marketplace sources) |
| `o` | Accounts screen (quota per account, rename, disable, add, install the status line) |
| `X` | Remove a stopped or retired session from the registry (the conversation is not deleted) |
| `U` | Update sampan (updates when a newer version is already known; otherwise checks right then, and when already up to date it only says so; to reinstall use `sampan update --force`) |
| `q` | Quit |

- Starting the day: `sampan`, then Enter on the one you want.
- Putting something away half-way: `s`; to continue, press Enter and the same conversation is resumed.
- After a reboot: `sampan`, press `R` and confirm what to resume. sampan never resumes on its own.
- Scripts or a very narrow terminal: `sampan ui --plain`, or use the individual commands.

- Owner, parent and notifications (0.36 fields and display; 0.37 adds a master switch and the `stop_child`/`restore_child` tools): `sampan tree show|parent|owner|root` shows or sets each session's owner and parent, `sampan notify test|list` tests and lists each owner's notify command; settings and limits are in [docs/en/tree.md](docs/en/tree.md).

The full key reference, the commands and the rules for restore are in the [usage guide](docs/en/usage.md).

## Documentation

- [Install](docs/en/install.md)
- [Usage](docs/en/usage.md)
- [Session lifecycle: active, retired and running](docs/en/lifecycle.md)
- [SSH and tmux setup](docs/en/setup.md)
- [The hub: messages between your own machines, and channels between people](docs/en/hub.md)
- [Owner, parent, root and notifications](docs/en/tree.md)
- [Configuration and registry formats](docs/en/reference.md)
- [Platforms and limits](docs/en/platforms.md)
- [SECURITY.md](SECURITY.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [ARCHITECTURE.md](ARCHITECTURE.md)
- [CHANGELOG.md](CHANGELOG.md)

## License

MIT, see [LICENSE](LICENSE).
