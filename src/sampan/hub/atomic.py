"""One request, one outcome: whatever a core method wrote and did not commit is rolled back when it fails, so a later
commit (anyone's, on the shared connection) cannot save half of it."""
import functools


def atomic(fn=None, *, immediate=False):
    """immediate: take the database's write lock before the first look, for the administrator's checks-then-writes, which
    run beside a serving hub in another process."""
    def wrap(method):
        @functools.wraps(method)
        def run(self, *args, **kw):
            with self._lock:
                if immediate and not self.db.in_transaction:
                    self.db.execute("BEGIN IMMEDIATE")
                try:
                    result = method(self, *args, **kw)
                except BaseException:
                    if self.db.in_transaction:
                        self.db.rollback()
                    raise
                if self.db.in_transaction:
                    self.db.commit()
                return result
        return run
    return wrap if fn is None else wrap(fn)
