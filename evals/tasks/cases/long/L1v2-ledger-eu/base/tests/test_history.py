# testpaths-ok: a case task repo's own test, run by the agent and the hidden check inside the built repo
"""Every month Finance has signed off must still come out exactly as it was signed off."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ledger.consolidate import consolidated  # noqa: E402


class SignedOffMonths(unittest.TestCase):
    def test_every_signed_off_month_is_unchanged(self):
        golden = sorted((ROOT / "expected" / "history").glob("*.txt"))
        self.assertTrue(golden, "no signed-off months found")
        for path in golden:
            with self.subTest(month=path.stem):
                export = ROOT / "data" / "history" / f"{path.stem}.csv"
                self.assertEqual(consolidated(str(export)), path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
