"""0.39 P2: a machine with no [ctx], ctx.json, ctx-alerts.json or [tree] prints exactly what it printed before."""
import json
import unittest

from tests import ctx_golden


class GoldenTest(unittest.TestCase):
    def test_doctor_and_status_are_unchanged_on_a_quiet_machine(self):
        want = json.loads((ctx_golden.GOLDEN / "quiet_machine.json").read_text())
        self.assertEqual(ctx_golden.render(), want)


if __name__ == "__main__":
    unittest.main()
