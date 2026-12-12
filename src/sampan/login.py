"""Signing in to a hub as a person: `sampan connect configure / login / consent / logout`, and the daemon's tokens.

`configure` writes which identity provider to use (idp.toml, no network). `login` runs the OAuth device flow (RFC 8628)
against the endpoints OIDC discovery gives, keeps the refresh token in login.toml, makes this machine's secret once
(machine.secret) and registers at the hub, showing the hub's usage notice and sending the agreement a person typed.
Nothing here prints a token or the secret.
"""
import base64
import contextlib
import errno
import fcntl
import json
import os
import threading
import time
import tomllib
import urllib.parse
import uuid
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import hubproto as hp
from . import machine, remote
from .connect import TransportError, file_problem
from .fsutil import private_dir
from .hubhttp import TOKEN_MARGIN, HttpTransport, check_url, request_json
from .update import current_version

IDP_FILE, LOGIN_FILE, SECRET_FILE, LOCK_FILE = "idp.toml", "login.toml", "machine.secret", "login.lock"
KEPT_FILE = "consent-kept.toml"  # what a logout keeps of the agreement, for the same account signing in again (not a sign-in)
SECRET_BYTES = 32
DEFAULT_SCOPE = "openid"
MUST_AGREE = ("hub_url", "issuer", "client_id")  # idp.toml and login.toml may not differ in these
AGREE_WORDS = ("同意", "I agree")
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
MAX_LIFE = 1800  # seconds a device code is waited for, whatever the identity provider says
MAX_INTERVAL = 60  # seconds between two polls
CONSENT_HINT = "要完成同意請執行 sampan connect consent"
KEY_LOST_HINT = ("這台機器的密鑰和 hub 記的不同（密鑰遺失，或 hub 網址已變：請確認網址是管理者給你的那個）。"
                 "請管理者執行 sampan hub revoke <這台機器> 後重新 sampan connect login。")


@dataclass
class Ui:
    """The terminal and the clock, so tests can be the person."""
    out: Callable
    ask: Callable = input
    tty: bool = False
    sleep: Callable = time.sleep
    monotonic: Callable = time.monotonic
    clock: Callable = lambda: datetime.now(timezone.utc)
    env: dict = None
    platform: str = "linux"
    open_url: Callable = webbrowser.open
    version: str = ""


class LoginError(Exception):
    """Why a step cannot go on; the message is for the person (never holds a secret)."""


class ConsentDeclined(LoginError):
    """The person did not agree to the usage notice, or there was no terminal to ask on: signed in, but not connecting."""


class Halt(TransportError):
    """The daemon may not talk to the hub until a person does something; `state` says what."""

    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


# ---------- files ----------

def _path(cfg, name):
    return remote.hub_dir(cfg) / name


def logged_in(cfg):
    return _path(cfg, LOGIN_FILE).exists()


def configured(cfg):
    return _path(cfg, IDP_FILE).exists()


def _read(path):
    """The TOML file as a dict, None when it is not there. LoginError when it is too open or not readable."""
    if not path.exists():
        return None
    if (problem := file_problem(path)):
        raise LoginError(problem)
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise LoginError(f"{path} 讀不了（{type(e).__name__}）") from None


def _write_private(path, data):
    """Atomic and never looser than 600: a new file next to it, synced, renamed over."""
    private_dir(path.parent)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def _toml(values):
    # every value is written as a string, so a flag is "1" or None (not written): False would come back as the text "False"
    # a JSON string is a TOML basic string (control characters are refused before anything gets here)
    # json leaves U+007F as it is, and TOML does not allow it in a string: escaped here
    return "".join(f"{k} = {json.dumps(str(v), ensure_ascii=False).replace(chr(127), chr(92) + 'u007f')}\n"
                   for k, v in values.items() if v is not None).encode("utf-8")


