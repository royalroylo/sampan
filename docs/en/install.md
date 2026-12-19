# Install

English · [繁體中文](../install.md) · [Back to README](../../README.en.md)

## One-line install

Works on macOS and Linux:

```
curl -fsSL https://raw.githubusercontent.com/royalroylo/sampan/main/install.sh | sh
```

What it does (it asks before installing anything; `--yes` answers yes to everything):

- Checks the system: macOS or Linux; anything else stops with a message.
- If uv is missing: asks, then runs uv's official installer (`curl -LsSf https://astral.sh/uv/install.sh | sh`). It does not edit your shell startup files.
- If tmux is missing: on macOS with Homebrew it asks to run `brew install tmux`; without Homebrew it only prints the Homebrew install command and stops (it never installs Homebrew). On Linux it uses apt, dnf, pacman or zypper (with sudo unless you are root); for any other package manager it lists what to install and stops.
- On Linux it also makes sure `ps`, `lsof` and `git` exist, asking once for everything that is missing.
- Runs `uv tool install --reinstall git+<source>@<version>` (the source is GitHub unless set, see "A private source" below; the version is the latest `v*` tag, or `v0.38.1` if it cannot be looked up, and with `SAMPAN_REPO` set an unreachable source stops the install). If sampan is already installed this upgrades it in place.
- If Claude Code (`claude`) is missing it does **not** install it: it prints `curl -fsSL https://claude.ai/install.sh | bash` and tells you to run `claude` once and log in. sampan is still installed, but `sampan init` is skipped (init stops without claude).
- If `~/.local/bin` is not on your PATH it prints the exact line to add for your shell (zsh, bash or fish); it never edits rc files.
- Finally it runs `sampan init` (interactive; answers are read from `/dev/tty`, because under `curl | sh` stdin is the pipe. With no terminal it skips init and tells you to run it) and prints `sampan --version`.

Options go after `sh -s --`, for example `curl ... | sh -s -- --yes --no-init`: `--yes` (also runs `sampan init --yes` when there is a terminal, so init takes its defaults; with no terminal init is skipped; if init fails the installer only says so and carries on), `--no-init`, `--version vX.Y.Z`, `--help`.

**Read it first**: if you would rather not pipe a script from the internet into a shell, download it, read it, then run it:

```
curl -fsSL https://raw.githubusercontent.com/royalroylo/sampan/main/install.sh -o install.sh
less install.sh
sh install.sh
```

The whole script sits in a `main` function that is called on the last line, so a truncated download runs nothing. The only
thing it pipes into a shell is uv's official installer; Claude Code is only printed.

## A private source (inside a company)

