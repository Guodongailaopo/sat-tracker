"""限流器单元测试（不触碰真实状态文件）。"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sat_tracker.net import RateLimitedError, RateLimiter  # noqa: E402


class TestRateLimiter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "rate.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_daily_max(self):
        rl = RateLimiter(self.path)
        rl.acquire("example.org", 0, 2)
        rl.acquire("example.org", 0, 2)
        with self.assertRaises(RateLimitedError):
            rl.acquire("example.org", 0, 2)

    def test_block_persists(self):
        rl = RateLimiter(self.path)
        rl.block("example.org", 60, "HTTP 403")
        rl2 = RateLimiter(self.path)
        with self.assertRaises(RateLimitedError):
            rl2.check("example.org", 100)

    def test_min_interval(self):
        rl = RateLimiter(self.path)
        start = time.time()
        rl.acquire("example.org", 0.2, 10)
        rl.acquire("example.org", 0.2, 10)
        self.assertGreaterEqual(time.time() - start, 0.19)

    def test_snapshot(self):
        rl = RateLimiter(self.path)
        rl.acquire("example.org", 0, 10)
        snap = rl.snapshot()
        self.assertEqual(snap["example.org"]["requests_today"], 1)


if __name__ == "__main__":
    unittest.main()