@contextlib.contextmanager
def _locked(cfg):
    folder = remote.hub_dir(cfg)
    private_dir(folder)
    fd = os.open(folder / LOCK_FILE, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_login(cfg):
    return _read(_path(cfg, LOGIN_FILE))


def read_idp(cfg):
    return _read(_path(cfg, IDP_FILE))


def write_login(cfg, data):
    with _locked(cfg):
        _write_private(_path(cfg, LOGIN_FILE), _toml(data))


def secret(cfg, *, create=False):
    """This machine's secret. Made once, at the first login, and never made again or replaced: the only way to a new one is
    for the administrator to revoke the machine."""
    path = _path(cfg, SECRET_FILE)
    if create and not path.exists():
        private_dir(path.parent)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(os.urandom(SECRET_BYTES))
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.link(temp, path)  # fails when it exists: a secret is never replaced
            except FileExistsError:
                pass
            except OSError as e:
                if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS):
                    raise LoginError(f"沒辦法建立機器密鑰（{path}）：{e.strerror or type(e).__name__}") from None
                if not path.exists():  # a file system without hard links: rename instead (the lock of a login covers the gap)
                    os.replace(temp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp)
    if (problem := file_problem(path)):
        raise LoginError(problem)
    try:
        value = path.read_bytes()
    except OSError:
        raise LoginError(f"沒有機器密鑰（{path}）：sampan connect login") from None
    if len(value) < SECRET_BYTES:
        raise LoginError(f"{path} 不完整：請管理者撤銷這台機器後刪掉它，再重新登入")
    return value


def bound(cfg, hub_url):
    return hp.bound_key(secret(cfg), hub_url)


def machine_code(cfg, machine_id, data=None):
    """The code the administrator compares, computed here from the origin this machine was configured with (never taken
    from the hub). None when not logged in."""
    data = data or read_login(cfg)
    if not data:
        return None
    return hp.mcode(hp.origin(data["hub_url"]), machine_id, hp.commit_of(bound(cfg, data["hub_url"])), data.get("notice", ""))


def code_line(cfg, data):
    own = machine.load_or_create(cfg.path)
    return (f"hub：{hp.origin(data['hub_url'])}　機器：{hp.printable(own.name)}　"
            f"機器驗證碼：{machine_code(cfg, own.id, data)}")


class Mismatch(str):
    """The reason idp.toml and login.toml disagree: a string, but recognisable as that reason by its type."""


def mismatch(cfg, data=None):
    """Why login.toml and idp.toml cannot both be right, or None. Nothing is sent while they disagree."""
    data = data or read_login(cfg)
    if not data:
        return None
    idp = read_idp(cfg) or {}
    if any(idp.get(k) != data.get(k) for k in MUST_AGREE):
        return Mismatch("設定與登入不一致（idp.toml 與 login.toml 不同）：請 sampan connect logout 後重新 sampan connect login")
    return None


def problem(cfg):
    """Why this machine's sign-in cannot be used as it is, or None."""
    try:
        data = read_login(cfg)
        if data is None:
            return None
        if remote.credentials_path(cfg).exists():
            return "credentials.toml 與 login.toml 同時存在：一台機器只能用一種身分，留一個"
        missing = [k for k in ("hub_url", "issuer", "token_endpoint", "client_id", "refresh_token", "login_id") if not data.get(k)]
        if missing:
            return f"login.toml 缺少：{'、'.join(missing)}（重新 sampan connect login）"
        secret(cfg)
        check_url(data["hub_url"])
        check_url(data["token_endpoint"], what="token")
        return mismatch(cfg, data)
    except (LoginError, ValueError) as e:
        return str(e)


def signature(cfg):
    """What the daemon watches: everything about the sign-in except the refresh token, which it rotates itself."""
    try:
        data, idp = read_login(cfg), read_idp(cfg)
    except LoginError:
        return None
    if data is None:
        return None
    return (data.get("login_id"), data.get("notice"), data.get("consented_at"), data.get("token_endpoint"), *(data.get(k) for k in MUST_AGREE),
            *((idp or {}).get(k) for k in MUST_AGREE))


# ---------- configure ----------

def _plain(value):
    return isinstance(value, str) and value and value == value.strip() and all(32 <= ord(c) != 127 for c in value)


