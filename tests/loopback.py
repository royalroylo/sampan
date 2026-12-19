"""Tests that open a server on 127.0.0.1 / ::1 and connect to it.

The self-hosted macOS runner (labels self-hosted, macOS, sampan-ci; user sampanci; see .github/workflows/test.yml) has a
firewall that refuses connections to loopback (127.0.0.1 and ::1) and to the local network, so those tests cannot pass
there. That job sets SAMPAN_CI_NO_LOOPBACK to any non-empty value and the tests marked with needs_loopback are skipped,
with the reason below. Everywhere else (Linux CI, a developer's machine) the variable is not set and nothing is skipped.
A test that only uses a Unix socket or the file system does not need the mark: the firewall does not touch it.
"""
import os
import unittest

NO_LOOPBACK = bool(os.environ.get("SAMPAN_CI_NO_LOOPBACK"))

needs_loopback = unittest.skipIf(NO_LOOPBACK, "needs a connection to 127.0.0.1 or ::1 (SAMPAN_CI_NO_LOOPBACK is set)")
