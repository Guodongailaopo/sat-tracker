"""GP / TLE / 轨道面聚类单元测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sat_tracker.orbit import (  # noqa: E402
    assign_planes,
    decode_norad,
    orbit_geometry,
    parse_tle,
    tle_epoch_to_dt,
)

TLE_TEXT = """ISS (ZARYA)
1 25544U 98067A   26331.50000000  .00016717  00000-0  10270-3 0  9005
2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49500000 12345
STARLINK-1007
1 44713U 19074A   26331.50000000  .00001234  00000-0  12345-4 0  9999
2 44713  53.0000 123.4567 0001234  90.0000 180.0000 15.70000000123456
"""


class TestTle(unittest.TestCase):
    def test_parse(self):
        recs = parse_tle(TLE_TEXT)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["norad_id"], 25544)
        self.assertEqual(recs[0]["name"], "ISS (ZARYA)")
        self.assertAlmostEqual(recs[0]["inclination"], 51.64, places=3)
        self.assertAlmostEqual(recs[0]["raan"], 208.9163, places=3)
        self.assertAlmostEqual(recs[0]["eccentricity"], 0.0006317, places=6)
        self.assertAlmostEqual(recs[0]["mean_motion"], 15.495, places=3)
        self.assertEqual(recs[1]["norad_id"], 44713)
        self.assertAlmostEqual(recs[1]["raan"], 123.4567, places=3)

    def test_epoch(self):
        self.assertEqual(tle_epoch_to_dt("1 44713U 19074A   26331.50000000"), "2026-11-27T12:00:00Z")

    def test_alpha5(self):
        self.assertEqual(decode_norad("25544"), 25544)
        self.assertEqual(decode_norad("A0000"), 100000)
        self.assertEqual(decode_norad("A1234"), 101234)
        self.assertEqual(decode_norad("J0001"), 180001)
        with self.assertRaises(ValueError):
            decode_norad("")

    def test_geometry(self):
        g = orbit_geometry(15.495, 0.0006317)
        # ISS 高度约 415-420 km
        self.assertGreater(g["alt_km"], 400)
        self.assertLess(g["alt_km"], 430)
        self.assertAlmostEqual(g["period_min"], 1440 / 15.495, places=1)
        self.assertLess(g["perigee_km"], g["alt_km"])
        self.assertGreater(g["apogee_km"], g["alt_km"])

    def test_geometry_invalid(self):
        self.assertEqual(orbit_geometry(0, 0), {})


class TestPlanes(unittest.TestCase):
    def _rows(self, spec):
        rows = []
        for i, (raan, inc) in enumerate(spec):
            rows.append({"sat_id": f"S{i}", "constellation_id": "x",
                         "inclination": inc, "raan": raan})
        return rows

    def test_two_clusters(self):
        spec = [(10, 53), (11, 53), (12, 53), (13, 53),
                (100, 53), (101, 53), (102, 53), (103, 53)]
        res = assign_planes(self._rows(spec), gap_deg=2.5, min_size=3)["x"]
        self.assertEqual(res["planes"], 2)
        self.assertEqual(res["assigned"], 8)
        self.assertEqual(len(res["raan_hist"]), 72)

    def test_small_groups_ignored(self):
        spec = [(10, 53), (11, 53), (200, 53)]
        res = assign_planes(self._rows(spec), gap_deg=2.5, min_size=3)["x"]
        self.assertEqual(res["planes"], 0)
        self.assertEqual(res["assigned"], 0)

    def test_wraparound(self):
        # 跨 0 度的同一簇应聚成一个面
        spec = [(359, 53), (0.5, 53), (1.0, 53), (1.5, 53)]
        res = assign_planes(self._rows(spec), gap_deg=2.5, min_size=3)["x"]
        self.assertEqual(res["planes"], 1)


if __name__ == "__main__":
    unittest.main()