def configure(cfg, ui, *, hub, issuer, client_id, scope=None, yes=False):
    """Write idp.toml. No network. The person confirms the hub's domain: this line may only come from the administrator."""
    scope = scope or DEFAULT_SCOPE
    try:
        if not all(_plain(v) for v in (hub, issuer, client_id, scope)):
            raise ValueError("要給 --hub、--issuer、--client-id（不能是空的或含控制字元）")
        check_url(hub)
        check_url(issuer, what="issuer")
        shown, provider = hp.origin(hub), hp.origin(issuer)
        wanted = {"hub_url": hub, "issuer": issuer, "client_id": client_id, "scope": scope}
        current = read_login(cfg)
        if current is not None:
            if any(current.get(k, DEFAULT_SCOPE if k == "scope" else None) != v for k, v in wanted.items()):
                raise ValueError("已登入；要換 hub 或身分提供者先 sampan connect logout")
            if read_idp(cfg) == wanted:
                ui.out("設定沒有改變")
                return 0
        elif configured(cfg) and read_idp(cfg) == wanted:
            ui.out("設定沒有改變")
            return 0
    except (ValueError, LoginError) as e:
        ui.out(f"❌ {hp.printable(e)}")
        return 2
    ui.out(f"hub：{shown}")
    ui.out(f"issuer：{provider}")
    if not yes:
        if not ui.tty:
            ui.out("❌ 要在終端機確認網域（沒有終端機時要加 --yes；agent 不可以代加）")
            return 2
        if ui.ask("確認這一行是管理者交給你的？(y/N) ").strip().lower() not in ("y", "yes"):
            ui.out("已取消")
            return 2
    _write_private(_path(cfg, IDP_FILE), _toml(wanted))
    ui.out("✔ 已記下。登入時會要求你閱讀並同意使用須知。下一步：sampan connect login")
    return 0


# ---------- the identity provider ----------

def _headers(version):
    return {"User-Agent": f"{hp.USER_AGENT_PREFIX}/{version}", "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"}


def token_request(url, form, *, version, timeout=20):
    """(status, answer) of a form POST to the identity provider. TransportError when it cannot be had."""
    status, data = request_json(url, method="POST", body=urllib.parse.urlencode(form).encode("ascii"), timeout=timeout,
                                headers=_headers(version))
    return status, data if isinstance(data, dict) else {}


def discover(issuer, *, version):
    """The endpoints from OIDC discovery. The metadata must name exactly the issuer asked for (a mix-up otherwise)."""
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    status, data = request_json(check_url(url, what="issuer"), headers=_headers(version), timeout=20)
    if status != 200 or not isinstance(data, dict):
        raise LoginError(f"拿不到身分提供者的設定（HTTP {status}）")
    if data.get("issuer") != issuer:
        raise LoginError("身分提供者回的 issuer 和登記的不同：不繼續")
    out = {}
    for key, required in (("device_authorization_endpoint", True), ("token_endpoint", True), ("revocation_endpoint", False)):
        value = data.get(key)
        if not value:
            if required:
                raise LoginError("這個身分提供者沒有開 device flow" if key.startswith("device") else f"設定裡沒有 {key}")
            continue
        try:
            out[key] = check_url(str(value), what=key)
        except ValueError as e:
            raise LoginError(str(e)) from None
    return out


