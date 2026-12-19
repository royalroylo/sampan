"""`sampan token set`: the credential a private update source needs, kept out of the URL, out of every other git helper and out of the logs.

The token is read from stdin (never an argument: ps and shell history would show it) and written to <config dir>/source-credential,
a private file with two lines, `username=…` and `password=…`. git is told, for that host only, to ask nothing but that file: an empty
`credential.<host>.helper` first (it clears the helpers listed before it, osxkeychain or Git Credential Manager), then a helper that
answers only `get`. Answering only `get` matters: git sends `erase` to every helper when the server refuses a login, and a
`store --file` helper would delete the token on the first 401. The check that all of this still holds is `sampan doctor`.

Nothing here touches the network. A failure at any step puts the previous helper settings and the previous file back.
"""
import getpass
import os
import re
import shlex
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit

from . import paths, update
from .fsutil import PRIVATE_FILE, atomic_write, private_dir

CREDENTIAL_FILE = "source-credential"
DEFAULT_USER = "sampan-bot"
_BAD_TOKEN = re.compile(r"[\s@:/\x00-\x1f\x7f]")
_BAD_USER = re.compile(r"[\s\x00-\x1f\x7f=]")

NOT_PRIVATE_SOURCE = "更新來源還是預設的公開位置，沒有地方可以放 token；先用 sampan update --set-repo <網址> 設定來源（或環境變數 SAMPAN_REPO）"
BAD_TOKEN = "token 格式不對（不可是空的，不可含空白、@、:、/）；只貼 token 本身，不要貼整串網址"
NOT_YOURS = "{what} 不是這個使用者的（{path}）；用 sudo -u 換使用者時 HOME 可能還是原本那個，請改用 sudo -u <使用者> -i 的登入 shell 再跑"
GIT_FAILED = "git config 寫入失敗，已還原（沒有留下半套設定）：{why}"
NEED_GIT = "需要 git：找不到或不能執行（{why}）；先裝好 git 再執行 sampan token set（沒有動任何設定）"
FILE_FAILED = "憑證檔寫入失敗（git 設定沒有動或已還原，沒有留下半套設定）：{why}"
RESTORE_FAILED = "git config 寫入失敗，而且還原沒有完全成功；請執行 sampan doctor 檢查，必要時照下面的指令手動設定"


class TokenError(Exception):
    """A refusal or failure with a message that is safe to print (it never holds the token)."""


def credential_path(env=None, source=None):
    """<config dir>/source-credential-<host>: one file per host, so a token set for one host is never what another host's helper
    answers with (a machine that changes its source keeps no stale helper pointing at the new token). Always an absolute
    path: git runs the helper from whatever directory it is in."""
    source = source or update.repo(env)
    host = re.sub(r"[^A-Za-z0-9.-]", "_", urlsplit(source).netloc)
    return Path(os.path.abspath(paths.config_path(os.environ if env is None else env).parent)) / f"{CREDENTIAL_FILE}-{host}"


def helper_string(path):
    """The one git credential helper sampan sets: a shell function that prints the file for `get` and does nothing for
    `store` and `erase`. The only place that builds the string; sampan doctor compares against it, character for character."""
    return f'!f() {{ test "$1" = get && cat {shlex.quote(str(path))}; }}; f'


def credential_key(source):
    """git config key of the helper for the host of source (host and port; the path is not part of it)."""
    parts = urlsplit(source)
    return f"credential.{parts.scheme}://{parts.netloc}.helper"


def credential_text(user, token):
    return f"username={user}\npassword={token}\n"


def snippet(source, path):
    """The three git config commands that do what `sampan token set` does for git, for a person who has to type them (no
    token in them). Used by install.sh's hint and by the message when the global git config cannot be written."""
    key = shlex.quote(credential_key(source))
    return "\n".join([f"git config --global --unset-all {key}", f"git config --global --add {key} ''",
                      f"git config --global --add {key} {shlex.quote(helper_string(path))}"])


def check_token(token):
    if not token or _BAD_TOKEN.search(token):
        raise TokenError(BAD_TOKEN)
    return token


def _owned(path, what, *, must_exist=False):
    """Refuse a place that is not the current user's (sudo -u keeps HOME of the user who ran sudo). A place that does not exist
    is fine only where we are the ones to make it (must_exist=False); HOME has to be there and readable."""
    try:
        uid = os.stat(path).st_uid
    except FileNotFoundError:
        if must_exist:
            raise TokenError(NOT_YOURS.format(what=what, path=path)) from None
        return
    except OSError:
        raise TokenError(NOT_YOURS.format(what=what, path=path)) from None
    if uid != os.geteuid():
        raise TokenError(NOT_YOURS.format(what=what, path=path))


def read_token(stdin=None, isatty=None, ask=None):
    """The token from stdin: a terminal is asked without echo, a pipe is read whole."""
    stdin = sys.stdin if stdin is None else stdin
    tty = bool(stdin.isatty()) if isatty is None else isatty
    if tty:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)  # a terminal that cannot hide the input: do not read it visibly
            try:
                value = (ask or getpass.getpass)("token（輸入時不會顯示）: ")
            except getpass.GetPassWarning:
                raise TokenError("這個終端機沒辦法隱藏輸入；改用管線：pbpaste | sampan token set") from None
    else:
        value = stdin.read()
    return check_token((value or "").strip())


