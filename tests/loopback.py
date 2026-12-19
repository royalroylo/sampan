"""Tests that open a server on 127.0.0.1 / ::1 and connect to it.

The self-hosted macOS runner (docs: .github/workflows/test.yml) runs under a user whose firewall refuses connections
to loopback and the local network, so those tests cannot pass there. That job sets SAMPAN_CI_NO_LOOPBACK=1 and the
tests marked with needs_loopback are skipped, with the reason below. Everywhere else (Linux CI, a developer's machine)
the variable is not set and nothing is skipped.
"""
import os
import unittest

NO_LOOPBACK = bool(os.environ.get("SAMPAN_CI_NO_LOOPBACK"))

needs_loopback = unittest.skipIf(NO_LOOPBACK, "needs a connection to 127.0.0.1 (SAMPAN_CI_NO_LOOPBACK is set)")
