"""离实验证：用合成 TLE 走通 GP -> 入库 -> 轨道面 -> 导出（不触碰正式库）。"""
from __future__ import annotations

import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

import sat_tracker.export as export_mod
import sat_tracker.store as store
from sat_tracker import normalize, orbit, pipeline
from sat_tracker.config import load_registry
from sat_tracker.net import RateLimiter

random.seed(11)
ROOT = Path(__file__).resolve().parent.parent
reg = load_registry()
cache = sorted((ROOT / "data/raw/satcat").glob("satcat-*.csv"))[-1]
df = normalize.assign_constellations(normalize.load_satcat(cache), reg)
live = df[df["decay_date"].isna() & df["constellation_id"].notna()].copy()
print("live tracked:", len(live))

ALPHA5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def encode_norad(n: int) -> str:
    if n < 100000:
        return f"{n:05d}"
    idx = n // 10000
    return ALPHA5[idx - 10] + f"{n % 10000:04d}"


# 合成 TLE：Starlink 72 个面，其余星座按各自面数分布
tle = []
for r in live.itertuples(index=False):
    cid = r.constellation_id
    if cid == "starlink":
        inc, mm, planes = 53.0, 15.06, 72
        raan = (random.randrange(planes) * 360 / planes + random.gauss(0, 0.5)) % 360
    elif cid == "guowang":
        inc, mm, planes = 50.0, 13.0, 20
        raan = (random.randrange(planes) * 360 / planes + random.gauss(0, 0.8)) % 360
    elif cid == "qianfan":
        inc, mm, planes = 89.0, 13.2, 18
        raan = (random.randrange(planes) * 360 / planes + random.gauss(0, 0.8)) % 360
    else:
        inc, mm, planes = 87.9, 12.6, 12
        raan = (random.randrange(planes) * 360 / planes + random.gauss(0, 0.8)) % 360
    n = int(r.norad_id)
    nid = encode_norad(n)
    tle.append(r.name)
    tle.append(f"1 {nid}U 24001A   26331.50000000  .00000000  00000-0  00000-0 0  0000")
    tle.append(f"2 {nid} {inc:8.4f} {raan:8.4f} {f'{0.0001234:.7f}'[2:]} {0.0:8.4f} {0.0:8.4f} {mm:11.8f}00001")

tmp = Path(tempfile.mkdtemp())
tle_path = tmp / "synthetic.tle"
tle_path.write_text("\n".join(tle) + "\n", encoding="utf-8")
parsed = orbit.parse_tle(tle_path.read_text(encoding="utf-8"))
print("parsed TLE:", len(parsed), "expect", len(live))
assert len(parsed) == len(live), (len(parsed), len(live))

# 用合成 TLE 替换网络获取
orig_fetch = pipeline.celestrak.fetch_gp
pipeline.celestrak.fetch_gp = lambda **kw: (tle_path, {"cached": True, "source": "synthetic"})
gp, meta = pipeline.load_gp(df, RateLimiter(), False)
pipeline.celestrak.fetch_gp = orig_fetch
print("gp matched:", len(gp), "meta:", meta.get("source"), meta.get("records"))
assert len(gp) > 0

# 临时库 + 临时导出目录
store.DB_PATH = tmp / "sim.db"
export_mod.EXPORT_DIR = tmp / "data"
conn = store.connect()
store.init_db(conn, reg)
stats = store.apply_ingest(conn, df, reg, "2026-11-27", "sim", str(cache), gp=gp,
                           source_name="synthetic")
print("snapshot:", stats["tracked"], "gp:", stats["gp_matched"])

# 轨道面
planes = __import__("sat_tracker.metrics", fromlist=["plane_analysis"]).plane_analysis(
    conn, gap_deg=1.5, min_size=4)
for cid, info in planes.items():
    print(f"{cid:10s} planes={info['planes']:4d} assigned={info['assigned']:5d}")

res = export_mod.export_all(reg)
import json
summary = json.loads((export_mod.EXPORT_DIR / "summary.json").read_text(encoding="utf-8"))
for c in summary["constellations"]:
    print(f"{c['id']:10s} planes={c['planes']:4d} gp_pct={c['gp_pct']}")
idx = json.loads((export_mod.EXPORT_DIR / "satellites.json").read_text(encoding="utf-8"))
print("index sample:", idx[0], "| plane present:", idx[0][9])
print("files:", list(res["files"]))
print("OK")