def can_open(ui):
    """Whether opening a browser here makes sense: never over SSH, never without a display (a text browser would take over
    the terminal)."""
    env = ui.env if ui.env is not None else os.environ
    if not ui.tty or env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return False
    if ui.platform == "darwin":
        return True
    import shutil
    if env.get("WSL_DISTRO_NAME") and (shutil.which("wslview") or shutil.which("explorer.exe")):
        return True
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def _seconds(value):
    """A lifetime in seconds from an identity provider's answer: a positive whole number, else 0 (not trusted, never raises)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        number = int(float(value))
    except (ValueError, OverflowError):
        return 0
    return min(number, 10 * 365 * 86400) if number > 0 else 0


def _open(ui, url):
    env = ui.env if ui.env is not None else os.environ
    try:
        if env.get("WSL_DISTRO_NAME") and ui.open_url is webbrowser.open:
            import shutil
            import subprocess
            for name in ("wslview", "explorer.exe"):
                if shutil.which(name):
                    done = subprocess.run([name, url], stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
                    # explorer.exe answers 1 even when it worked; wslview answers 0
                    return done.returncode == 0 or name == "explorer.exe"
        return bool(ui.open_url(url))
    except Exception:  # noqa: BLE001  anything wrong with a browser: print the address instead
        return False


def _page(url, what):
    """A page the person is sent to: https (or loopback), and no `user@` in front of the host (it would make another
    domain look like the one in the address)."""
    url = check_url(str(url), what=what)
    if "@" in urllib.parse.urlsplit(url).netloc:
        raise ValueError(f"{what} 的網址含 @，看起來像偽裝的網域：不開啟")
    return url


def device_flow(ui, endpoints, client_id, scope, *, browser=None):
    """RFC 8628: show the code, then ask until the person finished, refused, or the code ran out."""
    status, data = token_request(endpoints["device_authorization_endpoint"], {"client_id": client_id, "scope": scope},
                                 version=ui.version)
    if status != 200 or not all(data.get(k) for k in ("device_code", "user_code", "verification_uri")):
        raise LoginError(f"身分提供者拒絕開始登入（{data.get('error') or f'HTTP {status}'}）")
    try:
        page = _page(data["verification_uri"], "verification_uri")
        full = data.get("verification_uri_complete")
        full = _page(full, "verification_uri_complete") if full else None
    except ValueError as e:
        raise LoginError(str(e)) from None
    code = hp.printable(data["user_code"])
    interval = min(MAX_INTERVAL, max(1, _seconds(data.get("interval")) or 5))
    lives = min(MAX_LIFE, _seconds(data.get("expires_in")) or 300)
    opened = (browser if browser is not None else can_open(ui)) and _open(ui, full or page)
    if opened:
        ui.out(f"已在瀏覽器開啟 {hp.printable(full or page)}；請確認網域是你認得的，頁面上的驗證碼是 {code}")
        ui.out("（如果沒有開起來，或這台沒有瀏覽器（WSL、SSH）：把網址貼到任何一台的瀏覽器；下次可加 --no-open。）")
    else:
        ui.out(f"登入網域：{hp.printable(hp.origin(page))}        ← 請確認這個網域是你認得的")
        ui.out(f"網址：  {hp.printable(page)}")
        if full:
            ui.out(f"        {hp.printable(full)}")
        ui.out(f"驗證碼：{code}   ← 只有「你剛剛自己」執行這個指令時才輸入這組碼")
        ui.out(f"（{max(1, lives // 60)} 分鐘內有效。你在別人傳給你的連結或訊息裡看到類似的碼，不要輸入。）")
    deadline = ui.monotonic() + lives
    while ui.monotonic() < deadline:
        ui.sleep(interval)
        try:
            status, answer = token_request(endpoints["token_endpoint"], {
                "grant_type": DEVICE_GRANT, "device_code": data["device_code"], "client_id": client_id}, version=ui.version)
        except TransportError:
            continue
        if status == 200 and answer.get("access_token"):
            return answer
        error = answer.get("error")
        if error == "slow_down":
            interval = min(MAX_INTERVAL, interval + 5)
        elif error != "authorization_pending":
            why = {"access_denied": "你（或身分提供者）拒絕了登入", "expired_token": "驗證碼過期了"}.get(error, "登入失敗")
            raise LoginError(f"{why}（{hp.printable(error or f'HTTP {status}')}）")
    raise LoginError("驗證碼過期了（expired_token）：重新執行")


def _claims(answer):
    """The unverified claims of the id token, then the access token (what this machine only shows and compares locally)."""
    for key in ("id_token", "access_token"):
        try:
            part = str(answer.get(key) or "").split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        except (ValueError, IndexError, AttributeError):
            continue
        if isinstance(claims, dict):
            yield claims


def _label(answer):
    """What the identity provider calls the account, for the person to look at (not verified, never used for anything)."""
    for claims in _claims(answer):
        for name in ("preferred_username", "email", "name"):
            if isinstance(claims.get(name), str):
                return hp.printable(claims[name])[:64]
    return ""


def _sub(answer):
    """The account's subject as the token says it (not verified): kept only to tell, on this machine, whether the next sign-in
    is the same account. "" when there is none or it is not plain text."""
    for claims in _claims(answer):
        sub = claims.get("sub")
        if isinstance(sub, str) and 0 < len(sub) <= 256 and hp.unsafe_char(sub) is None:
            return sub
    return ""


def same_account(kept, hub_url, sub, label):
    """Whether `kept` (login.toml or consent-kept.toml of before) is the account that signs in now: the same hub, and the
    same subject when both have one, else the same non-empty account label. An agreement is never carried to another one
    (the machine's verification code is computed from it)."""
    if not kept or not kept.get("hub_url") or hp.origin(kept["hub_url"]) != hp.origin(hub_url):
        return False
    if kept.get("sub") and sub:
        return kept["sub"] == sub
    return bool(label) and kept.get("account_label") == label


def _kept_notice(cfg, previous, hub_url, sub, label):
    """The notice (id, agreed-at) a sign-in may start with: the one of the sign-in it replaces, or the one a logout kept, but
    only of the same account. A kept file that is not (or is used up) is removed."""
    kept_path = _path(cfg, KEPT_FILE)
    try:
        kept = _read(kept_path)
    except LoginError:
        kept = None
    found = None
    for source in (previous, kept):
        if source and source.get("notice") and same_account(source, hub_url, sub, label):
            found = source
            break
    if kept is not None or kept_path.exists():
        with contextlib.suppress(FileNotFoundError):  # used, or of another account or hub: either way it is not kept any more
            os.unlink(kept_path)
    return (found["notice"], found.get("consented_at")) if found else (None, None)


# ---------- the daemon's tokens and transport ----------

class RefreshTokenSource:
    """Access tokens from the stored refresh token, one refresh at a time (across processes too: a rotating refresh token
    used twice can end the whole sign-in)."""

    def __init__(self, cfg, *, clock, version):
        self.cfg, self.clock, self.version = cfg, clock, version
        self._token, self._until, self.halted, self._why = None, None, None, ""
        self._lock = threading.Lock()
        self._loaded = (read_login(cfg) or {}).get("login_id")

    def _halt(self, state, why):
        self.halted, self._why = state, why
        raise Halt(state, why)

    def __call__(self):
        with self._lock:
            if self.halted:
                raise Halt(self.halted, self._why)
            try:
                data = read_login(self.cfg)
                if data is None:
                    self._halt("login-required", "沒有登入")
                if (why := mismatch(self.cfg, data)):
                    self._halt("config-mismatch", why)
                now = self.clock()
                if self._token and now + TOKEN_MARGIN < self._until and data.get("login_id") == self._loaded:
                    return self._token
                return self._refresh(now)
            except LoginError as e:
                raise TransportError(str(e)) from None

    def _refresh(self, now):
        with _locked(self.cfg):
            data = read_login(self.cfg)
            if data is None:
                self._halt("login-required", "沒有登入")
            if (why := mismatch(self.cfg, data)):
                self._halt("config-mismatch", why)
            status, answer = token_request(data["token_endpoint"], {
                "grant_type": "refresh_token", "refresh_token": data["refresh_token"], "client_id": data["client_id"]},
                version=self.version)
            current = read_login(self.cfg)
            if current is None:
                self._halt("login-required", "沒有登入")
            if current.get("login_id") != data.get("login_id"):  # signed in again meanwhile: what we got is thrown away
                raise TransportError("登入剛換過，下一輪用新的")
            if status == 400 and answer.get("error") == "invalid_grant":
                self._halt("login-required", "要重新登入（sampan connect login）")
            if status != 200 or not answer.get("access_token"):
                raise TransportError(f"換不到 token（{hp.printable(answer.get('error') or f'HTTP {status}')}）")
            if answer.get("refresh_token") and answer["refresh_token"] != data["refresh_token"]:
                data = {**data, "refresh_token": answer["refresh_token"]}
                if (left := _seconds(answer.get("refresh_expires_in"))):
                    data["refresh_expires"] = hp.iso(now + timedelta(seconds=left))
                _write_private(_path(self.cfg, LOGIN_FILE), _toml(data))  # written before the new access token is used
            self._loaded = data.get("login_id")
        self._token = answer["access_token"]
        self._until = now + timedelta(seconds=_seconds(answer.get("expires_in")) or 300)
        return self._token


def transport(cfg, *, clock, version, token=None):
    """The hub's transport for a signed-in machine: the person's token, this machine's id and its key for this hub."""
    data = read_login(cfg)
    own = machine.load_or_create(cfg.path)
    token = token or RefreshTokenSource(cfg, clock=clock, version=version)
    return HttpTransport(data["hub_url"], token, ua=hp.user_agent(version),
                         extra_headers={"X-Sampan-Machine": own.id, "X-Sampan-Machine-Key": bound(cfg, data["hub_url"])})


# ---------- registering and the usage notice ----------

def checked_notice(text):
    """The notice as it may be shown, or None: the hash sent back is of exactly what a terminal shows."""
    if not isinstance(text, str):
        return None
    try:
        return text if hp.load_notice(text.encode("utf-8")) == text else None
    except (ValueError, UnicodeError):
        return None


def _hello(link, cfg, ui, consent=None):
    own = machine.load_or_create(cfg.path)
    data = read_login(cfg)
    payload = {"machine_id": own.id, "name": own.name, "version": ui.version, "proto_min": hp.PROTO_MIN, "proto_max": hp.PROTO,
               "commit": hp.commit_of(bound(cfg, data["hub_url"])), "client_time": hp.iso(ui.clock())}
    if consent is not None:
        payload["consent"] = {"notice": consent}
    return link.hello(payload)


def _agree(cfg, ui, link, refusal):
    """Show the notice the hub sent, take the person's typed agreement, send it. The answer of that hello."""
    text = checked_notice(refusal.extra.get("notice_text"))
    if text is None:
        raise LoginError("hub 給的使用須知含無法安全顯示的字元（或不見了）：沒有顯示、沒有送出同意，請通知管理者")
    if not ui.tty:
        raise ConsentDeclined(f"要在互動的終端機閱讀並同意使用須知。{CONSENT_HINT}")
    ui.out("")
    for line in text.split("\n"):
        ui.out(line)
    if ui.ask("要同意請輸入：同意（I agree）> ") not in AGREE_WORDS:
        raise ConsentDeclined(f"沒有同意，沒有送出任何東西。這台機器不會連線。{CONSENT_HINT}；不要用的話 sampan connect logout")
    shown = hp.notice_id(text)
    answer = _hello(link, cfg, ui, consent=shown)
    # consented_at changes even when the text did not (a new version label): the daemon watches for it and carries on
    with _locked(cfg):  # read and write under one lock: a refresh token the daemon rotated meanwhile must not be put back
        current = read_login(cfg)
        if current is None:
            raise LoginError("登入剛被登出，沒有記下同意：重新 sampan connect login")
        _write_private(_path(cfg, LOGIN_FILE), _toml({**current, "notice": shown, "consent_pending": None,
                                                     "consented_at": hp.iso(ui.clock()) + f" {uuid.uuid4().hex[:8]}"}))
    return answer


def _clear_pending(cfg):
    """Drop the "signed in but not agreed" flag (written as None, which _toml leaves out: it writes every value as a string)."""
    with _locked(cfg):
        current = read_login(cfg)
        if current is not None and current.get("consent_pending"):
            _write_private(_path(cfg, LOGIN_FILE), _toml({**current, "consent_pending": None}))


def register(cfg, ui, *, ask_notice=False):
    """Say hello as this machine, agreeing to the notice when the hub asks. Prints what the person has to do next.
    The first hello never carries an agreement: a machine the hub does not know (or a person who has not agreed to this
    version) is answered consent-required with the notice, which leaves no audit entry; a hello that carries an agreement the
    hub does not recognise is recorded there as a consent-mismatch."""
    link = transport(cfg, clock=ui.clock, version=ui.version)
    try:
        try:
            answer = _hello(link, cfg, ui)
        except hp.ProtoError as e:
            if e.code not in ("consent-required", "consent-mismatch"):
                raise
            answer = _agree(cfg, ui, link, e)
        else:
            _clear_pending(cfg)  # the hub took the hello: whatever was waiting on an agreement is settled (maybe agreed elsewhere)
            if (read_login(cfg) or {}).get("notice"):
                if ask_notice:
                    ui.out("已經同意過目前的使用須知。")
            elif answer.get("state") == "active":
                ui.out("hub 已記錄你同意過目前的使用須知；這台機器不需要再同意。")
            else:
                # waiting for approval and no notice version kept here: the verification code covers the notice this machine
                # showed, so the current one has to be asked for. This is the one case left that the hub records as a mismatch
                try:
                    answer = _hello(link, cfg, ui, consent="")
                    ui.out("⚠ hub 沒有給使用須知：管理者那邊的驗證碼會對不上，請告訴他")
                except hp.ProtoError as e:
                    if e.code not in ("consent-required", "consent-mismatch"):
                        raise
                    answer = _agree(cfg, ui, link, e)
    except hp.ProtoError as e:
        if e.code == "machine-key-lost":
            raise LoginError(KEY_LOST_HINT) from None
        if e.code == "unauthorized":
            raise LoginError("hub 回 401：可能還不支援登入，或你的帳號沒有需要的角色（請問管理者）") from None
        raise LoginError(hp.printable(e.message)) from None
    data = read_login(cfg)
    state = answer.get("state")
    if state == "person-pending":
        ui.out(f"帳號等管理者核准。人的驗證碼：{hp.printable(answer.get('pcode'))}（當面或視訊告訴管理者）")
    elif state == "pending":
        ui.out("帳號已核准，這台機器等管理者核准。")
    elif state == "active":
        ui.out("✔ 這台機器已核准。")
    if state in ("person-pending", "pending") or ask_notice:
        ui.out("把下面這一行用文字傳給管理者（你們既有的私訊管道）；網域或碼不一致就不要繼續：")
        ui.out(code_line(cfg, data))
    return state


# ---------- the commands ----------

def log_in(cfg, ui, *, hub=None, issuer=None, client_id=None, scope=None, yes=False, browser=None):
    try:
        if remote.credentials_path(cfg).exists():
            raise LoginError("這台機器已經有 credentials.toml（舊方式）：一台只能用一種身分，先把它移走")
        if hub or issuer or client_id or scope:
            old = read_idp(cfg) or {}
            rc = configure(cfg, ui, hub=hub or old.get("hub_url"), issuer=issuer or old.get("issuer"),
                           client_id=client_id or old.get("client_id"), scope=scope or old.get("scope"), yes=yes)
            if rc:
                return rc
        idp = read_idp(cfg)
        if idp is None:
            raise LoginError("還沒有設定：先用管理者給你的那一行 sampan connect configure …")
        secret(cfg, create=True)
        if not machine.load_or_create(cfg.path).id:
            raise LoginError("讀不到或寫不了 machine.toml，沒有機器 id")
        endpoints = discover(idp["issuer"], version=ui.version)
        ui.out(f"hub：   {hp.origin(idp['hub_url'])}")
        ui.out(f"機器：  {hp.printable(machine.load_or_create(cfg.path).name)}")
        answer = device_flow(ui, endpoints, idp["client_id"], idp.get("scope") or DEFAULT_SCOPE, browser=browser)
        if not answer.get("refresh_token"):
            raise LoginError("身分提供者沒有給 refresh token：請管理者檢查 device client 的設定")
        now = ui.clock()
        expires = _seconds(answer.get("refresh_expires_in"))
        label, sub = _label(answer), _sub(answer)
        previous = read_login(cfg) or {}
        notice, consented_at = _kept_notice(cfg, previous, idp["hub_url"], sub, label)
        write_login(cfg, {
            "hub_url": idp["hub_url"], "issuer": idp["issuer"], "client_id": idp["client_id"], "scope": idp.get("scope"),
            "token_endpoint": endpoints["token_endpoint"], "revocation_endpoint": endpoints.get("revocation_endpoint"),
            "refresh_token": answer["refresh_token"], "login_id": uuid.uuid4().hex, "logged_in_at": hp.iso(now),
            "refresh_expires": hp.iso(now + timedelta(seconds=int(expires))) if expires else None, "account_label": label, "sub": sub or None,
            "notice": notice, "consented_at": consented_at})
        ui.out(f"已登入為：{label or '（身分提供者沒有給名稱）'}")
        try:
            register(cfg, ui)
        except ConsentDeclined:
            with _locked(cfg):
                current = read_login(cfg)
                if current is not None:
                    _write_private(_path(cfg, LOGIN_FILE), _toml({**current, "consent_pending": "1"}))
            ui.out("⚠ 帳號已登入，但這台機器還沒同意使用須知，所以不會連線。")
            ui.out("要連線：在互動的終端機跑 sampan connect consent；不要了：sampan connect logout")
            return 3
        return 0
    except KeyboardInterrupt:
        ui.out("已中斷")
        return 130
    except (LoginError, TransportError, ValueError) as e:
        ui.out(f"❌ {hp.printable(e)}")
        return 2


def consent(cfg, ui):
    """Show the current usage notice, take the agreement and send it."""
    try:
        if not logged_in(cfg):
            raise LoginError("還沒登入：sampan connect login")
        if (why := problem(cfg)):
            raise LoginError(why)
        register(cfg, ui, ask_notice=True)  # asks the hub first: only a notice that has to be read needs a terminal
        return 0
    except KeyboardInterrupt:
        ui.out("已中斷")
        return 130
    except ConsentDeclined as e:
        ui.out(f"❌ {hp.printable(e)}")
        return 3
    except (LoginError, TransportError, ValueError) as e:
        ui.out(f"❌ {hp.printable(e)}")
        return 2


def logout(cfg, ui):
    """Ask the identity provider to revoke the refresh token and forget it. The machine's secret, idp.toml and the hub's
    registration stay."""
    path = _path(cfg, LOGIN_FILE)
    if not path.exists():
        ui.out("沒有登入")
        return 0
    with _locked(cfg):  # the token revoked is the one in the file now, not one a refresh has just replaced
        try:
            data = read_login(cfg) or {}
        except LoginError:
            data = {}
        url, token = data.get("revocation_endpoint"), data.get("refresh_token")
        if url and token:
            try:
                status, _ = token_request(check_url(url, what="revocation"), {
                    "token": token, "token_type_hint": "refresh_token", "client_id": data.get("client_id", "")}, version=ui.version)
                if status >= 300:
                    ui.out(f"⚠ 身分提供者沒有接受撤銷（HTTP {status}）")
            except (TransportError, ValueError):
                ui.out("⚠ 連不上身分提供者，沒有撤銷 token（它會自己過期）")
        if data.get("notice"):  # the agreement, for this same account signing in again (and nobody else)
            _write_private(_path(cfg, KEPT_FILE), _toml({k: data.get(k) for k in ("hub_url", "sub", "account_label", "notice", "consented_at")}))
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
    from . import channel
    channel.forget_all(cfg)  # whoever signs in next joins their own sessions to channels themselves
    ui.out("✔ 已登出這台機器上的帳號。hub 上的機器登記不受影響；要停用請管理者撤銷。")
    ui.out("⚠ 同一個人的其他機器可能也要重新登入（原因還在查，0.35 處理）。")
    return 0


def terminal_ui(out, *, version=None):
    import sys
    return Ui(out=out, ask=input, tty=sys.stdin.isatty() and sys.stdout.isatty(), env=dict(os.environ),
              platform=sys.platform, version=version or current_version())


