"""The hub's audit file: the same lines as the `audit` table, appended to `audit.log` next to the database (owner only,
append only, rotated by size). The table is the authority; the file is a copy for a person (or a tool) to tail. A line is
built from fixed words and names that already passed validation, plus text that went through `clean`: never the text of
a message, a token or a secret."""
import os
import re

from ..actionlog import scrub

MAX_BYTES = 5 << 20  # past this audit.log becomes audit.log.1 (one old copy is kept)
DETAIL_MAX = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁤﻿]")


def clean(text, limit=DETAIL_MAX):
    """text for an audit line: credentials masked, control and invisible characters (newline and tab included) turned
    into spaces, cut to `limit` characters."""
    text = _CONTROL.sub(" ", scrub(str(text or "")))
    return text if len(text) <= limit else text[:limit - 1] + "…"


class AuditFile:
    def __init__(self, path):
        self.path = str(path)
        self.failed = False  # one warning is enough: a file that cannot be written must not make every request noisy

    def append(self, at, actor, action, subject, detail):
        line = "\t".join(clean(x, DETAIL_MAX) for x in (at, actor, action, subject, detail)) + "\n"
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) >= MAX_BYTES:
                os.replace(self.path, self.path + ".1")
            old = os.umask(0o077)
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            finally:
                os.umask(old)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(line)
            return True
        except OSError:
            self.failed = True
            return False
