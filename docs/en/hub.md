# The hub: messages between your own machines (0.26)

sampan manages the sessions of one machine. The hub lets a session on **another machine of yours** receive messages and answer them, used the same way: `sampan send laptop/proj-a "…"`, or an agent's MCP `send` and `dispatch_result`.

The hub is a relay: every machine connects to it (HTTPS long polling), so no machine opens an inbound port. **The first phase is only for one person's machines**; other people's messages are not supported yet.

> The hub sees message text in the clear (it is a relay, not end-to-end encrypted), keeps it 14 days after delivery, and expires what was never taken after 7 days. Only each machine's `dispatches.db` has the full history.

## Parts

- **`sampan connect`** (one daemon per machine): standard library only, every request carries `User-Agent: sampan-connect/<version>`, never follows a redirect (it says so when a proxy's login page blocks it).
- **`sampan hub serve`** (on one host only): the separate package `sampan[hub]` (checking tokens needs PyJWT and cryptography); it listens on `127.0.0.1` only, so put a tunnel or reverse proxy in front.
- Authentication: your OIDC identity provider. One OAuth client per machine (client credentials); the hub accepts RS256 tokens only and checks issuer, audience (the array must **contain** it), `azp` and `exp` (and `nbf` when the token has one; many identity providers do not send it); 15 minutes is a good token lifetime.
- Messages carry an **HMAC-SHA256 signature**: all your machines share one "owner key" that you put on each of them **by hand**, never through the hub. So even a hub that has been taken over cannot make a message look as if it came from another of your machines (it can still read, drop or delay messages).

## Setup

**Every machine:**
1. On the first one: `sampan connect keygen`. It creates `~/.config/sampan/hub/owner.key` (mode 600) and prints one line; put that line in the same place on your other machines your own way (not in a chat, a memory or the hub), mode 600.
2. Create `~/.config/sampan/hub/credentials.toml` (mode 600, or sampan refuses it):
   ```toml
   hub_url = "https://hub.example.com"
   token_url = "https://idp.example.com/realms/work/protocol/openid-connect/token"
   client_id = "sampan-laptop"
   client_secret = "…"
   # optional: this machine's service token when a Cloudflare Access sits in front
   access_client_id = "…"
   access_client_secret = "…"
   ```
   Keep the credentials out of environment variables and launchd plists.
3. `sampan hub publish <session> [--as alias]`: **no session is visible to other machines by default**; publish explicitly.
4. `sampan connect` (in the foreground; for a daemon use launchd or systemd). `sampan connect status` shows this machine's state and what is missing.

**The hub host:**
- Run the hub as its own OS user (directory 0700), not as the user your agents run as, and keep the hub's directory out of Time Machine, syncing and other backups.
- `sampan hub serve --listen 127.0.0.1:8787 --issuer <issuer> --audience <audience> --jwks-url <jwks> --client sampan-laptop --client sampan-desktop`: **`--client` lists the OAuth clients allowed to connect (one per machine, repeatable)**, so other clients of the same identity provider and audience cannot register machines here. `--dev` is for development only and takes test tokens; **behind a proxy or tunnel it refuses to serve** (it answers 401 to any request carrying `X-Forwarded-For`, `CF-Connecting-IP` and the like).
- A new machine is **pending** the first time it connects and sends and receives nothing. Its `sampan connect` prints a verification code; on the hub host `sampan hub machines` shows the same code, and only when they match do you `sampan hub approve <name> --code <code>` (`--code` is required; without it nothing is approved).
- Revoke: `sampan hub revoke <name>` takes effect within a second while the hub runs (it does not wait for the token to run out) and drops what waits for that machine; also disable its OAuth client and service token. `sampan hub audit` shows the audit trail (never message text).

## Use

- `sampan send laptop/proj-a "…"`: "machine/session"; the machine name is the one `sampan machine` shows (the hub requires it to be unique; change it with `sampan machine --name`); a session can be named by its published alias. An agent writes the same in MCP `send`; every message goes through the existing approval gate.
- `sampan hub peers`: the other machines with the sessions they publish and busy or idle. MCP `list_sessions` with `remote: true` shows them too.
- `dispatch_result` gets a `remote` block: `outbox` (not at the hub yet; it stays there while the hub is unreachable) → `at-hub` → `taken` (the other machine has it) → `sent` (pasted into the session) → `replied`; failures say why: refused by the other machine, refused by the hub, or expired because the other machine never came online.
- At the other end the message enters the session like a local one (doorbell, `inbox_take`, `reply`), with "machine/session" as the sender.
- Not supported yet: `restore`, `profile` and `raw` for a remote target, `resend` of a remote dispatch (send a new one), and a remote target in `send_batch` (use `send` one by one).

## Delivery guarantees and limits

- **At least once**: an envelope has a unique id; one the hub has not accepted stays in the outbox and is retried (backoff with jitter, at most every 5 minutes); the hub answers a repeat of an id with the same answer; the receiver tells repeats apart by id, so nothing runs twice.
- Expiry: what nobody took expires after 7 days (the text is deleted at once); after it was taken the text stays 14 more days; the metadata (who sent what to whom, when, how big) stays 90 days.
- Limits: 8,000 characters per message, 200 messages or 1 MB per mailbox by default, a daily limit per sender; going over gives a readable reason. At most 20 machines wait for approval at once.
- Text rules: a message cannot contain control characters (only newline and tab pass: ESC, `\r`, zero-width and bidi characters, U+2028/2029 are all refused; CRLF is turned into a newline first), because an ESC can end a bracketed paste early so the rest is typed as keys. The sender, the hub and the receiver each check. `expires` may be at most 7 days after `created`.
- The hub server gives a client 15 seconds in total to send its request (line, headers, body), so a client that drips one byte at a time is cut off too (the time a long poll waits for mail does not count), and serves at most 64 connections at once (503 beyond that). Machine names and the sender's session name cannot contain control characters, zero-width characters or newlines either (they go on the first line of what is pasted into a session).
- Versions: a client that is too old is refused with a request to update; the signature cannot be downgraded (a hub that says "no signing needed" is ignored).
- Clocks: `doctor` warns at a 5 minute difference; past 15 minutes messages are refused.
- There is no read receipt: only `replied` means the other agent answered.

## Running it day to day (0.29)

**Keep `sampan connect` running**: `sampan connect install` first prints the file it will write, its content and the commands it will run, and asks at the terminal (`--print` only prints; `--yes` skips the question). macOS gets `~/Library/LaunchAgents/…sampan-connect.plist`; Linux (WSL with systemd on included) gets `~/.config/systemd/user/sampan-connect.service`; without systemd it says why and writes nothing. The file holds the program path, `PATH` and `LANG` and the two variables that point at this sampan's config and state: **no credential**. The log files `connect.out.log` and `connect.err.log` are created first (mode 600). `sampan connect uninstall` removes only the service file, not the credentials, the owner key, the database or the logs. A LaunchAgent runs once you are logged in; on Linux, running after logout needs `loginctl enable-linger` (sampan does not do it for you). An agent cannot install it for you (refused while `[mcp] confirm` is on; that is a guard against accidents, not a security boundary: there is nothing in the file worth stealing, and `sampan doctor` shows a file this sampan did not write).

**Checks**: `sampan doctor` and `sampan connect status` (these lines appear only on a machine that uses a hub) check: the mode of the credentials, the owner key, `remote.db` and the logs (files 600, folders 700), Time Machine exclusion and cloud-sync folders, whether `sampan connect` is running and whether the service is the one this sampan installed, what the hub says about this machine (pending / revoked / incompatible), "the hub has been out of reach for N minutes" (10 minutes warns, 60 fails), and how far the clock is from the hub's (5 minutes warns, 15 fails). **A check that cannot be made is never a pass**: it says "無法判斷" (cannot tell: unreadable or not applicable), "未偵測到" (not detected: the path gives no hint) or "未檢查" (not checked). On the hub host, as the hub's own user, run `sudo -u <hub user> sampan hub status --host`: folder and file modes and owner, database integrity, backup exclusion, the clock offsets the machines report (when most machines are off by more than 5 minutes the same way, the hub's own clock is suspect), machines waiting for approval or looking offline, stuck envelopes, the odd events of the last 24 hours, and that `/health` answers only `ok` and `proto` (give `--listen` the hub's address). Run by another user it says it cannot tell instead of passing.

**Audit**: the hub writes every event to the `audit` table and the same line to `audit.log` next to the database (mode 600, rotated past 5 MB; the table is the authority, the file a copy): machine registered, approved, revoked and registered again, quota, version refused (`hello-refused`), name taken (`name-taken`), failed token checks (`auth-failed`: only the first of each minute gets a line, the rest are counted in one "N more" line, because a failed check does not know who it was), a machine's poll replaced by another (`poll-superseded`: one line per machine per 10 minutes; two sources, or a reconnect). **No message text, token or secret**; text like a revoke `--reason` has credential patterns masked, control characters removed and is cut to 200 characters. `sampan hub audit [--since 2026-12-01] [--event machine-revoked] [--limit 100]`. The client's `actions.log` (label `hub`) holds **no message text either** (since 0.29, local dispatches too): a dispatch line has only its length and a short hash salted with a random per-machine value (`（12 字，#a1b2c3d4）`), enough to tell whether two lines are the same message.

**Revoking, registering again, offline**
- `sampan hub revoke <name> [--reason …]`: with the hub running, a waiting long poll ends within a second and every other request gets 403 at once (the token's lifetime is not involved); what waits for the machine and what it sent that nobody took is dropped, and the senders are told. Revoking twice does nothing more. A revoked machine's name and machine id become tombstones (`<name>~revoked~<hash>`, the original kept in the row's `note`), so the name can be used again; names and machine ids cannot contain `~`.
- **The same machine registers again**: ① `sampan hub revoke laptop`; ② at the identity provider, disable the old OAuth client and service token and make new ones; ③ add the new client to the allowed list; ④ put the new `credentials.toml` (mode 600) on that machine: **no restart of `sampan connect`**, it notices the file changed and reconnects; ⑤ it registers as pending with the same machine id and prints a new verification code; the hub's administrator compares it and runs `sampan hub approve laptop --code …` (the audit says `machine-reregistered`). **If the machine may have been stolen, revoking does not stop it from still holding the owner key**; change that key separately.
- A machine that has asked for **nothing for 2 minutes** looks offline: `sampan hub machines`, `sampan hub peers` (and MCP `list_sessions` with `remote`) show it; messages queue as before, 7 days at most. While the hub cannot be reached `dispatch_result` shows "waiting to be sent".
- A client that was revoked, is waiting for approval or is too old no longer asks the hub every 15 seconds: each state backs off on its own (pending 15→60 s, incompatible 5→30 min, revoked 10→60 min, ±20% jitter) and the log gets one line per change of state; a changed `credentials.toml` makes it try again at once.

**The allowed list, and a hub that stays up**: `sampan hub serve --clients-file <file>`: one OAuth client id per line (`#` starts a comment), the file must be mode 600, **a change takes effect without a restart**; when the file cannot be read the last good list stays (it never opens up). It can be combined with `--client`. `sampan hub install --print --user <hub user> [--clients-file …]` only prints a LaunchDaemon (nothing written, no root needed); putting it in `/Library/LaunchDaemons` and `launchctl bootstrap system …` is for someone with the rights. The admin commands (`approve`, `revoke`, `audit`, `status --host`) open the hub's database directly: run them as `sudo -u <hub user> sampan hub …`, and **do not give sudoers `NOPASSWD`**, or an agent under the same account can run them too.

**When something is down** (symptom → what to look at → recovery)
| What is down | Symptom | Recovery order |
|---|---|---|
| the hub program | `doctor` on each machine: "the hub has been out of reach for N minutes"; `dispatch_result` stays at "waiting to be sent"; `/health` does not answer | restart the hub (the service restarts itself); the messages are still in each client's outbox and go out afterwards, once each |
| the reverse proxy / tunnel | the same, but `/health` answers on the hub host itself | fix the proxy first, then look at the machines; leave the hub alone |
| the identity provider | clients cannot get a token, or get 401; a token already held lasts 15 minutes at most | bring the provider back; the hub keeps its cached keys for up to 24 hours |
| the hub host (power loss, reboot) | every machine is out of reach; FileVault needs someone to unlock | after unlocking the LaunchDaemon starts by itself; plan reboots with `fdesetup authrestart`; expired messages are not resent |
| this machine's `sampan connect` | `sampan doctor`: not running / service not loaded | `sampan connect install` to load it again, then read `connect.err.log` |
