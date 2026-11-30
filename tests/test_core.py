"""核心逻辑单元测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sat_tracker.config import Constellation, Registry, Shell  # noqa: E402
from sat_tracker.metrics import age_histogram, daily_series, monthly_series  # noqa: E402
from sat_tracker.normalize import (  # noqa: E402
    assign_constellations,
    launch_key_of,
    norm_name,
)


def make_registry() -> Registry:
    return Registry(
        method_version="test",
        start_date="2024-01-01",
        constellations=[
            Constellation(
                id="starlink", name_cn="星链", name_en="Starlink", operator="SpaceX",
                country="US", color="#000", patterns=(r"^STARLINK",), exclude=(),
                target=100, target_note="", shells=(
                    Shell("53°", 480, 53.0, 70, 3),
                ),
            ),
            Constellation(
                id="guowang", name_cn="星网", name_en="Guowang", operator="SatNet",
                country="CN", color="#111", patterns=(r"^HULIANWANG DIGUI",), exclude=(),
                target=100, target_note="", shells=(
                    Shell("1140km/50°", 1140, 50.0, 80, 3),
                ),
            ),
        ],
    )


class TestNormalize(unittest.TestCase):
    def test_norm_name(self):
        self.assertEqual(norm_name("  starlink-30432 "), "STARLINK-30432")
        self.assertEqual(norm_name("Star Link   1"), "STAR LINK 1")

    def test_launch_key(self):
        self.assertEqual(launch_key_of("2026-104AB"), "2026-104")
        self.assertEqual(launch_key_of("1998-067A"), "1998-067")
        self.assertIsNone(launch_key_of(""))
        self.assertIsNone(launch_key_of("BADID"))

    def test_assign(self):
        df = pd.DataFrame({
            "name": ["STARLINK-1007", "HULIANWANG DIGUI-01", "QIANFAN-1", "something"],
            "norm_name": ["STARLINK-1007", "HULIANWANG DIGUI-01", "QIANFAN-1", "SOMETHING"],
        })
        out = assign_constellations(df, make_registry())
        self.assertEqual(out["constellation_id"].tolist(), ["starlink", "guowang", None, None])

    def test_shell(self):
        reg = make_registry()
        sl = reg.by_id("starlink")
        self.assertEqual(sl.shell_of(478, 53.1), "53°")
        self.assertIsNone(sl.shell_of(478, 70.0))
        self.assertIsNone(sl.shell_of(None, 53.0))


class TestMetrics(unittest.TestCase):
    def setUp(self):
        self.reg = make_registry()
        self.sats = pd.DataFrame({
            "constellation_id": ["starlink", "starlink", "guowang"],
            "launch_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
            "decay_date": pd.to_datetime([None, "2024-01-05", None]),
        })

    def test_daily_conservation(self):
        data = daily_series(self.sats, self.reg, "2024-01-01", date(2024, 1, 10))
        self.assertEqual(len(data["dates"]), 10)
        sl = data["series"]["starlink"]
        # 1/1 0；1/2 发射 1；1/3 发射 1 → 2；1/5 再入 1 → 1
        self.assertEqual(sl["in_orbit"][:6], [0, 1, 2, 2, 1, 1])
        self.assertEqual(sl["launched"][-1], 2)
        self.assertEqual(sl["decayed"][-1], 1)
        for i in range(len(data["dates"])):
            self.assertEqual(sl["in_orbit"][i], sl["launched"][i] - sl["decayed"][i])

    def test_monthly(self):
        data = monthly_series(self.sats, self.reg, date(2024, 3, 1))
        self.assertEqual(data["months"][0], "2024-01")
        self.assertEqual(data["series"]["starlink"]["launched"][0], 2)
        self.assertEqual(data["series"]["starlink"]["decayed"][0], 1)

    def test_age_histogram(self):
        hist = age_histogram(pd.Series([10, 200, 400, 1000, 4000]))
        self.assertEqual(sum(hist["counts"]), 5)
        self.assertEqual(hist["counts"][0], 1)   # <180
        self.assertEqual(hist["counts"][1], 1)   # 180-365
        self.assertEqual(hist["counts"][-1], 1)  # 5年+
        self.assertEqual(len(hist["labels"]), len(hist["counts"]))


if __name__ == "__main__":
    unittest.main()