def _git(run, *args):
    """git config --global …; the child gets the process environment (so GIT_CONFIG_GLOBAL and HOME work), never a prompt."""
    try:
        r = run(["git", "config", "--global", *args], env=update.git_env())
    except OSError as e:  # git cannot even be started (a PATH entry that is not allowed, …): not a file problem, not a git config problem
        raise TokenError(NEED_GIT.format(why=type(e).__name__)) from None
    if r.returncode == 127:  # runner.run: no such program
        raise TokenError(NEED_GIT.format(why="not found"))
    return r


def _old_helpers(run, key):
    """The values git has now for key in the global config, in order (an empty value counts: it resets the list)."""
    r = _git(run, "--get-all", "-z", key)  # NUL-separated: a helper that is a multi-line shell script stays one value
    if r.returncode == 0:
        return (r.stdout or "").split("\0")[:-1] if (r.stdout or "").endswith("\0") else (r.stdout or "").split("\0")
    if r.returncode == 1:
        return []  # git: the key is not set
    raise TokenError(GIT_FAILED.format(why=_why(r)))


def _restore(run, key, values):
    """Put the helper values back as they were; True when every call worked."""
    ok = _git(run, "--unset-all", key).returncode in (0, 5)
    for v in values:
        ok = _git(run, "--add", key, v).returncode == 0 and ok
    return ok


def preflight(*, host, user=DEFAULT_USER, env=None, home=None):
    """Everything that can be refused before a token is asked for: the user name, the source (not the public default, its host is
    the one the person named), HOME and the settings folder are the user's own. Returns (source, credential path). Raises
    TokenError with a message that is safe to print."""
    env = os.environ if env is None else env
    if _BAD_USER.search(user or "") or not user:
        raise TokenError("使用者名稱不對（不可是空的，不可含空白或 =）")
    try:
        source = update.repo(env)
    except update.RepoError as e:
        raise TokenError(f"❌ {e}") from None
    if source == update.DEFAULT_REPO:
        raise TokenError(NOT_PRIVATE_SOURCE)
    if (urlsplit(source).netloc or "").lower() != (host or "").strip().lower():
        raise TokenError(f"❌ 更新來源的主機是 {urlsplit(source).netloc}，跟你指定的 --host 不一樣（有埠號要寫成 host:port）；沒有設定任何東西。"
                         "來源不是你設的就先查是誰改的（sampan doctor 會說明來源出處）")
    home = Path(home) if home else Path.home()
    _owned(home, "HOME", must_exist=True)
    path = credential_path(env, source)
    _owned(path.parent, "設定資料夾")
    return source, path


def set_token(run, out, token, *, host, user=DEFAULT_USER, env=None, home=None):
    """Store the credential for the configured source and point git at it. Returns the exit code; every refusal is a message in out.
    host: the host the person says the token is for. The source comes from a file or an environment variable that something
    else could have changed; a token is only given to the host the person named."""
    env = os.environ if env is None else env
    source = path = None
    try:
        if _BAD_USER.search(user or "") or not user:
            raise TokenError("使用者名稱不對（不可是空的，不可含空白或 =）")
        check_token(token)
        source, path = preflight(host=host, user=user, env=env, home=home)
        key = credential_key(source)
        helper = helper_string(path)
        old_helpers = _old_helpers(run, key)
        tmp = path.with_name(f".{path.name}.new-{os.getpid()}")
        touched = False  # git has been changed: only then is there something to put back
        try:
            private_dir(path.parent)
            atomic_write(tmp, credential_text(user, token), mode=PRIVATE_FILE)
            for step in (("--unset-all", key), ("--add", key, ""), ("--add", key, helper)):
                touched = True
                r = _git(run, *step)
                if r.returncode not in (0, 5) if step[0] == "--unset-all" else r.returncode != 0:
                    raise TokenError(GIT_FAILED.format(why=_why(r)))
            os.replace(tmp, path)  # the file is replaced last: until here the old one (if any) was never touched
        except BaseException as e:
            if touched and not _restore(run, key, old_helpers):
                raise TokenError(RESTORE_FAILED) from None
            if isinstance(e, OSError):  # the file or its folder, not git: git was not run, or has been put back
                raise TokenError(FILE_FAILED.format(why=f"{type(e).__name__}（{e.strerror or e}）")) from None
            raise
        finally:
            tmp.unlink(missing_ok=True)
    except TokenError as e:
        out(str(e) if str(e).startswith("❌") else f"❌ {e}")
        if source and path and "git config 寫入失敗" in str(e):
            out("這台的全域 git 設定可能由別的工具管理或是唯讀；要手動設定時，先照這個檔案內容建立憑證檔，再執行下面三行：")
            out(snippet(source, path))
        return 1
    out(f"✔ 已設定 {urlsplit(source).netloc} 的憑證：{path}（權限 600；token 不會顯示）")
    out("下一步：sampan doctor 確認連得上；之後裝了 Git Credential Manager 或換了 gitconfig，也請再跑一次 sampan doctor")
    return 0


def _why(r):
    """Why a git config call failed, from its own stderr; the token is not in a git config command, but redact anyway."""
    from .config import redact
    return redact((r.stderr or "").strip().splitlines()[-1] if (r.stderr or "").strip() else f"exit {r.returncode}")
