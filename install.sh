#!/bin/sh
# sampan installer for macOS and Linux.
#   curl -fsSL https://raw.githubusercontent.com/royalroylo/sampan/main/install.sh | sh
#   curl -fsSL .../install.sh | sh -s -- --yes --version v0.38.1
# Read it first if you like: download it, open it, then run `sh install.sh`.
# Options: --yes (assume yes to every question, and run `sampan init --yes` so init takes its defaults)  --no-init (do not run `sampan init`)  --version vX.Y.Z  --help
# Environment: SAMPAN_REPO (https URL of a private source to install from, no user:token@ in it; default: the GitHub repo above;
#   it is remembered by `sampan init` or `sampan update --set-repo`, and the token is set with `sampan token set`).
# Testing overrides (env): SAMPAN_INSTALL_SPEC (exact spec for `uv tool install`, e.g. a local path),
#   SAMPAN_INSTALL_TTY (file to read answers from instead of /dev/tty).
# Everything lives in main(), called on the last line, so a truncated download runs nothing.
set -eu

DEFAULT_REPO_URL="https://github.com/royalroylo/sampan"
REPO_URL="${SAMPAN_REPO:-$DEFAULT_REPO_URL}"
FALLBACK_VERSION="v0.38.1"

say() { printf '%s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }
die() { warn "error: $*"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

usage() {
    cat <<'USAGE'
Usage: install.sh [--yes] [--no-init] [--version vX.Y.Z]

Installs sampan (package sampan) with uv, after offering to install what is missing
(uv, tmux; on Linux also ps, lsof, git). Then runs `sampan init` if Claude Code is installed.

  --yes             assume yes to every question; `sampan init` also takes its defaults (`sampan init --yes`)
  --no-init         do not run `sampan init`
  --version vX.Y.Z  install this tag (default: the latest v* tag, or v0.38.1 if it cannot be found; with SAMPAN_REPO set
                    there is no fallback: a source that cannot be reached is an error)

Environment: SAMPAN_REPO=https://host/path  install from this private source instead of GitHub (no user:token@ in it)
USAGE
}

# ask "question": 0 = yes, 1 = no. Answers come from the terminal (stdin is the pipe under `curl | sh`);
# with no terminal the answer is no.
ask() {
    if [ "$ASSUME_YES" = 1 ]; then
        say "$1 [y/N] y (--yes)"
        return 0
    fi
    if [ "$HAVE_TTY" != 1 ]; then
        say "$1 [y/N] n (no terminal to ask on)"
        return 1
    fi
    printf '%s [y/N] ' "$1"
    ans=""
    read -r ans <"$TTY" || ans=""
    case "$ans" in y | Y | yes | YES | Yes) return 0 ;; *) return 1 ;; esac
}

detect_tty() {
    TTY="${SAMPAN_INSTALL_TTY:-/dev/tty}"
    HAVE_TTY=0
    if ( : <"$TTY" ) 2>/dev/null; then HAVE_TTY=1; fi
}

# macOS: brew is often installed but not on PATH (a non-login shell, or `curl | sh` over ssh): probe the usual places.
find_brew() {
    have brew && return 0
    for d in /opt/homebrew/bin /usr/local/bin; do
        if [ -x "$d/brew" ]; then PATH="$d:$PATH"; export PATH; return 0; fi
    done
    return 0
}

# Package manager for Linux: sets PM and SUDO.
detect_pm() {
    PM=""
    if have apt-get; then PM=apt
    elif have dnf; then PM=dnf
    elif have pacman; then PM=pacman
    elif have zypper; then PM=zypper
    fi
    SUDO=""
    if [ "$(id -u)" != 0 ]; then
        if have sudo; then SUDO="sudo"; else SUDO="__nosudo__"; fi
    fi
}

# pkg_install "tmux" "procps" ...: install the given package names (already mapped for $PM).
pkg_install() {
    if [ "$SUDO" = "__nosudo__" ]; then
        warn "Not root and sudo is missing. Install these as root, then run this again: $*"
        return 1
    fi
    case "$PM" in
        apt) $SUDO apt-get update && $SUDO apt-get install -y "$@" ;;
        dnf) $SUDO dnf install -y "$@" ;;
        pacman) $SUDO pacman -S --needed --noconfirm "$@" ;;
        zypper) $SUDO zypper --non-interactive install "$@" ;;
        *) return 1 ;;
    esac
}

# Package name of a tool for $PM.
pkg_name() {
    case "$1" in
        ps) case "$PM" in dnf | pacman) echo procps-ng ;; *) echo procps ;; esac ;;
        *) echo "$1" ;;
    esac
}

