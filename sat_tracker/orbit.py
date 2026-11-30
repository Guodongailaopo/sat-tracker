"""GP 解析与轨道几何：OMM CSV / TLE、高度、周期、RAAN。

注意：轨道面聚类（assign_planes）仅保留为内部工具，不再对外输出"轨道面数量"，
因为 RAAN 长期漂移会使其失去物理含义（见审查报告 E07）。
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timedelta, timezone

MU = 398600.4418  # km^3/s^2
EARTH_R = 6378.137  # km

# Alpha-5 编码：NORAD 编号超过 99999 后，TLE 首位用字母表示万位（跳过 I、O）
_ALPHA5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"

_COSPAR_FULL = re.compile(r"^\d{4}-\d{3}[A-Z]{1,3}$")
_COSPAR_TLE = re.compile(r"^(\d{2})(\d{3})([A-Z]{1,3})$")


def normalize_cospar(raw: str | None) -> str:
    """把 TLE 的 YYNNNA 形式（19074A）转成 COSPAR（2019-074A）。"""
    s = str(raw or "").strip().upper().replace(" ", "")
    if _COSPAR_FULL.match(s):
        return s
    m = _COSPAR_TLE.match(s)
    if m:
        yy = int(m.group(1))
        year = 1900 + yy if yy >= 57 else 2000 + yy
        return f"{year}-{m.group(2)}{m.group(3)}"
    return s


def decode_norad(field: str) -> int:
    """解析 TLE 的 5 位卫星编号，兼容 Alpha-5（如 A0000 -> 100000）。"""
    s = field.strip()
    if not s:
        raise ValueError("空编号")
    if s[0].isdigit():
        return int(s)
    idx = _ALPHA5.index(s[0].upper()) + 10
    return idx * 10000 + int(s[1:])


def tle_epoch_to_dt(line1: str) -> str:
    """TLE 第 1 行第 19-32 列：YYDDD.DDDDDDDD -> ISO 时间。"""
    try:
        yy = int(line1[18:20])
        day = float(line1[20:32])
    except (ValueError, IndexError):
        return ""
    year = 2000 + yy if yy < 57 else 1900 + yy
    dt = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(days=day - 1)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_omm_csv(text: str) -> list[dict]:
    """解析 CelesTrak OMM CSV（FORMAT=csv）。

    相比 TLE，OMM 支持 9 位 NORAD、完整历元，并可带 OBJECT_ID 做身份交叉核验。
    """
    out: list[dict] = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        try:
            norad = int(str(row.get("NORAD_CAT_ID", "")).strip())
            mm = float(row["MEAN_MOTION"])
            inc = float(row["INCLINATION"])
            raan = float(row["RA_OF_ASC_NODE"])
            ecc = float(row["ECCENTRICITY"])
        except (TypeError, ValueError, KeyError):
            continue
        out.append({
            "norad_id": norad,
            "object_id": (row.get("OBJECT_ID") or "").strip(),
            "name": (row.get("OBJECT_NAME") or "").strip(),
            "epoch": (row.get("EPOCH") or "").strip(),
            "inclination": inc,
            "raan": raan,
            "eccentricity": ecc,
            "mean_motion": mm,
        })
    return out


def parse_tle(text: str) -> list[dict]:
    """解析 3 行式 TLE（名称行 + 两行数据），返回原始字段。"""
    records: list[dict] = []
    lines = [ln.rstrip("\r\n") for ln in text.splitlines() if ln.strip()]
    i = 0
    while i < len(lines) - 1:
        if lines[i].startswith("1 ") and lines[i + 1].startswith("2 "):
            l1, l2, name = lines[i], lines[i + 1], ""
            i += 2
        elif i + 2 < len(lines) and lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
            i += 3
        else:
            i += 1
            continue
        try:
            n1 = decode_norad(l1[2:7])
            n2 = decode_norad(l2[2:7])
        except (ValueError, IndexError):
            i += 1
            continue
        # 两行编号必须一致，否则视为坏记录（审查报告 E10）
        if n1 != n2:
            i += 1
            continue
        norad = n1
        records.append({
            "norad_id": norad,
            "object_id": normalize_cospar(l1[9:17]),
            "name": name.strip() or l1[2:7],
            "epoch": tle_epoch_to_dt(l1),
            "inclination": float(l2[8:16]),
            "raan": float(l2[17:25]),
            "eccentricity": float("0." + l2[26:33].strip()),
            "mean_motion": float(l2[52:63]),
            "arg_perigee": float(l2[34:42]),
            "mean_anomaly": float(l2[43:51]),
        })
    return records


def orbit_geometry(mean_motion: float, ecc: float) -> dict:
    """由平均运动（rev/day）与偏心率推算半长轴、高度、周期。"""
    if not mean_motion or mean_motion <= 0:
        return {}
    n = mean_motion * 2 * math.pi / 86400.0
    a = (MU / (n * n)) ** (1.0 / 3.0)
    return {
        "semi_major_km": round(a, 3),
        "alt_km": round(a - EARTH_R, 1),
        "perigee_km": round(a * (1 - ecc) - EARTH_R, 1),
        "apogee_km": round(a * (1 + ecc) - EARTH_R, 1),
        "period_min": round(1440.0 / mean_motion, 2),
    }


def _cluster_records(items: list[dict], gap_deg: float) -> list[list[dict]]:
    """一维圆周聚类：按最大空隙切开后线性分组。"""
    if not items:
        return []
    a = sorted(items, key=lambda r: r["raan"] % 360.0)
    if len(a) == 1:
        return [a]
    gaps = [((a[(i + 1) % len(a)]["raan"] % 360.0) - (a[i]["raan"] % 360.0)) % 360.0
            for i in range(len(a))]
    cut = max(range(len(a)), key=lambda i: gaps[i])
    rotated = a[cut + 1:] + a[:cut + 1]
    clusters = [[rotated[0]]]
    for x in rotated[1:]:
        prev = clusters[-1][-1]["raan"] % 360.0
        diff = (x["raan"] % 360.0 - prev) % 360.0
        if diff <= gap_deg:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    return clusters


def assign_planes(rows: list[dict], gap_deg: float = 2.5,
                  min_size: int = 4) -> dict:
    """按星座 + 倾角分组做 RAAN 聚类，估计轨道面。

    rows: [{constellation_id, inclination, raan, sat_id}]
    返回 {constellation_id: {"planes": int, "assigned": int, "map": {sat_id: label},
            "raan_hist": [36 bins], "groups": [...]}}
    """
    out: dict[str, dict] = {}
    by_cons: dict[str, list[dict]] = {}
    for r in rows:
        by_cons.setdefault(r["constellation_id"], []).append(r)

    for cid, items in by_cons.items():
        bins = [0] * 72
        for r in items:
            bins[int(r["raan"] % 360 // 5)] += 1

        by_inc: dict[int, list[dict]] = {}
        for r in items:
            by_inc.setdefault(round(r["inclination"]), []).append(r)

        plane_map: dict[str, str] = {}
        groups: list[dict] = []
        plane_no = 0
        for inc, group in sorted(by_inc.items()):
            for cl in _cluster_records(group, gap_deg):
                if len(cl) < min_size:
                    continue
                plane_no += 1
                label = f"P{plane_no:02d}"
                angs = [x["raan"] % 360 for x in cl]
                # 圆周均值与最小覆盖弧（跨 0° 时不能用算术平均，见 E07）
                s = sum(math.sin(math.radians(a)) for a in angs)
                c = sum(math.cos(math.radians(a)) for a in angs)
                mean_raan = math.degrees(math.atan2(s, c)) % 360
                sa = sorted(angs)
                gaps = [(sa[(i + 1) % len(sa)] - sa[i]) % 360 for i in range(len(sa))]
                span = 360 - max(gaps)
                for x in cl:
                    plane_map[x["sat_id"]] = label
                groups.append({
                    "plane": label,
                    "inc": inc,
                    "count": len(cl),
                    "raan": round(mean_raan, 1),
                    "span": round(min(span, 360), 1),
                })

        out[cid] = {
            "planes": len(groups),
            "assigned": len(plane_map),
            "map": plane_map,
            "raan_hist": bins,
            "groups": groups,
        }
    return out


def summarize_gp(records: list[dict], norad_to_sat: dict[int, dict]) -> tuple[dict, int]:
    """把 OMM/TLE 记录与卫星表对齐，返回 ({sat_id: 轨道信息}, 身份冲突数)。

    OMM 带 OBJECT_ID 时与本地 COSPAR 交叉核验，不一致的跳过并计数（E01/E05）。
    """
    result: dict[str, dict] = {}
    conflicts = 0
    for r in records:
        sat = norad_to_sat.get(r["norad_id"])
        if not sat:
            continue
        oid = str(r.get("object_id") or "").strip().upper()
        local = str(sat.get("intl_designator") or "").strip().upper()
        if oid and local and oid != local:
            conflicts += 1
            continue
        geo = orbit_geometry(r["mean_motion"], r["eccentricity"])
        if not geo:
            continue
        result[sat["sat_id"]] = {
            "sat_id": sat["sat_id"],
            "constellation_id": sat["constellation_id"],
            "name": r["name"],
            "epoch": r["epoch"],
            "inclination": r["inclination"],
            "raan": r["raan"],
            "eccentricity": r["eccentricity"],
            "mean_motion": r["mean_motion"],
            **geo,
        }
    return result, conflicts
