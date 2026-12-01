"""The list of OAuth clients the hub accepts, read from a file: one client id per line (blank lines and lines starting with
`#` are skipped). The file is looked at again whenever its modification time or size changes, so adding a machine (or
registering one again under a new client) does not need a restart. A file that becomes unreadable keeps the last good list:
the hub never opens up, and never forgets who is allowed, because of a read error."""
import os
import time

from ..connect import file_problem

CHECK_EVERY = 1.0  # seconds: how often a token check looks at the file's stat at most


class ClientsFile:
    def __init__(self, path, extra=(), *, clock=time.monotonic):
        self.path, self.extra, self.clock = str(path), set(extra), clock
        problem = file_problem(self.path)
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
        if file_problem(self.path):  # loosened since: keep what we had
            return False
        self._sig, self._ids = sig, ids
        return True

    def __contains__(self, client):
        now = self.clock()
        if self._checked is None or now - self._checked >= CHECK_EVERY:
            self._checked = now
            self._read()
        return client in self._ids or client in self.extra

    def __len__(self):
        return len(self._ids | self.extra)