ensure_system_tools() {
    if [ "$OS" = Darwin ]; then
        # git comes with the Xcode command line tools; without them /usr/bin/git is a stub that opens a dialog.
        if [ -z "${SAMPAN_INSTALL_SPEC:-}" ] && ! xcode-select -p >/dev/null 2>&1; then
            die "the Xcode command line tools (git) are missing. Run 'xcode-select --install', wait for it to finish, then run this again."
        fi
    fi
    missing=""
    have tmux || missing="$missing tmux"
    if [ "$OS" = Linux ]; then
        have ps || missing="$missing ps"
        have lsof || [ -x /usr/sbin/lsof ] || [ -x /usr/bin/lsof ] || missing="$missing lsof"
        have git || missing="$missing git"
    fi
    [ -n "$missing" ] || return 0
    say "Missing:$missing"
    if [ "$OS" = Darwin ]; then
        # Only tmux can be missing here (ps and lsof come with macOS).
        find_brew
        if have brew; then
            ask "Run 'brew install tmux'?" || die "tmux is required. Install it ('brew install tmux') and run this again."
            brew install tmux
        else
            warn "tmux is needed, and Homebrew is not installed. Install Homebrew first (it asks for your password):"
            # shellcheck disable=SC2016  # the $(...) is for the user's shell, not ours
            warn '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
            warn "then run this installer again."
            exit 1
        fi
        return 0
    fi
    detect_pm
    pkgs=""
    for t in $missing; do pkgs="$pkgs $(pkg_name "$t")"; done
    if [ -z "$PM" ]; then
        die "no supported package manager (apt, dnf, pacman, zypper) found. Install these yourself:$pkgs, then run this again."
    fi
    sudo_note=""
    [ -n "$SUDO" ] && sudo_note=" with sudo"
    # shellcheck disable=SC2086  # $pkgs is a deliberate word list
    ask "Install$pkgs with $PM$sudo_note?" || die "Needed:$pkgs. Install them ($PM) and run this again."
    # shellcheck disable=SC2086
    pkg_install $pkgs || die "package install failed"
    have tmux || die "tmux is still missing after the install"
}

ensure_uv() {
    if have uv; then UV=uv; return 0; fi
    if [ -x "$HOME/.local/bin/uv" ]; then UV="$HOME/.local/bin/uv"; return 0; fi
    say "uv (the Python tool installer) is missing."
    ask "Install uv with its official installer (curl -LsSf https://astral.sh/uv/install.sh | sh)?" ||
        die "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
    have curl || die "curl is required to install uv"
    # INSTALLER_NO_MODIFY_PATH: uv will not edit your shell startup files; the PATH line is printed at the end.
    curl -LsSf https://astral.sh/uv/install.sh | INSTALLER_NO_MODIFY_PATH=1 sh
    [ -x "$HOME/.local/bin/uv" ] || die "uv was not found at $HOME/.local/bin/uv after its installer ran"
    UV="$HOME/.local/bin/uv"
}

# check_repo_url: a source is a plain https URL; a token in it would reach ps, uv's install record and the screen.
check_repo_url() {
    case "$REPO_URL" in
        https://*) ;;
        *) die "SAMPAN_REPO must be an https URL" ;;
    esac
    # a plain URL: letters, digits and . _ ~ : / % + = , [ ] - only. No user:token@, no spaces, no ? or #, nothing a shell would read.
    case "$REPO_URL" in
        *[!]A-Za-z0-9._~:/%+=,[-]*) die "SAMPAN_REPO must be a plain https URL: no user:token@, spaces, quotes, ? or # (the token is set separately with 'sampan token set --host <host>')" ;;
    esac
    # the same normal form as sampan itself (update.validate_repo): no trailing /, no .git, lower-case host, and a path is required
    u="$REPO_URL"
    while [ "${u%/}" != "$u" ]; do u="${u%/}"; done
    u="${u%.git}"
    rest="${u#https://}"
    h="${rest%%/*}"
    p="${rest#"$h"}"
    [ -n "${p#/}" ] || die "SAMPAN_REPO needs a path: https://host/path"
    # and the host and path sampan itself accepts: a host, a port that is digits, no : [ ] in the path
    case "$h" in '' | *:) die "SAMPAN_REPO needs a host and, when there is a port, its number: https://host[:port]/path" ;; esac
    case "$h" in \[*) ;; *:*) case "${h#*:}" in *[!0-9]*) die "SAMPAN_REPO has a port that is not a number" ;; esac ;; esac
    case "$p" in *:* | *\[* | *\]*) die "SAMPAN_REPO has a path with : [ or ] in it" ;; esac
    REPO_URL="https://$(printf '%s' "$h" | tr 'A-Z' 'a-z')$p"
}

# is_private_source: SAMPAN_REPO names a source other than the public default.
is_private_source() { [ "$REPO_URL" != "$DEFAULT_REPO_URL" ]; }

repo_host() { h="${REPO_URL#*://}"; echo "${h%%/*}"; }

