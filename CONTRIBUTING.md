# Contributing

Issues and pull requests are welcome. Write in English or Traditional Chinese (zh-TW), whichever you prefer.

## Ground rules

- **Standard library only.** sampan has no runtime dependencies and needs Python 3.11 or newer. Do not add one.
  (Linters and similar tools for development or CI are fine.)
- User-facing text is Traditional Chinese (zh-TW); code, comments and docstrings are English. The exception is `install.sh`, which strangers run: its messages are short English.
- Keep the safety rules in `ARCHITECTURE.md`: one agent per session, resume never starts a new conversation, no keys
  the user did not choose (except the exact-path trust prompt of `sampan move`), `save` never restores, no automatic
  registry row deletion.

## Running the tests

```
uv run python -m unittest discover -s tests -t .
```

**Tests must never touch a real tmux server, `claude`, `codex`, `launchctl` or `uv`.** `tests/guard.py` blocks them
(and `tests/test_isolation.py` checks it); use `FakeRunner` from `tests/fakes.py` and temporary directories. Anything that
needs a real tmux must use a private socket (`tmux -L <name>`) and be run by hand, never in the suite.

`tests/__init__.py` points every temp directory (also `TMPDIR` for child processes) at one root per run and removes it
at exit; use `tests.SHORT_TMP` (under `/tmp`) where a unix socket path must stay short. A run that leaves a test's
temp folder in the system temp dir or `/tmp` fails at exit.

## The message store and the 0.17 migration

Dispatches live in `state_dir/dispatches.db` (`store.py` opens it; `dispatch.py` is the API the rest of the code uses).
A plain open never creates the database (only `store.connect(create=True)`, which the migration uses), so a test that
forgets to set one up fails loudly instead of starting with an empty store. All writes happen under `dispatches.lock`;
to make two threads in one test contend like two processes, give each its own lock file descriptor (flock belongs to
an open file description). Tests for the migration (`tests/test_migrate_017.py`) start from a 0.16-format
`dispatches.json` and cover the backup, the `upgrade` then `revert` round trip, and a run cut short at each journal
step that a second run finishes. The `-wal` and `-shm` files belong to the database, so compare or copy it only after
the connection is closed. The doorbell, inbox and `--allow-inbox` code is tested like everything else: `FakeRunner(strict=True)`
and temporary directories, never the real tmux or a real `settings.json`.

## Testing on Linux

```
scripts/linux-smoke/run.sh [git-ref]
```

Needs Docker. It builds images from a `git archive` of the ref (default `HEAD`, so commit first; nothing on your machine is mounted)
and runs, inside containers named `zz-sampan-linux-*`: the unit tests on Python 3.11, 3.12 and 3.13, and once more on 3.13 where `/run/systemd/system` and a (fake) `systemctl` exist, answering failure and success, because a CI runner has a real one and a laptop or bare container has none: a test that reaches the systemd check must pin its answer (`tests.helpers.no_systemd`); the live smoke
(`smoke.sh`: a real tmux with fake `claude`/`codex` in `scripts/linux-smoke/fake-bin/`: init, new, save, stop, restore, ui, and the two hub drills `scripts/hub-drill/*.sh --self-test`, which also run as unit tests in `tests/test_drill_scripts.py`);
and the installer test (`install-test.sh` on a bare Ubuntu 24.04 where `/bin/sh` is dash: `install.sh` has to bring uv, tmux,
ps, lsof and git itself, plus shellcheck and the "claude missing" / rerun / no-terminal cases). The GitHub repo may be private,
so the installer test points `SAMPAN_INSTALL_SPEC` at the local copy and runs `sampan init --yes` (defaults) with a file standing in for the terminal through
`SAMPAN_INSTALL_TTY`; because the copy has no `.git`, sampan reports version `0.0.0+unknown` there.

Never run `smoke.sh` or `install-test.sh` directly: they refuse outside a container, because they start tmux servers and install packages.
CI (`.github/workflows/test.yml`) runs the unit tests on Ubuntu and macOS (Python 3.11-3.13) and ruff; the Docker scenarios are run by hand.

## The scrub test

`tests/test_scrub.py` scans every tracked file for a list of private words (kept as hashes) so that internal names do
not leak into the repository. As a contributor you can ignore it unless it fails; if it does, rename the offending
string in your change to something neutral (`alice`, `proj-a`, `/Users/u`).

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`, `refactor:`, `test:`,
`chore:`, with an optional scope (`fix(ui): ...`). Keep each commit passing the full suite. Add a line to
`CHANGELOG.md` under "Unreleased" for user-visible changes.