sampan can install and update from a private git location (the address lives in your settings, never in sampan's code or docs; `git.example.com` stands for it below). The update source is decided in this order: the environment variable `SAMPAN_REPO` → `[update] repo` in the config file → the public GitHub repo. It must be `https://host/path`, and **it must not contain `user:token@`** (it is refused); the token is set separately.

A new machine:

```
SAMPAN_REPO=https://git.example.com/org/sampan sh install.sh
```

When the installer cannot reach the source it does not quietly install an older version; it prints the steps to set the token by hand (sampan is not installed yet, so they are the equivalent `git config` commands; put your token in place of `<TOKEN>`). After the install it reminds you to save the source: the first time `SAMPAN_REPO=<url> sampan init` (the preview shows `[update]` and asks; `--yes` never writes it), or once a config exists `sampan update --set-repo <url>`. Without that, the next `sampan update` goes back to GitHub.

A machine that already has sampan (≥ 0.38.1):

```
sampan update --set-repo https://git.example.com/org/sampan   # a person only
pbpaste | sampan token set --host git.example.com             # the token comes from stdin, never an argument; on a terminal it asks without echo
sampan doctor                                                  # reachable, and git asks only sampan's credential file
sampan update
```

What `sampan token set` does: it saves the token as `~/.config/sampan/source-credential-<host>` (mode 600, two lines `username=` and `password=`; one file per host), then tells git, for **that host** only: an empty `credential.https://<host>.helper` first (it clears osxkeychain, Git Credential Manager and the like listed before it), then a helper that **answers only `get`**. Only `get` is on purpose: when a login fails (401) git sends `erase` to every helper, and a `store --file` helper would delete the token at the first 401. `--host` is required and must be the host of the update source (with a port, write `host:port`, e.g. `git.example.com:8443`), so that when the config file was changed by someone else the token does not go elsewhere; a wrong source or host is refused before the token is asked for. Any failing step puts the old settings back; it never touches the network, `sampan doctor` does the checking (and warns after a Git Credential Manager is installed or the gitconfig is replaced).

Notes:
- `sampan token set` and `sampan update --set-repo` are a person's alone (an agent, Claude's `!` prefix included, is refused); keep the token out of chats, memories and logs.
- `SAMPAN_REPO` beats the config file and does so silently (the environment of the tmux server, one line in a shell startup file): `sampan update` says where the source came from, and `sampan doctor` warns when the two disagree; unset it to go back to the file's source.
- The token must have no spaces, `@`, `:` or `/` (Gitea tokens are hexadecimal); a pasted URL is refused.
- Another OS user (`sudo -u <user>`): HOME may still be the original user's; `token set` refuses a HOME that is not yours. Use the login shell of `sudo -u <user> -i`.
- WSL: edit `.gitconfig` with a Linux editor (Notepad's CRLF breaks it), and keep the credential file off `/mnt/c`; without a token set first, Git Credential Manager opens a window.
- Known limit: "only a person may run it" stops an agent from calling `sampan token set` or `update --set-repo`; it does not stop an agent from editing `[update] repo` in `config.toml` or `SAMPAN_REPO` in the tmux server's environment. The protection is two layers: `token set` requires `--host` to equal the host of the current source, and `sampan doctor` warns when the source differs from the installed one or the environment variable from the config file. If you suspect the source was changed, read the origin `sampan update` prints, and `sampan doctor`.
- When the global git config cannot be written (read-only, managed by another tool), `token set` puts everything back and prints the three commands to run by hand (no token in them).

## Manual install

Without the script, on a new Mac, top to bottom (skip what you already have; Linux is in the next section):

```
# 1. Homebrew
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
# 2. tmux and uv
brew install tmux uv
# 3. Claude Code (run claude once afterwards and log in)
curl -fsSL https://claude.ai/install.sh | bash
# 4. sampan
uv tool install git+https://github.com/royalroylo/sampan@v0.38.1
sampan init
```

The package and the command it installs are both named `sampan`.
`uv tool install` puts `sampan` in `~/.local/bin`; if that is not on your PATH, add
`export PATH="$HOME/.local/bin:$PATH"` to your shell's startup file (for zsh, `~/.zshrc`).
Upgrade: press `U` in the `sampan` screen, run `sampan update [--yes] [--force]` (always a reinstall; `uv tool upgrade` is not tried first), or `uv tool install --reinstall git+https://github.com/royalroylo/sampan@v<new version>`
(`sampan --version` shows the current one).

## Linux

Linux is experimental (see [Platforms and limits](platforms.md)). The installer does the following for you; by hand:

```
# Debian / Ubuntu
sudo apt-get update && sudo apt-get install -y tmux procps lsof git
# Fedora / RHEL
sudo dnf install -y tmux procps-ng lsof git
# uv, then sampan
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install git+https://github.com/royalroylo/sampan@v0.38.1
sampan init
```

Install Claude Code the same way as above (`curl -fsSL https://claude.ai/install.sh | bash`, then run `claude` once and log in).

**Auto-save**: on Linux `sampan init` skips the auto-save schedule and says so. Set one up yourself if you want it, for example cron (`crontab -e`):

```
*/5 * * * * $HOME/.local/bin/sampan save --quiet
```

or a systemd user timer (tried on WSL2: the timer comes back after WSL restarts, and `Persistent=true` runs a missed save at boot; save as `~/.config/systemd/user/sampan-save.service` and `sampan-save.timer`, then `systemctl --user enable --now sampan-save.timer`):

```
# sampan-save.service
[Service]
Type=oneshot
ExecStart=%h/.local/bin/sampan save --quiet

# sampan-save.timer
[Timer]
OnCalendar=*:0/5
Persistent=true
[Install]
WantedBy=timers.target
```

Like the macOS schedule, it only saves; it never restores, starts or moves anything. How Linux is tested: [CONTRIBUTING.md](../../CONTRIBUTING.md#testing-on-linux).

### WSL

On Windows, install and use sampan inside WSL (for example Ubuntu), as for Linux above:

- Run the installer in a WSL terminal. In the Windows command prompt or Git Bash it stops (`unsupported system MINGW…`).
- Claude Code in WSL is a separate install (the Linux one) with its own login: WSL's `~/.claude` is not Windows'.
- Keep sessions in WSL's own directories (under `~`); `/mnt/c/…` is slow.
- Ubuntu's tmux is often older than Homebrew's (3.4, say). A `~/.tmux.conf` brought from a Mac that uses newer options (3.5's `extended-keys-format`, for example) shows an error screen on every attach; `sampan doctor` names the lines. The error screen goes away only after the tmux server restarts.
- For auto-save use the systemd user timer above: first add `[boot]` `systemd=true` to `/etc/wsl.conf`, then restart WSL.
- Restart WSL with `wsl.exe --shutdown` (`wsl --shutdown` typed inside WSL is not found). Then open a new terminal tab, enter with `wsl ~` and run `sampan restore`; going back into WSL in the old tab can garble every key in some terminals (for example WezTerm).
- When Windows restarts or WSL shuts down, tmux and every session end; run `sampan restore` yourself to bring them back.
- Plugins: put the marketplaces and plugins you use on Windows into `config.toml`, then `sampan plugins sync`. A private repo needs git credentials set up inside WSL first, or its marketplace cannot be added (`sampan doctor` reports 「清單上的 marketplace … 沒有加進來」): a self-hosted Git server can use `git config --global credential.helper store`; for GitHub you can borrow Windows' Git Credential Manager:
  ```sh
  git config --global credential.helper ""   # clear other helpers first
  git config --global --add credential.helper "/mnt/c/Program\ Files/Git/mingw64/bin/git-credential-manager.exe"
  git config --global credential.https://github.com.username <your GitHub user>
  ```
- User-level MCP servers (`claude mcp add --scope user`) do not come with the plugins; add them again in WSL. For ones that need Node, install the Linux Node in WSL first (for example from NodeSource): WSL's PATH carries the Windows paths by default, and `npx` may resolve to the Windows one under `/mnt/c/…`.
- Moving a Claude conversation that is under way on Windows into WSL (by hand):
  1. Note the conversation id (`/status` shows it) and `/exit` on the Windows side.
  2. Copy `%USERPROFILE%\.claude\projects\C--Users-…\<id>.jsonl` (and the folder of the same name, if there is one) to WSL's `~/.claude/projects/-mnt-c-Users-…/` (the folder name is the working directory inside WSL with every character other than letters and digits, `/`, `.`, `_` and spaces included, turned into `-`: `/mnt/c/Users/a.b/my_app` → `-mnt-c-Users-a-b-my-app`).
  3. In WSL `cd` to the same directory (`/mnt/c/…`), run `claude --resume <id>`, and once it is back hand it to sampan with `sampan adopt`.
  A Codex conversation records Windows paths (`C:\…`); there is no way to move it yet.

## What sampan init does

`sampan init` asks questions that write files, so it refuses to run (exit code 2, nothing written) when stdin is not a terminal. In a script, pass `--yes` to take every default (each question is still printed, followed by `→ 預設（--yes）`). **An agent must not run init for the user**; ask the user to run it in a terminal. Directories under `~/.claude-profiles/` whose name contains `.retired.` are treated as retired and skipped.

`sampan init` first checks for Homebrew (macOS), tmux, claude, codex (optional) and your PATH. If tmux is missing and
Homebrew exists it asks before running `brew install tmux`; for anything else it only prints the install command for you
to run (the Homebrew installer asks for your password). It stops without writing anything if tmux or claude is missing.
`sampan doctor` runs the same checks but only reports.

It then detects `~/.claude`, `~/.claude-profiles/*/` and the `CLAUDE_CONFIG_DIR` of running claude processes, asks for
profile names and writes `~/.config/sampan/config.toml` (showing it first). Running it again only proposes new items and
never touches a config file it cannot read. `init` also:

- optionally installs a SessionStart hook in each profile's `settings.json`. It is opt-in: init neither asks nor installs unless you run `sampan init --hook`. A hook that is installed but broken (it points to a sampan that no longer exists) is still offered for repair without `--hook`;
- on macOS, offers a 5-minute auto-save schedule (default yes; `sampan init --no-launchd` skips it):
  `~/Library/LaunchAgents/io.github.royalroylo.sampan-save.plist` runs `sampan save --quiet` every 5 minutes (a run missed
  during sleep is made up on wake). If `SAMPAN_CONFIG` / `SAMPAN_STATE_DIR` were set when you ran `init`, the schedule uses
  the same values. **The schedule only saves; it never restores, starts or moves anything.**

An example configuration is in [config.example.toml](../../config.example.toml); the format is described in [reference.md](reference.md).
