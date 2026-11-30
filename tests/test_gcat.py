"""GCAT 状态解析单元测试。"""
from __future__ import annotations

import gzip
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sat_tracker.sources.gcat import classify, parse, parse_launch_failures  # noqa: E402

HEADER = "#JCAT\tSatcat\tLaunch_Tag\tPiece\tType\tName\tPLName\tLDate\tParent\tSDate\tPrimary\tDDate\tStatus\n"
ROWS = (
    "S00001\t00002\t1957-001\tB\tP\tSputnik 1\t-\t1957 Oct  4\t-\t-\t-\t1958 Jan  3\tR\n"
    "S00002\t25544\t1998-067\tA\tP\tZarya\t-\t1998 Nov 20\t-\t-\t-\t-\tO\n"
    "S00003\t99999\t2020-001\tA\tD\tDebris\t-\t2020 Jan  1\t-\t-\t-\t-\tO\n"
)


class TestGcat(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify("O"), "operational")
        self.assertEqual(classify("OX"), "operational")
        self.assertEqual(classify("R"), "decayed")
        self.assertEqual(classify("DK"), "decayed")
        self.assertEqual(classify("L"), "failed")
        self.assertEqual(classify("N"), "failed")
        self.assertIsNone(classify(""))
        self.assertIsNone(classify(None))

    def test_parse(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "gcat.tsv.gz"
            p.write_bytes(gzip.compress((HEADER + ROWS).encode("utf-8")))
            data = parse(p)
        self.assertIn(2, data)
        self.assertEqual(data[2]["status_class"], "decayed")
        self.assertEqual(data[25544]["status_class"], "operational")
        self.assertEqual(data[25544]["name"], "Zarya")
        # Type=D（碎片）不应被当作载荷
        self.assertNotIn(99999, data)


    def test_launch_failures(self):
        header = "#Launch_Tag\tLaunch_Date\tFailCode\tOrbPay\n"
        rows = (
            "2024-129\t2024 Jul 11\tS2R\t20\n"
            "2026-001\t2026 Jan  1\t-\t20\n"
            "2026-002\t2026 Jan  2\tU\t1\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "launch.tsv.gz"
            p.write_bytes(gzip.compress((header + rows).encode("utf-8")))
            out = parse_launch_failures(p)
        self.assertEqual(out, {"2024-129": "S2R"})


if __name__ == "__main__":
    unittest.main()