# sq STRING: STRING as one shell word, in the form Python's shlex.quote gives it (`sampan doctor` compares the helper
# character for character with the one `sampan token set` writes).
sq() {
    case "$1" in
        *[!A-Za-z0-9_@%+=:,./-]*) printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\"'\"'/g")" ;;
        *) printf '%s' "$1" ;;
    esac
}

# no_token_help: what to do when the private source cannot be reached (usually: the token is not set yet). sampan itself is
# not installed yet, so this is the same thing `sampan token set` does, by hand. <TOKEN> stays a placeholder.
no_token_help() {
    host=$(repo_host)
    # the file name sampan uses (credential_path): next to the config file, the lower-case host, anything but letters, digits . and - turned into _
    hostfile=$(printf '%s' "$host" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9.-' '_')
    cfgdir=$(config_dir) || exit 1
    credfile="$cfgdir/source-credential-$hostfile"
    key="credential.https://$(printf '%s' "$host" | tr 'A-Z' 'a-z').helper"
    helper="!f() { test \"\$1\" = get && cat $(sq "$credfile"); }; f"
    warn "error: cannot reach $REPO_URL (no token set yet, a wrong or revoked token, or no network)."
    warn "Set the token first (sampan is not installed yet, so by hand; the token is typed at a prompt, so it stays out of your shell history):"
    warn "(the line below needs bash or zsh: read -s)"
    warn "   mkdir -p $(sq "$cfgdir"); rm -f $(sq "$credfile"); ( umask 077; printf 'token: '; IFS= read -rs T; echo; printf 'username=sampan-bot\\npassword=%s\\n' \"\$T\" > $(sq "$credfile") ); chmod 600 $(sq "$credfile")"
    warn "  git config --global --unset-all $(sq "$key")"
    warn "  git config --global --add $(sq "$key") ''"
    warn "  git config --global --add $(sq "$key") $(sq "$helper")"
    warn "then run this installer again (or pass --version vX.Y.Z). On WSL: edit with a Linux editor, and keep the file off /mnt/c."
    exit 1
}

# config_dir: where sampan keeps its config file (SAMPAN_CONFIG, else ~/.config/sampan), as an absolute path like credential_path.
config_dir() {
    c="${SAMPAN_CONFIG:-$HOME/.config/sampan/config.toml}"
    c=$(printf '%s' "$c" | tr -s /)  # a// and a HOME ending in / are one slash, like Python's abspath
    case "$c" in
        /*) ;;
        *) die "SAMPAN_CONFIG must be an absolute path (it is $c)" ;;
    esac
    case "/$c/" in */./* | */../*) die "SAMPAN_CONFIG must be a plain absolute path, without . or .. in it" ;; esac
    d="${c%/*}"
    echo "${d:-/}"
}

# no_prompt CMD...: run CMD where nothing can stop to ask for credentials: no terminal prompt, no Git Credential Manager window,
# no askpass program (also not one set as core.askPass). A subshell, so our own environment is not changed.
no_prompt() (
    unset GIT_ASKPASS SSH_ASKPASS SSH_ASKPASS_REQUIRE
    GIT_TERMINAL_PROMPT=0
    GCM_INTERACTIVE=never
    export GIT_TERMINAL_PROMPT GCM_INTERACTIVE
    n="${GIT_CONFIG_COUNT:-0}"
    case "$n" in '' | *[!0-9]*) n=0 ;; esac
    while [ "${n#0}" != "$n" ] && [ "${#n}" -gt 1 ]; do n="${n#0}"; done  # 08 is 8, not an octal error
    export GIT_CONFIG_COUNT=$((n + 1)) "GIT_CONFIG_KEY_$n=core.askPass" "GIT_CONFIG_VALUE_$n="
    "$@"
)

latest_version() {
    if have git; then
        tag=$(no_prompt git ls-remote --tags --refs "$REPO_URL" 2>/dev/null |
            sed 's|.*refs/tags/v||' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1) || tag=""
        [ -z "$tag" ] || tag="v$tag"
        if [ -n "$tag" ]; then echo "$tag"; return 0; fi
    fi
    return 0  # prints nothing when the lookup failed; the caller then uses FALLBACK_VERSION
}

# source_hint: the update source is only remembered by `sampan init` or `sampan update --set-repo`; without that the next
# `sampan update` goes back to GitHub. Tells the exact command, and the token step.
source_hint() {
    is_private_source || return 0
    cfg="${SAMPAN_CONFIG:-$HOME/.config/sampan/config.toml}"
    url=$(sq "$REPO_URL")
    say ""
    if [ ! -f "$cfg" ]; then
        say "The update source is not saved yet. Run 'sampan init' like this (it shows [update] repo in the preview and asks):"
        say "  SAMPAN_REPO=$url sampan init"
        say "or, once a config exists:  sampan update --set-repo $url"
    elif ! grep -Eq '^[[:space:]]*repo[[:space:]]*=' "$cfg" 2>/dev/null; then
        say "The update source is not saved in $cfg. Run:"
        say "  sampan update --set-repo $url"
    fi
    say "Without it the next 'sampan update' goes back to GitHub. Token for $(repo_host): sampan token set --host $(repo_host) < token-file, then sampan doctor."
}

path_hint() {
    # ORIG_PATH: the PATH this installer was started with (what the user's own shell has), not our adjusted one.
    case ":$ORIG_PATH:" in *":$BIN_DIR:"*) return 0 ;; esac
    say ""
    say "$BIN_DIR is not on your PATH. Add it (then open a new terminal):"
    case "${SHELL:-}" in
        */fish) say "  fish_add_path $BIN_DIR" ;;
        */zsh) say "  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zshrc" ;;
        */bash) say "  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.bashrc" ;;
        *) say "  export PATH=\"$BIN_DIR:\$PATH\"   # put this in your shell's startup file" ;;
    esac
}

