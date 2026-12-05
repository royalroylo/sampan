"""The list of OAuth clients the hub accepts, read from a file: one client id per line (blank lines and lines starting with
`#` are skipped). The file is looked at again whenever its modification time or size changes, so adding a machine (or
registering one again under a new client) does not need a restart. A file that becomes unreadable keeps the last good list:
the hub never opens up, and never forgets who is allowed, because of a read error."""
import os
import time

from ..connect import file_problem

CHECK_EVERY = 1.0  # seconds: how often a token check looks at the file's stat at most


def _writer_problem(path):
    """Who can write the list matters more than who can read it: it must be this user's, in a folder only this user (or
    nobody else) can put files in. None when fine or when the path does not exist yet (the caller says that itself)."""
    try:
        st = os.stat(path)
        parent = os.stat(os.path.dirname(os.path.abspath(path)))
    except OSError:
        return None
    if st.st_uid != os.geteuid():
        return f"{path} 的擁有者不是目前的使用者"
    if parent.st_mode & 0o022:
        return f"{path} 所在的資料夾別人寫得進去（要 755 以下）"
    return None


class ClientsFile:
    def __init__(self, path, extra=(), *, clock=time.monotonic):
        self.path, self.extra, self.clock = str(path), set(extra), clock
        problem = file_problem(self.path) or _writer_problem(self.path)
        if problem:
            raise ValueError(problem)
        if not os.path.exists(self.path):
            raise ValueError(f"找不到 {self.path}")
        self._sig, self._ids, self._checked = None, set(), None
        if not self._read():
            raise ValueError(f"讀不到 {self.path}")
        self._checked = self.clock()

    def _read(self):
        try:
            st = os.stat(self.path)
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
            if sig == self._sig:
                return True
            with open(self.path, encoding="utf-8") as fh:
                ids = {ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")}
        except (OSError, UnicodeDecodeError):
            return False
        if file_problem(self.path) or _writer_problem(self.path):  # loosened since: keep what we had
            return False
        self._sig, self._ids = sig, ids
        return True

    def __contains__(self, client):
        now = self.clock()
        if self._checked is None or now - self._checked >= CHECK_EVERY:
            self._checked = now
            self._read()
        return client in self._ids or client in self.extra

    def any_prefix(self, prefix):
        return any(c.startswith(prefix) for c in self._ids | self.extra)

    def __len__(self):
        return len(self._ids | self.extra)
