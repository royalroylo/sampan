# The hub: messages between your own machines (0.26)

sampan manages the sessions of one machine. The hub lets a session on **another machine of yours** receive messages and answer them, used the same way: `sampan send laptop/proj-a "…"`, or an agent's MCP `send` and `dispatch_result`.

The hub is a relay: every machine connects to it (HTTPS long polling), so no machine opens an inbound port. **Messages only travel between one person's own machines**; one hub can serve several people, who cannot see or reach each other. The one exception is [channels](#channels-messaging-another-persons-agent-033) (0.33), which work only after each person joins a session.

> The hub sees message text in the clear (it is a relay, not end-to-end encrypted), keeps it 14 days after delivery, and expires what was never taken after 7 days. Only each machine's `dispatches.db` has the full history.

## Parts

- **`sampan connect`** (one daemon per machine): standard library only, every request carries `User-Agent: sampan-connect/<version>`, never follows a redirect (it says so when a proxy's login page blocks it).
- **`sampan hub serve`** (on one host only): the separate package `sampan[hub]` (checking tokens needs PyJWT and cryptography); it listens on `127.0.0.1` only, so put a tunnel or reverse proxy in front.
- Authentication: your OIDC identity provider. Each person signs in with their own account (device flow); the old way is one OAuth client per machine (client credentials). The hub accepts RS256 tokens only and checks issuer, audience (the array must **contain** it), `azp` and `exp` (and `nbf` when the token has one; many identity providers do not send it); 15 minutes is a good token lifetime.
- Messages carry an **HMAC-SHA256 signature**: all your machines share one "owner key" that you put on each of them **by hand**, never through the hub. So even a hub that has been taken over cannot make a message look as if it came from another of your machines (it can still read, drop or delay messages).

## Setup

**Every machine:**
1. On the first one: `sampan connect keygen`. It creates `~/.config/sampan/hub/owner.key` (mode 600, with a `# created=date` line above the key) and prints one line; put that line in the same place on your other machines your own way (not in a chat, a memory or the hub), mode 600.
2. Sign in. The administrator gives you one line (**take it only from a channel you already use with them**: in person, a video call, your usual direct messages; never from a web page, a stranger or a forwarded link):
   ```
   sampan connect configure --hub https://hub.example.com --issuer https://idp.example.com --client-id sampan-device
   sampan connect login
   ```
   - `configure` does not use the network; it records the three values and asks you to confirm the hub's domain.
   - `login` opens a browser (over SSH or without a display it prints the address and code instead); `--open` / `--no-open` force it. Enter a code only when **you have just run** this command.
   - The first time it shows the hub's usage notice; type `I agree` (or `同意`) to register. No flag can agree for you.
   - **If you do not agree, or there is no interactive terminal** (exit code **3** since 0.34.3, not 2): **you are signed in** (`login.toml` is saved), but the machine is not registered and the daemon waits for consent. To use it, run `sampan connect consent` in a terminal; if you do not want it, `sampan connect logout`. `sampan doctor` lists this state as a failure and points at `sampan connect consent`.
   - **Logging out and in again as the same account**: at logout sampan keeps, on this machine, which notice version that account agreed to (`consent-kept.toml`, mode 600); signing in again as the same account (compared by hub and account id) needs no new "I agree" and the hub records no `consent-mismatch`. Another account, another hub or a new notice version asks as usual, and the kept record is deleted once used or when it does not apply. **Limit**: a machine still waiting for approval with no notice version kept locally (for example one logged out by 0.34.2 or earlier) still adds one harmless `consent-mismatch` line to the audit when `sampan connect consent` runs.
   - **Logout warning (0.34.3)**: `sampan connect logout` reminds you that the same person's other machines may also have to sign in again. The cause is still being investigated (a later version will deal with it); treat it as possible.
   - A machine without a browser (WSL, SSH): paste the address into a browser on any machine; add `--no-open` next time.
   - At the end it prints one line with the hub domain, the machine name and the machine verification code. **Send that line to the administrator as text**; if the domain is not the one they told you, stop.
   - A new notice version: the daemon waits for you to run `sampan connect consent`. An expired or disabled sign-in: `sampan connect login`. To sign out: `sampan connect logout`.
   - The files are in `~/.config/sampan/hub/` (mode 600): `idp.toml`, `login.toml` (the refresh token), `machine.secret` (this machine's secret, made once, never copy it).
   - While signed in, changing the hub or identity provider needs `logout` first.
3. `sampan hub publish <session> [--as alias]`: **no session is visible to other machines by default**; publish explicitly.
4. `sampan connect` (in the foreground; for a daemon use launchd or systemd). `sampan connect status` shows this machine's state and what is missing.

**The old way (machine credentials, to be removed in a later version)**: no sign-in, one OAuth client per machine. Only for the administrator's own machines (no usage notice to agree to). A machine cannot have both `credentials.toml` and `login.toml`. Do this instead of step 2:

- Create `~/.config/sampan/hub/credentials.toml` (mode 600, or sampan refuses it):
   ```toml
   hub_url = "https://hub.example.com"
   token_url = "https://idp.example.com/oauth2/token"
   client_id = "sampan-laptop"
   client_secret = "…"
   # optional: this machine's service token when an access gateway sits in front (sent to the hub only, never to the identity provider's token endpoint)
   access_client_id = "…"
   access_client_secret = "…"
   # optional: expiry dates (YYYY-MM-DD). sampan cannot know when an outside secret expires; doctor reminds you only for dates you fill in
   client_secret_expires = "2027-06-30"
   access_secret_expires = "2027-06-30"
   ```
   Keep the credentials out of environment variables and launchd plists.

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

**Machine-readable output and what is printed (0.31.2)**: `sampan hub machines --json` and `sampan hub audit --json` (with `--since`/`--event`/`--limit` for audit) print **one line of JSON** (ASCII only, fixed fields in a fixed order; an error such as a missing database stays text with exit code 2). `machines`, one object per machine (fields in this order since 0.32): `ref`, `owner`, `name`, `kind` (`client` or `person`), `state`, `sub` (machine-credential machines only), `tombstone` (only for a revoked machine: the internal name it was changed to at revocation, which tells an old machine from a new one with the same name; null otherwise), `first_seen`, `last_seen`, `version`, `proto_min`, `proto_max`, `online` (true/false for an active machine, null otherwise), `code` (only for a pending machine: the verification code the human output already lists; null otherwise); no token, client id or machine id. `audit`, oldest first: `at`, `actor` (the OAuth client id that logged in, as in the human output), `action`, `subject`, `detail`. The human output is unchanged, except that strings the hub stored (names, versions, an event's detail, the texts of `hub status --host`) are shown with control characters, newlines, every space other than the plain one (ideographic, no-break), bidi controls, common blank letters (U+3164, U+2800) and variation selectors as `\uXXXX` (a backslash itself is shown doubled, so a `\u` you see is always an escape): they cannot move the terminal's cursor or make one line look like two. Names and verification codes the hub hands over are treated the same in `hub peers`, `connect status` and `doctor`. Not every Unicode character that looks blank can be caught, so compare names before you approve. The escaped form cannot be pasted back into `approve`/`revoke`: type the real character. The `version` a machine reports is kept only if it looks like a version (letters, digits and `. _ + ~ -`, 64 characters at most); anything else is stored as empty (shown as `-`). Names of machines, people and sessions cannot contain a space other than the plain one (`a<ideographic space>b` is refused); a machine registered before 0.31.2 with such a name keeps working (hello, being addressed, sending and receiving are all unchanged) and is shown as `\u3000`; once it has a valid name, `sampan connect` renames it on the next hello, no new registration needed. `sampan machine --name` now refuses such names too. A session's name (`from_session`) is not affected and may still contain any space.

**Revoking, registering again, offline**
- `sampan hub revoke <name> [--reason …]`: with the hub running, a waiting long poll ends within a second and every other request gets 403 at once (the token's lifetime is not involved); what waits for the machine and what it sent that nobody took is dropped, and the senders are told. Revoking twice does nothing more. A revoked machine's name and machine id become tombstones (`<name>~revoked~<hash>`, the original kept in the row's `note`), so the name can be used again; names and machine ids cannot contain `~`.
- **The same machine registers again**: ① `sampan hub revoke laptop`; ② at the identity provider, disable the old OAuth client and service token and make new ones; ③ add the new client to the allowed list; ④ put the new `credentials.toml` (mode 600) on that machine: **no restart of `sampan connect`**, it notices the file changed and reconnects; ⑤ it registers as pending with the same machine id and prints a new verification code; the hub's administrator compares it and runs `sampan hub approve laptop --code …` (the audit says `machine-reregistered`). **If the machine may have been stolen, revoking does not stop it from still holding the owner key**; change that key separately.
- A machine that has asked for **nothing for 2 minutes** looks offline: `sampan hub machines`, `sampan hub peers` (and MCP `list_sessions` with `remote`) show it; messages queue as before, 7 days at most. While the hub cannot be reached `dispatch_result` shows "waiting to be sent".
- A client that was revoked, is waiting for approval or is too old no longer asks the hub every 15 seconds: each state backs off on its own (pending 15→60 s, incompatible 5→30 min, revoked 10→60 min, ±20% jitter) and the log gets one line per change of state; a changed `credentials.toml` makes it try again at once.

**The allowed list, and a hub that stays up**: `sampan hub serve --clients-file <file>`: one OAuth client id per line (`#` starts a comment), the file must be mode 600, **a change takes effect without a restart**; when the file cannot be read the last good list stays (it never opens up). It can be combined with `--client`. `sampan hub install --print --user <hub user> [--clients-file …]` only prints a LaunchDaemon (nothing written, no root needed); putting it in `/Library/LaunchDaemons` and `launchctl bootstrap system …` is for someone with the rights. The admin commands (`approve`, `revoke`, `audit`, `status --host`) open the hub's database directly: run them as the hub user with a clean environment and the full path of the program:

```sh
sudo -u <hub user> env -i HOME=<hub home> PATH=/usr/bin:/bin <hub home>/.local/bin/sampan hub approve <name> --code <verification code>
```

`approve` always needs `--code` (the code that machine's `sampan connect` printed; approve only when it matches what `hub machines` lists). **Do not give sudoers `NOPASSWD`**, or an agent under the same account can run them too.

**A general warning (when the package manager on the hub host belongs to the user the agents run as)**: if Homebrew or another package manager on the hub host is owned by the agents' user, that user can replace programs the hub runs. When installing the hub: use a uv owned by root (not one the agents' user owns), set `UV_PYTHON_PREFERENCE=only-managed`, keep `PATH` to system directories (`/usr/bin:/bin:/usr/sbin:/sbin`), and check that the commit SHA of the tag you install is the one shown on the release page. The plist `sampan hub install --print` prints also has only system directories in `PATH`.

**When something is down** (symptom → what to look at → recovery)
| What is down | Symptom | Recovery order |
|---|---|---|
| the hub program | `doctor` on each machine: "the hub has been out of reach for N minutes"; `dispatch_result` stays at "waiting to be sent"; `/health` does not answer | restart the hub (the service restarts itself); the messages are still in each client's outbox and go out afterwards, once each |
| the reverse proxy / tunnel | the same, but `/health` answers on the hub host itself | fix the proxy first, then look at the machines; leave the hub alone |
| the identity provider | clients cannot get a token, or get 401; a token already held lasts 15 minutes at most | bring the provider back; the hub keeps its cached keys for up to 24 hours |
| the hub host (power loss, reboot) | every machine is out of reach; FileVault needs someone to unlock | after unlocking the LaunchDaemon starts by itself; plan reboots with `fdesetup authrestart`; expired messages are not resent |
| this machine's `sampan connect` | `sampan doctor`: not running / service not loaded | `sampan connect install` to load it again, then read `connect.err.log` |

## Key rotation and drills (0.30)

Two kinds of "key" are different: the **owner key** (the HMAC key that signs envelopes; the hub never sees it) is something sampan can rotate itself; the **OAuth client secret and the Access service token** live at the identity provider and the reverse proxy, and sampan can neither change them nor should, it only reminds you.

**The owner key file**: one `kid:key` per line, `#` starts a comment; a `# created=YYYY-MM-DD` line right above a key is its creation date (an older file without one has an unknown age, and `doctor` only asks you to add the date). **Which key this machine signs with** is kept in `remote.db`, not in the file (so copying the file between machines never changes a machine's choice); until one is chosen it is `k1`, or the first in sort order when there is no `k1`. Every key in the file is accepted when verifying.

**Commands** (you run them yourself; while `[mcp] confirm` is on an agent is refused, which guards against accidents and is not a security boundary):
- `sampan connect keygen --rotate`: adds the next key (`k2`…) to the existing file and **does not change what this machine signs with**; it prints the two lines to copy to your other machines (the date and the key). That is the only place the key appears in clear text, and it is written to no log.
- `sampan connect keys`: lists each kid with its creation date and age, which one signs, and when this machine last signed and last verified with it (times only, never keys).
- `sampan connect keys use <kid>`: this machine signs with that key from now on (it asks whether all your other machines have it; with no terminal add `--yes`). A running `sampan connect` switches on its next pass, no restart.
- `sampan connect keys retire <kid>`: removes it from the file. It refuses the key that signs, the last key, and a key **whose signed envelopes were verified here in the last 16 days** (16 days is the longest an envelope can be in flight); `--force` only when you are sure.

**The order**
1. On one machine run `sampan connect keygen --rotate` to get `k2`.
2. Add those two lines to every machine's `owner.key` your own way (not through the hub, not in a chat or a memory), mode 600. **Now every machine accepts both keys and still signs with `k1`**, so nothing is dropped; a running `sampan connect` rereads the file when it changes.
3. On every machine: `sampan connect keys use k2`.
4. After 16 days (the old envelopes have expired; `retire` refuses within 16 days of this machine switching its signing key, and while it verified an envelope signed with `k1` in the last 16 days), and **once you are sure every machine has done `use k2`**, on every machine: `sampan connect keys retire k1` (sampan cannot see another machine's state, so that check is yours; a machine that was offline for more than 16 days should come online and take its mail first).

**If `use k2` comes too early** (the other machine does not have `k2` yet): it drops those envelopes and answers with the reason **`unknown-kid`**; the sender's `dispatch_result` shows "對方機器拒收：unknown-kid" and the client log has "拒收信封 …：unknown-kid", which means the other side does not have the new key yet. Add `k2` there and what is sent afterwards goes through; the ones already dropped have to be sent again.

**A key that may have been stolen (emergency rotation)**: run `keygen --rotate` on a clean machine, put it on every **trusted** machine, `keys use k2` on each, then retire at once: `keys retire k1 --force` (envelopes still in flight are dropped, and that is accepted). Also `sampan hub revoke` the stolen machine.

**Reminders**: `doctor` warns when an owner key is 150 days old and calls it an error at 180 (a reminder only, nothing is blocked); the `client_secret_expires` and `access_secret_expires` dates in `credentials.toml` warn within 30 days and are errors once past. A date you did not fill in is not checked: sampan does not guess. Only dates are printed, never a secret.

**The drill scripts** (`scripts/hub-drill/`, sh and the standard library only):
- `revoke.sh --self-test`, `rotate.sh --self-test`: start a throwaway hub (`--dev`), a fake token endpoint and two machines in a temp folder and walk the whole revoke / re-register or rotation (including the mistake of `use` too early); exit 0 means it passed; they touch no real config, registry, tmux or service.
- `revoke.sh --real <machine name>`, `rotate.sh --real`: for a machine pair made for drills. You do the steps on the hub host and at the identity provider; the script only runs read-only checks before and after (the hello result and how long it took, `connect status`, `connect keys`) and reminds you which audit events to look at on the hub host.

## Hardening and what the deployer chooses (0.31)

**A hub host does not need `sampan init`** (since 0.31.1): the hub's own OS user can run `hub serve`, `install --print`, `status --host`, `machines`, `approve`, `revoke` and `audit` without `~/.config/sampan/config.toml`; every other command still needs one. A config file that exists but is broken is still reported.

sampan speaks standard OAuth / OIDC and does not decide what sits in front of it. Below: what the hub does by itself, then what you, who deploy it, choose.

**What the hub does**
- **Before login, every kind of wrong is the same 401**: no token, a bad token, the wrong user agent, a `--dev` hub behind a proxy, no keys to check with, a token with no `azp`, a path that does not exist: the body and the headers are identical and say nothing about why; the reason (a short code) goes to the hub's log only. After login: a path this hub serves, used with a method it does not support (a GET to `/v1/send`), is a JSON 405, and a path that does not exist is a 404. Paths are matched **exactly**: no `..`, no `%2e%2e`, no percent-decoding; a full-URL target (`GET http://…`) is not taken for a path. The `Server` header says only `hub`: no product name, version or Python version. The hub does not interpret `..` or `%2e%2e` in a path: a path it does not serve is not handled at all. Every HTTP method (HEAD, OPTIONS…) gets that 401; a malformed request (a request line that does not parse, a header that is too long) and an unsupported method (TRACE…) get a different status (400, 414, 431, 501…) but the same small JSON, not the standard library's error page (which names Python and echoes what was sent).
- **Access tokens only**: a `typ` in the payload, when there is one, must be `Bearer` (any case), which turns away ID and refresh tokens signed by the same provider; a `typ` in the header, when there is one, must be `JWT` or `at+jwt` (`application/at+jwt` counts too); a provider that sets no `typ` passes as before.
- **The log does not copy what strangers send**: a path is logged only when it is one this hub serves or the caller is signed in; any other path is logged as `-`; a logged path is cut to 100 characters, with control characters and non-ASCII written as `\xNN`, so it cannot forge a line. Headers, bodies and tokens are never logged. `--log-file <file>`: written to a file, 5 MB each, 3 old files kept, mode 600 (without it the log goes to standard output, for launchd or systemd to handle; the plist `hub install --print` prints uses `--log-file`).
- **A separate limit for connections nobody knows yet**: at most `--max-unauth` (default 16) connections that have not yet shown who they are, which must send their request line and headers within 5 seconds; a signed-in long poll is not counted, so a burst of junk cannot fill the places legitimate clients need (the total stays 64). The one turned away gets a 503. **This only keeps the threads from running out; it does not stop a sustained attack**: the hub serves one request per connection (HTTP/1.0), and behind a tunnel or reverse proxy every connection comes from 127.0.0.1, so the hub cannot tell sources apart; while someone keeps all 16 unknown places full, every new request gets a 503 (long polls already running are not affected, and the clients retry). So **a per-source rate limit in front is required, not only suggested** (see below). Counting failed logins has its own lock and cannot slow real requests; the audit still gets one line a minute and a count after it.
- **A token request carries only what OAuth needs**: `access_client_id` / `access_client_secret` in `credentials.toml` (an access gateway's service token, optional) go to the hub only, **never** to the identity provider's token endpoint. A token endpoint that itself sits behind a gateway needing that token is not supported by this version (put the token endpoint where it does not need it, or restrict its sources with ordinary network controls).
- **The hub does not ask the resolver for its own full name when it starts** (no more `getfqdn`), so a slow resolver cannot hold the start up.

**A Unix socket (optional)**: `sampan hub serve --listen unix:/absolute/path/hub.sock`; TCP on `127.0.0.1:port` still works. The point: while the hub is not running, another user on the same machine **cannot take a port** and pretend to be the hub; the socket's owner and mode are sampan's to set.
- Put the socket in the hub user's folder (the one with the database is the natural place, mode 700). The folder must be a real folder (not a symlink), owned by the user running the hub, not writable by group or others; otherwise the hub refuses to start. The path is at most 103 bytes (macOS's `sun_path` limit), has no spaces and is absolute.
- The socket's mode is 600 by default and is 600 from the moment it exists (the umask is set before binding, so there is never a looser moment; `--socket-mode` is at most 660, a wider one and the hub does not start). The reverse proxy or tunnel program should connect **as the same user**: the simplest setup. If it has to be another user: make a dedicated group, `--socket-mode 660`, folder 750, and the socket cannot live in a 700 home folder; 660 is the widest allowed (never others) and it is not recommended.
- Only one hub per path: the hub keeps a lock file next to the socket (`hub.sock.lock`, removed when it stops; one left behind by a crash does no harm, the next start just uses it) that keeps a second one out.
- At start: a **live** socket (something answers on it) makes the hub refuse to start, it never takes it over; a **dead** one left by a crash is removed and bound again; a regular file or a symlink at the path is refused and left alone. On stop only the socket this server made is removed.
- Connecting (generic): the tunnel ingress or the reverse proxy's upstream is `unix:/absolute/path/hub.sock` (for example nginx `proxy_pass http://unix:/absolute/path/hub.sock;`). If the proxy starts before the hub, requests get a 502 and recover on their own when the socket appears; no proxy restart. `sampan hub install --print --user <hub user> --socket [path]` prints a plist that runs the hub user's own sampan (`<home>/.local/bin/sampan`, `--program` changes it) and uses this address (no path = `hub.sock` in the hub's folder); `sampan hub status --host --listen unix:<path>` checks the socket's owner, mode and folder and asks `/health` through the socket.

**What you, the deployer, choose**
- **Whether `/health` is public**: `/health` needs no login and answers only `{"ok": true, "proto": 1}`. It helps monitoring and also tells a stranger a hub is there. To hide it, block `/health` at the reverse proxy or tunnel (the hub host itself can still reach it); to keep it, keep it, it is the only public path.
- **Whether to add a door in front**: the hub's checks are an OIDC token, an allow list and a person's approval; they do not depend on anything else in front. For one more layer: access control at the reverse proxy (source address, mTLS, a gateway's service token, which sampan sends to the hub for the clients, see above), or let only `/v1/*` and `/health` through.
- **Suggested rate limits** (at the proxy or WAF in front; the hub itself only caps connections): 60 to 120 requests a minute per source on `/v1/*`; one long poll at a time per machine (the hub also lets a new one replace the old); a temporary block for a source with more than 10 to 20 401s in a minute. Starting points: adjust to your number of machines. The client's polling pace (0.31.3): an idle machine polls every 10 seconds (6 a minute); for 60 seconds after a message goes out or comes in every 2 seconds, for the next 4 minutes every 5 seconds, then back to 10; in a steady conversation about 30 a minute per machine. Size the limits above with that (every send, ack and the hello each minute come on top; machines that share one source address count together).
- **A liveness probe and `auth-failed` alerts**: a probe that sends no token but the sampan User-Agent (say a monitor's `GET /v1/peers`) always gets a 401, and every one counts as an `auth-failed` (a probe without the sampan User-Agent also gets a 401 but does not count) (the audit writes the first of each minute, the rest are merged into `auth-failed-count`). If you alert on "many auth-failed", the threshold has to be above what the probe itself makes (as many a minute as it probes); or probe `/health` instead (above: it needs no login, GET and HEAD both work, and it does not count as `auth-failed`).
- **Log rotation**: with `--log-file` (5 MB × 3 files, mode 600) nothing else is needed; with standard output, let launchd, systemd or the system's log rotation handle it and make sure the file is mode 600. `audit.log` rotates by itself at 5 MB.
- **The identity provider and its token endpoint**: sampan is not tied to a product; standard OIDC (RS256, client credentials) is enough; the token endpoint needs no gateway header.

## Several people: sign-in, approval, isolation (0.32)

> The user's steps are under Setup above.

**Turning it on**: give `sampan hub serve` four more flags (it refuses to start with only some; none of them means people cannot sign in and machine credentials work as before; the per-owner limits still apply, see "Upgrading to 0.32"): `--device-client <id>` (the OAuth client people sign in through with the device flow), `--roles-claim <path>` (where the roles are in the token, `.` for nesting), `--require-role <name>`, `--public-url <the hub's public URL>`. For example `--device-client sampan-device --roles-claim roles --require-role sampan-user --public-url https://hub.example.com`. A person's access token may live at most 900 seconds (`exp - iat`). The client allow-list may not contain the device client's id or anything starting with `person:`. **`--public-url` is required, and has to be the same origin people give to `sampan connect configure --hub`**: the machine verification codes are computed from it, so with another origin they never match.

**The administrator can read every message**: the hub stores envelope text in plain text (14 days after delivery, 7 days if undelivered), including messages between one person's own devices.

**Usage notice**: a person has to agree to it, and cannot be approved without that record. `--notice-file <file>` with `--notice-version <label>` (without them: a built-in generic text). The file is UTF-8, at most 8 KiB, with no tab, full-width space, backslash or control character. Only a new label is a new version, and then everyone has to agree again (their envelopes queue meanwhile and expire after 7 days, so tell them first); fix a typo with the one-off `--notice-edit`. If the file cannot be used, the hub still starts, keeps the previous version and warns in `hub status --host`; it never falls back to the built-in text. **Without `--notice-file`, what people agree to is the built-in generic text**, which says nothing about your own terms; switching to your own notice later needs a new label, and everyone has to agree again.

**Approving** (the person first, then the machine):

```
sampan hub people                          # #ref, state, person code, consent record
sampan hub people approve #3 --code <person code> --handle alice [--and-first-machine #4 --machine-code <code>]
sampan hub approve #4 --code <the code the user sent>
sampan hub people revoke alice             # the person and every machine, within a second; disable them at the identity provider too
```

- Get the person code through a channel tied to that person (in person, a video call).
- The machine code is computed on the user's side: have them send "domain + 16 characters" as text, and read the whole domain. **The hub does not list it**; if it does not match, do not approve.
- `--join-owner <owner> --confirm-join`: join an existing owner; the newcomer sees all of its machines and sessions.
- `hub machines --json` lists a machine client's `sub` (to compare with the audit after an upgrade), never a person's.
- Names are unique within an owner only. Refer to a machine by `#ref`, `owner/name`, or a name that only one machine has.
- Machines, sessions and message ids of different owners cannot see or reach each other.

**Limits**: per owner 8 machines, 4 times one machine's daily messages and bytes, 5 MB of mailboxes, 12 connections at once; 5 people waiting, 3 waiting machines each.

**A machine client's `sub`**: one that differs from the registered one is only audited (`sub-mismatch`); one that belongs to a person is refused (`sub-is-person`). At the identity provider, enable client credentials only for machine clients and turn every other flow off.

**Upgrading to 0.32**: stop the old hub before starting the new one. Only `hub serve` migrates the database to version 2, after a backup (`hub.db.bak-v1-<time>`); it refuses to start while an old hub has the database open. **Check your machine count before upgrading**: the existing machine-credential machines all belong to one owner (`self`), and 0.32's per-owner limits apply to them at once: 8 machines (active plus pending), 12 connections at a time, 2000 messages and 8 MB a day, 5 MB of mailbox in total. Machines that are already active keep working, but with more than 8 you can never register a new one (revoke first), and with more than 12 their polls and sends compete for connections. A hub with many machines should not upgrade yet; ask first. `sampan hub approve --owner <name>` only sets the owner while approving a pending machine. Between upgrading the package and restarting the hub, admin commands are read-only and only `revoke` can write. Once any person has registered, going back to an older version means restoring the backup: stop the hub first, move `hub.db-wal` and `hub.db-shm` away (left there they would be applied to the restored database), then put the backup back as `hub.db`.

**Recovery**: a lost machine secret, a changed hub URL, or a rebuilt identity provider (every `sub` changed): run `sampan hub revoke <#ref>` on the hub host. On that machine the running `sampan connect` then asks for the usage notice again: run `sampan connect consent` (it registers again with the same machine id), and the administrator approves it. If the hub URL changed, first `sampan connect logout`, then `sampan connect configure …` again, then `sampan connect login`; for a lost key or a missing `machine.secret`, the administrator revokes first, then `sampan connect login`.

### Connecting your own identity system

sampan uses plain OAuth / OIDC and no particular product. The identity provider needs:

1. **OIDC discovery** at `<issuer>/.well-known/openid-configuration`, with `issuer` exactly as registered and https endpoints.
2. **The device authorization grant (RFC 8628)** on a public client for people (no client secret), issuing refresh tokens.
3. **Access tokens that are RS256 JWTs** living at most 900 seconds, with `iat`, `exp`, `sub`; `aud` containing the hub's audience; `azp` equal to that device client's id; and a claim holding roles (a list of strings or a space-separated string) that contains the `--require-role` name. Give its path with `--roles-claim`.
4. If sign-ins should last long, pass the scope that takes (for example `offline_access`) with `configure --scope`.
5. For clients used as machine credentials, enable client credentials only and turn every other flow off.

### Stopping a person

First `sampan hub people revoke <name>` on the hub host (immediate), then **disable the account** or remove the role at the identity provider. Ending their browser session does not necessarily end long-lived tokens already issued.

## Channels: messaging another person's agent (0.33)

The isolation in the sections above is unchanged: machines of different people cannot see or reach each other. **A channel is the one exception**, and it takes an act on both sides: the administrator adds people to a channel, and each member joins one of their own sessions to it. Joined sessions can message each other and reply, **with no approval per message**.

Only people who sign in with an account (a machine-credential machine has no person behind it) and Claude Code sessions.

### Administrator (on the hub host)

```
sampan hub channel create team [--charter-file charter.txt]
sampan hub channel add team alice
sampan hub channel remove team alice
sampan hub channel pause team        # resume to undo
sampan hub channel list [--all]      # --all: archived ones too
sampan hub channel show team         # charter, creation time, members and the public names they joined (0.34.1)
sampan hub channel charter team --charter-file new-charter.txt [--no-reconsent]   # change the charter (0.34.1)
sampan hub channel archive team      # archive (0.34.1)
```

- Only approved people can be added. Channel names, member names and public session names take letters, digits, `.`, `_`, `-`, at most 32 characters. A channel name is never reused.
- The administrator **cannot** join a session for a member.
- Pause: new messages are refused, queued ones wait for the resume (or expire), and replies to delivered ones still go through. Removing a member, `people revoke` or revoking a machine drops the related queued messages and replies; messages already taken and not yet answered take no reply any more (also after being added again), and the sender is told they failed.

**Changing the charter, reading it, archiving (0.34.1)**

- `show` prints the current charter line by line (an empty one reads "(none)"), the creation time, whether it is paused or archived, and the members with the public names they joined. It only reads: it does not write to the database.
- `charter` replaces the charter with a new file, under the same rules as `create` (UTF-8, within 8 KiB, not empty). The same text as now changes nothing ("the charter is unchanged"). A paused channel can change it; an archived one cannot.
  - **By default every member must agree again, and that holds the moment the command finishes**: in one transaction the hub gives each member a new seat, clears every joined session of the channel, and voids every message of the channel that is queued, delivered or taken (answered or not). Members stay members, and no "member removed" line is written. The receiving machine is told the message was withdrawn, and the sender gets a failure receipt. Right after, the old sessions neither receive nor send; no machine has to sync first.
  - Members are not notified: **tell them to run `sampan channel join` again**. A join within about a minute of the change may still get the old data; wait a moment. A member machine that was off finds its old joins do not come back; the audit trail has one `channel-binding-ignored` line (reason `seat-changed`).
  - `--no-reconsent`: the text only (a typo, an added note). Seats, joined sessions and messages stay as they are, and members do not agree again.
  - The audit trail gets `channel-charter-changed` with a fingerprint of the old and new charter (the first 12 characters of a keyed hash made with the hub's secret), the lengths and whether agreement was asked again, **never the charter itself**.
- `archive` closes a channel when a project is over. In one transaction: every member is removed, joined sessions are cleared, queued and delivered-not-taken messages are dropped as a whole, and the channel is marked paused and archived. An archived channel takes no messages; `add`, `resume`, `pause`, `remove` and `charter` are refused; `list` leaves it out (`list --all` marks it "archived"); `show` still works. The name is **kept for good** and cannot be created again. Archiving twice is not an error. The mark lives in the hub database's existing meta table (`channel-archived:<name>`); the database version does not change.
- **Known limits (0.34.1)**: a reply or receipt that was already delivered is only voided, no withdrawal is sent for it. When a channel is archived, the failure receipts for the voided messages are queued for machines of people who are no longer members; their machines drop them. `--all` and `--no-reconsent` are accepted by the argument parser of the whole `hub` command, and refused with the usage line for any other sub-command.
- **Pause is not archive**: paused keeps the queued messages, which go on after a resume (or expire); archived drops them all and does not come back. A channel the administrator paused and then emptied of members is **not** archived: `resume` and `add` work as before.

**Questions**
- The charter is wrong; can the channel be deleted? No, only archived. Fix a wrong charter with `charter`; a typo only needs `--no-reconsent`.
- What must members do after a charter change? Run `sampan channel join channel session` again, read the new charter and agree. You have to tell them.
- Can an archived channel's name be used again? No. Use a new name for a new channel.
- Can an archive be undone? There is no command for it. Create a new channel and add people again.
- **Deploying and going back**: these commands need sampan 0.34.1 on the hub host; the hub database format is unchanged (still version 3). Back up `hub.db` first, as in the maintenance steps. If you go back to 0.34.0: the old version **does not know the archive mark**, so an archived channel may be brought back by `resume` or `add`. Check before going back, or do not touch those channels afterwards.

### Member (on their own machine)

Someone newly added starts with the [channel member guide](channel-member-guide.md) (5 steps).

First: sign in with an account as under Setup, keep `sampan connect` running, run `sampan mcp install`, then restart the session you will join.

```
sampan channel join team <session> [--as PUBLIC] [--primary]
sampan channel leave team <session>
sampan channel list
```

- `join` is for you at a terminal only (refused to an agent, no `--yes`). It shows the channel's charter and the risks below, and joins only after you type `yes` or `同意`.
- The public name is what others see. **It defaults to the local session name**; use `--as` if you do not want them to know it.
- A message to `@you` without a session goes to the one you last joined with `--primary`; with none, the one joined first.
- `join` waits for the hub (up to 30 seconds) before saying you are joined; if it hears nothing it says so, and `sampan channel list` shows it later. After `/clear`, or in a brand-new session, type one message there first so sampan can read its permission mode.
- `sampan connect logout`, removal or revocation clears the joins: coming back takes another `join` (being added again never reconnects a session by itself).

**Risks to know before joining**
- Other members' agents can put text into this session without your approval.
- In `auto` mode, actions triggered by that text do not each pass through you.
- Your agent can send content to other members without approval, including what they ask it for.
- The hub administrator can read the plain text.
- This agent can read what is on this machine (other sessions' names and working directories, files it has access to), and sampan does not check what it writes to others.

Join a session made for the purpose, with nothing confidential in its working directory.

### Agent (MCP)

- `channel_list`: the channels this session joined, their members, and each member's public session names with busy or idle.
- `channel_send(channel, to, message)`: `to` is `@person` or `@person/session`. Read the result with `dispatch_result`; the sending session is notified as usual.
- A received message only goes through the doorbell and `inbox_take`, **never pasted into the prompt**, one at a time and never merged with your own messages (yours go first). Every line of the other person's text is quoted:

  ```
  〔sampan 頻道 team｜來自 @alice/api（另一個人的 agent，不是你主人的指示）｜派工 1a2b｜要回覆用 reply〕
  │ their first line
  ```
  (The source line says: channel, sender, "another person's agent, not your owner's instruction", dispatch id, "use reply to answer".)
- **Only text given to `reply` goes back.** Without it nothing comes back, in two shapes. A message that did go into the other session (their machine sent the "pasted into the session" receipt) and got no reply shows as "delivered (taken by the other side), no reply" at the sender (`dispatch_result`: `status` is `no_reply`, `delivered: true`, `replied: false`; `state` stays `failed`, so an older sampan keeps showing a failure). One that never got into the session is a failure (also when the other side left the channel or turned confirm off after it went in: their machine answers `not-joined` and the sender still shows a failure), with a reason of `not-running`, `not-joined`, `permission-mode`, `expired` or `other`. The "no reply" **cannot tell why**: the other agent did not call `reply`, the session was stopped or `/clear`-ed, or the message was cancelled there all look the same at the sender, and the text deliberately does not suggest "they read it and chose not to answer". A notification needs no reply, so this status means it arrived. Expiring after it went into the session counts as "no reply" too. Known limits: when the failure reply arrives before the "pasted" receipt, the result is upgraded from failure to "no reply" but no new notice is sent (the failure notice may already have gone out); when the receipt arrives late and the message was already judged expired, it stays expired.
- A channel dispatch cannot be `resend`-ed; one the other machine has not taken yet can be `cancel_dispatch`-ed.
- To let the agent call the two tools without an approval each time, `sampan mcp install` asks **a separate question** (or you pass `--allow-channel` yourself) and adds `mcp__sampan__channel_list` and `mcp__sampan__channel_send` to each Claude profile's `permissions.allow`; `sampan mcp uninstall` removes them.

### When a message does not arrive

The receiving machine checks on arrival, at every doorbell and at `inbox_take` (`reply` only checks the join and membership, the permission mode and `[mcp] confirm`: a pause or a stale list does not stop the answer to a message already taken):

- The session never joined, has left, or is no longer a member: the message is dropped.
- Permissions are off (started with `--dangerously-skip-permissions` or `--permission-mode bypassPermissions`, or the last mode in the transcript is `bypassPermissions`), or the mode cannot be read: a new arrival is refused, a queued one waits. A mode switched while running shows only once the next prompt is written to the transcript.
- The session is not running: a new arrival is refused.
- No channel list from the hub in the last 2 minutes (`sampan connect` not running), the channel is paused, or `[mcp] confirm` is off (which turns channels off altogether): it waits.
- The sender is yourself: refused. Your own devices only use the signed path.

A waiting message never holds up your own messages, and expires after 48 hours.

### When the other machine is off, queues and the list cache

- **The other machine is off** (WSL closed, the computer restarted, `sampan connect` not running): since 0.34.3, when an agent uses `channel_send` to someone who **looks offline** (the status can be up to about 3 minutes old) the message is **not queued by default**: the result is `offline: …`, telling the sending agent to ask the user "send it as mail instead? They will get it when they are back (kept 48 hours at most)"; only if the user agrees does it send again with `when_offline="mail"`, and then the hub queues it for them, your `dispatch_result` shows "at the hub, not yet taken by the other machine", it waits at most **48 hours**, then fails as `expired`. **Limit**: this only stops the agent's default; it cannot stop an agent from choosing `when_offline="mail"` on its own, it relies on the agent following the tool's description and asking. When their status cannot be read the message is sent as usual and the result says so.
- **The other machine was revoked**: messages for it are dropped and the sender gets a failure receipt (not a queue).
- A local-channel message (`local_channel_send`) that the other session took and never answered shows to the sender as "delivered, no reply" (`no_reply`), not a failure; a stopped session or a changed agent is a failure. A 0.34.0 client shows the raw code for this state.
- The other machine is back but the joined session is not running: that message fails as `not-running`. If the session has been `restore`d, the waiting older messages go in as usual (still through the doorbell and `inbox_take`, every check again).
- The member list is a **local cache** (`sampan connect` fetches it from the hub; locally it counts as fresh for about **2 minutes**): someone just added or removed shows up at most two minutes late; when it is older than that (`sampan connect` not running), received channel messages are held.
- **Recommended permission mode**: use the default mode in a joined session; `auto` is fine; **permissions fully off is not** (see "When a message does not arrive").

### Reading the result of a channel dispatch: `reply` and `remote`, not `replies` / `deliveries`

With `dispatch_result` on a channel dispatch, **the other side's answer is in `reply`, and the channel and phase are in `remote`**. `replies`, `deliveries` and `last_ring` only record the **local delivery** (a session on this machine being rung, taking, answering in parts), so for a channel dispatch you sent they are empty. That is by design, not a fault.

### Limits and trust

- Rate: per person and channel 30 messages an hour and 100 per 24 hours; per channel 200 per 24 hours; 20 not yet taken from one person to another; per receiving machine a channel mailbox of 100 messages / 500 KB (counted apart from the mailbox between your own devices). Hitting one is audited.
- **Channel messages are not signed** (different people share no key): the receiver trusts the sender the hub names, so **a compromised hub can impersonate any member** and put text into a joined session. It still cannot reach a session that did not join, nor forge a message "from your own other machine".
- The protocol does not give the other person your machine id, machine name, account or working directory; nor your local session name unless you keep the default public name. What an agent writes into a message is not covered.
- Several Claude profiles of one system user share one sampan setup: the hub sees one device and one person.

### Upgrading to 0.33

1. **The hub first**: stop the old hub, upgrade, start it. `hub serve` migrates the database to version 3 after a backup (`hub.db.bak-v2-<time>`). Going back to 0.32 means restoring the backup (as under "Upgrading to 0.32").
2. **Then each machine**: after upgrading, **restart `sampan connect`**, close old `sampan` screens and restart the sessions you will join (an old MCP server does not handle channels and `join` refuses it). Old clients receive no channel messages.

## Waking a stopped session for a channel message (0.38)

A session that is normally stopped (a desk that answers members' questions, say) comes up when a channel message arrives and stops itself after a long idle spell, so it does not hold a place all day. **Only the machine the session is on needs 0.38**; the hub and other members' machines do not.

```bash
sampan wake on desk     # only you, at an ordinary terminal (an agent or no tty is refused)
sampan wake list        # who has it, owner, when it was switched on, last wake, why suspended (anyone may list)
sampan wake off desk
```

- **Who can have it**: a Claude session that is not retired; a running one must pass the channel permission check (permissions skipped altogether is refused). The switch lives in the state folder's `wake.json`, keyed by the registry id (rename, switch and move keep it; `forget` removes it), never in the registry; an older sampan does not read it, which is the same as every switch off. No MCP tool changes it; `list_sessions` has `wake` (`on`, `suspended`, `""`) on every row, and `sampan status` adds 「醒」 to the state.
- **When a message comes**: while it is stopped the hub sees it as **idle** (not offline), so members send as usual. The message is taken and `sampan connect` reattaches the session (the same reattach as `send --restore`, at most 2 at a time, shared with it); once it is up and idle its doorbell rings as for any channel message and the agent uses `inbox_take` and `reply`. The permission mode is checked again after the reattach: permissions plainly skipped fails that message with `permission-mode` and counts as a failed wake; a mode that cannot be read while it comes up may wait up to 120 seconds, after that it waits like any channel message. The first answer takes a minute or two longer.
- **When it cannot be woken** (the count is full — a wake always counts in block mode, whatever `count_mode` says — the memory light is red, or no tmux server is running): the message stays queued and **the sender gets no reply**; it is looked at again every 5 minutes until its 48 hours run out, and the owner's `[notify.<owner>]` command runs (at most every 30 minutes per session). **sampan never stops another session to make room.** The owner is the one in `[limits.owners]`, else `[tree] owner`, else the only `[notify.*]` there is; with none, only actions.log is written and `doctor` warns.
- **Repeated failures**: a start that fails, or a session that exits right after starting, is tried once more; if that fails too the message fails with `not-running` (the sender reads that the session is not running). Three failed wakes in a row **suspend** the switch (the owner is told once); it then behaves as if off until you run `sampan wake on` again.
- **Idle stop**: a session with the switch on that has been idle (its own light says idle, nothing it sent or received is unfinished, not in `[tree] never_stop`) for `[wake] idle_stop_min` minutes (default 120, at least 30; counted from the latest of its transcript time, its last wake and the moment `sampan wake on` was run, so switching it on for a session that has long been idle starts the clock then. Known limit: a person reattaching a session with the switch on by hand (`sampan restore`) is not a wake and its transcript is old, so it can be stopped within about 5 minutes after; the stop's last look holds the dispatches lock, not the `wake.json` lock, so a `wake on` during the ~90 seconds a stop already under way takes does not cancel that stop) is stopped by `sampan connect` the way `sampan stop <name>` stops it: `/exit`, the background-work question answered Stay, **never forced**. If it is held back it is looked at again next round (5 minutes); from 3 in a row the owner is told (at most every 30 minutes), and one that keeps being held back goes last so it does not keep others from their idle stop. Switching wake off leaves messages already queued for a stopped session waiting until their 48 hours run out (new ones are refused). Sessions without the switch are not touched.
- `sampan connect`'s own loop does no reattach and no stop; both run in a worker thread beside it, so pull and hello never wait. A machine with the switch on therefore needs `sampan connect` running all the time (`sampan connect install`).

### `sampan connect` reads a changed config by itself (0.38)

After `sampan profile add` or an edit of `config.toml`, `sampan connect` and every session's `sampan mcp serve` pick up the new `profiles`, `codex`, `notify`, `wake`, `limits` and `tree` (no `connect restart`); `connect` sends a hello right after. A file that cannot be read, is still being written, or has no profile at all keeps the old values and is tried again. The hub address, the account and the rest still need `sampan connect restart`. `sampan connect status` and `doctor` warn when connect has not taken a change for 2 minutes, or has failed to read it for 10.

### Upgrading to 0.38

Upgrade the machine the session is on: `sampan update`, then **`sampan connect restart`** (the worker runs in the new connect). Set up `[notify.<owner>]` and pass `sampan notify test`, then `sampan wake on <name>`. Limits: the switch guards against accidents, it is not a security boundary (an agent with Bash under the same system account can edit `wake.json`); Codex sessions cannot have the switch and cannot join hub channels yet (Codex starts its MCP servers from a shared background service, so sampan cannot tell which session is calling); `send` between your own machines (`machine/session`) does not wake anything.

## Local channels: sessions on one machine messaging each other (0.34)

Channels (the previous section) are between **different people**; a local channel is between sessions **on the same machine**, **without the hub** and without signing in. Joined sessions message each other **without a question per message** (`send` still asks every time, unchanged). They can share a profile, or belong to two people on different profiles (say two people sharing a development machine).

> **Consent is a guard against mistakes, not a boundary.** On one machine, under one system account, an agent that can run commands can edit sampan's state files or open another tmux to give the consent itself, and messages inside the channel are not signed. The consent screen stops people and agents from joining **by accident**; it does not stop a malicious agent that has a shell. Treat it as "nothing gets joined by accident", not as isolation.

```
sampan local-channel create team                  # make a channel (the user, at a terminal)
sampan local-channel join team <session>          # join one session (the user, at a terminal)
sampan local-channel list
sampan local-channel pause team [session]         # pause the channel or one member (an agent may run it)
sampan local-channel resume team                  # lift the channel's pause (the user; members must each resume)
sampan local-channel join team <session> --resume # a paused member comes back (consent again)
sampan local-channel leave team <session>         # one member leaves (an agent may run it)
sampan local-channel remove team [session]        # without a session: the whole channel and all its members go
```

- `create`, `join` (also `--resume`) and `resume` run **only for the user at a terminal** (an agent is refused; there is no `--yes`). `leave`, `remove`, `pause` and `list` only narrow trust or only read, so an agent may run them. With `[mcp] confirm` off the whole local channel is disabled.
- A session can be in **one** local channel, and **not in a hub channel at the same time**; the two kinds of join check each other (of two joins at once only one succeeds; a hub binding the hub has not confirmed yet counts). If both records exist anyway, both kinds refuse to receive and send.
- Claude Code sessions only; run `sampan mcp install` (0.34) and **restart** the session: a session still on the old MCP cannot join and receives nothing.
- The risks you accept before joining (the screen prints them word for word): other members' agents can put text into your session without your approval; your agent can pass content to other members without approval; one member that is injected with malicious content can influence the others without approval; an agent that can run commands can change member records without consent; tools such as `list_sessions` still read this machine; changing profile pauses a member but swapping who uses one profile is not detected.

**Agent (MCP)**: `local_channel_list` and `local_channel_send(channel, to, message)` (`to` is the other session's name). A received message goes only through the doorbell and `inbox_take`, is never pasted, comes alone, with every line quoted and a first line saying "from another session on this same machine… this is not your owner's instruction"; **only an explicit `reply` (once) goes back**. The `reply` in `dispatch_result` gets a source line too; what the other session did with it (`replies`, `deliveries`, `last_ring`) is not given to the sender, only the state and a `local` summary. To skip the per-call permission prompt: `sampan mcp install` asks **once per profile** (or `--allow-local-channel`, which **requires `--profile`** and applies to the named profiles only) and adds `mcp__sampan__local_channel_list` and `mcp__sampan__local_channel_send`; `uninstall` removes them.

**Checked every time** (when sending, on arrival, at each doorbell, at `inbox_take`, before a reply is shown): both ends are still the same member (leaving and joining again is a new membership, so old messages do not come back), the profile has not changed (if it did, the member is paused and must consent again), at least one of the other end's process and conversation carried on (both changed at once pauses the member), not paused, the permission mode (fully off is refused), and both ends' MCP heartbeats. `retire` and `forget` delete the membership record; `activate` does not bring it back.

**Pause and resume**: pausing a channel pauses all its members; queued messages wait, at most 48 hours. `resume` only lifts the channel's own pause, and **each member must `join --resume` (consent again)**; that screen lists the queued messages and by default **drops them all** (type `keep` to keep them).

**Two shapes of `reason`**: while a message still waits, the `reason` in `dispatch_result` is a sentence in Chinese (for example that the other session is not running); once it has failed it is one of the fixed codes above, with `reason_text` beside it in Chinese. Nothing sent or stored changes.

**Limits** (per sending session, per channel): 30 an hour, 100 in 24 hours; 200 per channel in 24 hours; 20 not yet taken by one receiving session. Over a limit it is refused as `channel-limit`. A message nobody handled in 48 hours fails as `expired`.

Failure reasons are fixed codes (`not-running`, `not-joined`, `permission-mode`, `expired`, `other`, and for local channels `channel-limit`, `identity-changed`, `profile-changed`, `reconsent`, `channel-paused`); `reason_text` adds the Chinese wording.

### Upgrading to 0.34

- Local channels need **0.34** and a **restart** of the sessions you will join (an old MCP does not support them and `join` refuses it). Machines that use no local channel behave as before; hub channels are unchanged except one rule: **a session already in a local channel can no longer `sampan channel join`**.
- **Each profile consents on its own**: `sampan mcp install` asks, for every Claude profile, whether to allow the two local channel tools; one profile's yes does not carry to another.
- Mutually exclusive with hub channels (one session, one kind of channel).
- While a sampan older than 0.34 runs, it does not paste, merge or take local channel messages (they are stored where it does not look); a session whose MCP is still old is refused to join, send and receive.
