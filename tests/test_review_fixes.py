"""审查整改相关回归测试（E05/E06/E09/E10）。"""
from __future__ import annotations

import sqlite3
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sat_tracker.metrics import daily_series  # noqa: E402
from sat_tracker.normalize import add_name_alias, launch_key_of  # noqa: E402
from sat_tracker.orbit import normalize_cospar, parse_tle  # noqa: E402
from sat_tracker.store import save_decay  # noqa: E402
from tests.test_core import make_registry  # noqa: E402


class TestIdentity(unittest.TestCase):
    def test_launch_key_rejects_dirty(self):
        self.assertEqual(launch_key_of("2026-104AB"), "2026-104")
        self.assertIsNone(launch_key_of("ABCD-XYZB"))
        self.assertIsNone(launch_key_of("2026-10"))
        self.assertIsNone(launch_key_of(""))

    def test_cospar_normalization(self):
        self.assertEqual(normalize_cospar("19074A"), "2019-074A")
        self.assertEqual(normalize_cospar("2024-240A"), "2024-240A")
        self.assertEqual(normalize_cospar("98067A"), "1998-067A")

    def test_alias_requires_cospar_match(self):
        df = pd.DataFrame({
            "norad_id": [44713],
            "intl_designator": ["2019-074A"],
            "norm_name": ["OBJECT A"],
        })
        same = pd.DataFrame({
            "norad_id": [44713], "intl_designator": ["2019-074A"],
            "norm_name": ["STARLINK-1007"],
        })
        diff = pd.DataFrame({
            "norad_id": [44713], "intl_designator": ["2021-999A"],
            "norm_name": ["STARLINK-9999"],
        })
        self.assertEqual(add_name_alias(df, same)["alias_norm"].iloc[0], "STARLINK-1007")
        self.assertTrue(pd.isna(add_name_alias(df, diff)["alias_norm"].iloc[0]))


class TestInitialBalance(unittest.TestCase):
    def test_launch_before_window(self):
        reg = make_registry()
        sats = pd.DataFrame({
            "constellation_id": ["starlink"],
            "launch_date": pd.to_datetime(["2018-12-31"]),
            "decay_date": pd.to_datetime(["2019-01-02"]),
        })
        data = daily_series(sats, reg, "2019-01-01", date(2019, 1, 3))
        self.assertEqual(data["series"]["starlink"]["in_orbit"][:3], [1, 0, 0])
        self.assertEqual(data["series"]["starlink"]["launched"][0], 1)


class TestTleMismatch(unittest.TestCase):
    def test_reject_mismatched_lines(self):
        text = (
            "SAT\n"
            "1 25544U 98067A   26331.50000000  .00016717  00000-0  10270-3 0  9005\n"
            "2 44713  51.6400 208.9163 0006317  69.9862  25.2906 15.49500000 12345\n"
        )
        self.assertEqual(parse_tle(text), [])


class TestDecayDedupe(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """CREATE TABLE decay_prediction(
                 norad_id INTEGER PRIMARY KEY, sat_id TEXT, constellation_id TEXT, name TEXT,
                 decay_epoch TEXT, window_days REAL, msg_epoch TEXT, updated_at TEXT)"""
        )

    def test_keep_newest_message(self):
        now = datetime.now(timezone.utc)
        future_a = (now + timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
        future_b = (now + timedelta(days=6)).strftime("%Y-%m-%d %H:%M:%S")
        older = (now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")
        newer = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            {"NORAD_CAT_ID": "1", "DECAY_EPOCH": future_a, "MSG_EPOCH": older, "OBJECT_NAME": "X"},
            {"NORAD_CAT_ID": "1", "DECAY_EPOCH": future_b, "MSG_EPOCH": newer, "OBJECT_NAME": "X"},
        ]
        n = save_decay(self.conn, rows, {}, window_days=30)
        self.assertEqual(n, 1)
        rec = self.conn.execute("SELECT * FROM decay_prediction WHERE norad_id=1").fetchone()
        self.assertEqual(rec["msg_epoch"], newer.replace(" ", "T") + "Z")
        self.assertTrue(rec["decay_epoch"].startswith(future_b[:10]))


class TestEpochAge(unittest.TestCase):
    def test_naive_and_aware(self):
        from datetime import datetime, timezone
        from sat_tracker.metrics import epoch_age_hours

        now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
        # CelesTrak OMM 的 EPOCH 不带 Z
        self.assertAlmostEqual(epoch_age_hours("2026-11-30T10:00:00.000000", now), 2.0, places=3)
        self.assertAlmostEqual(epoch_age_hours("2026-11-30T10:00:00Z", now), 2.0, places=3)
        self.assertAlmostEqual(epoch_age_hours("2026-11-30T10:00:00+00:00", now), 2.0, places=3)
        self.assertIsNone(epoch_age_hours(""))
        self.assertIsNone(epoch_age_hours(None))
        self.assertIsNone(epoch_age_hours("not-a-date"))


class TestRecon(unittest.TestCase):
    def test_build_recon(self):
        from sat_tracker.pipeline import build_recon

        reg = make_registry()
        df = pd.DataFrame({
            "constellation_id": ["starlink", "starlink", "guowang"],
            "norad_id": [1, 2, 3],
            "decay_date": pd.to_datetime([None, "2025-01-01", None]),
        })
        gcat = {
            1: {"name": "Starlink 1", "status_class": "operational"},
            2: {"name": "Starlink 2", "status_class": "decayed"},
            3: {"name": "WHDW 01-01", "status_class": "operational"},
        }
        rows = {r["id"]: r for r in build_recon(df, reg, gcat)}
        self.assertEqual(rows["starlink"]["ours_launched"], 2)
        self.assertEqual(rows["starlink"]["ours_in_orbit"], 1)
        self.assertEqual(rows["starlink"]["gcat_in_orbit"], 1)


if __name__ == "__main__":
    unittest.main()