main() {
    ORIG_PATH="$PATH"
    ASSUME_YES=0
    DO_INIT=1
    VERSION=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --yes | -y) ASSUME_YES=1 ;;
            --no-init) DO_INIT=0 ;;
            --version)
                [ $# -ge 2 ] || die "--version needs a value, e.g. --version v0.38.1"
                VERSION="$2"
                shift
                ;;
            --version=*) VERSION="${1#--version=}" ;;
            -h | --help) usage; exit 0 ;;
            *) usage >&2; die "unknown option: $1" ;;
        esac
        shift
    done

    case "$(uname -s)" in
        Darwin) OS=Darwin ;;
        Linux) OS=Linux ;;
        *) die "unsupported system $(uname -s): sampan runs on macOS and Linux" ;;
    esac
    detect_tty
    check_repo_url

    ensure_system_tools
    is_private_source && ! have git && die "git is required to install from a private source (sampan cannot reach it without git)"
    ensure_uv

    case "$VERSION" in "" | v*) ;; *) VERSION="v$VERSION" ;; esac  # --version 0.38.1 means v0.38.1
    if [ -z "$VERSION" ]; then
        VERSION=$(latest_version)
        if [ -z "$VERSION" ]; then
            # the public default may fall back to the version this script was made for; a private source that cannot be
            # reached is an error, not a reason to install an older one from somewhere else
            is_private_source && no_token_help
            VERSION="$FALLBACK_VERSION"
        fi
    fi
    SPEC="${SAMPAN_INSTALL_SPEC:-git+$REPO_URL@$VERSION}"

    say "Installing sampan ($SPEC)..."
    # --reinstall (not --force): replaces sampan over sampan, but never overwrites some other program called sampan.
    no_prompt "$UV" tool install --reinstall "$SPEC" || die "installing $SPEC failed"

    BIN_DIR=$("$UV" tool dir --bin 2>/dev/null) || BIN_DIR="$HOME/.local/bin"
    [ -x "$BIN_DIR/sampan" ] || die "sampan was installed but is not in $BIN_DIR"

    skip_init=""
    if [ "$DO_INIT" != 1 ]; then
        skip_init="--no-init was given"
    elif ! (PATH="$ORIG_PATH"; have claude); then
        skip_init="Claude Code (claude) is not installed"
        say ""
        say "Claude Code is not installed. Install it, run 'claude' once and log in:"
        say "  curl -fsSL https://claude.ai/install.sh | bash"
    elif [ "$HAVE_TTY" != 1 ]; then
        skip_init="there is no terminal to ask questions on"
    fi

    if [ -z "$skip_init" ]; then
        say ""
        init_args="init"
        if [ "$ASSUME_YES" = 1 ]; then
            init_args="init --yes"
            say "Running 'sampan init --yes' (every question takes its default)..."
        else
            say "Running 'sampan init' (it asks a few questions)..."
        fi
        # The original PATH plus the absolute binary: init's own PATH hint then fires when BIN_DIR is not on the user's PATH.
        # $init_args is unquoted on purpose (two words at most). A failing init must not abort the installer under set -e.
        init_rc=0
        # shellcheck disable=SC2086
        PATH="$ORIG_PATH" "$BIN_DIR/sampan" $init_args <"$TTY" || init_rc=$?
        if [ "$init_rc" != 0 ]; then
            say "sampan init did not finish (exit $init_rc). Run 'sampan init' yourself in a terminal."
        fi
    else
        say ""
        say "Skipped 'sampan init': $skip_init. Run 'sampan init' yourself when ready."
    fi

    source_hint
    path_hint
    say ""
    "$BIN_DIR/sampan" --version
}

main "$@"
