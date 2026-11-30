"""指标计算：从卫星表派生日序列、月度序列、壳层分布、批次与汇总。"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

from .config import SITE_NAMES, Registry

AGE_LABELS = ["<180天", "0.5–1年", "1–1.5年", "1.5–2年", "2–3年", "3–4年", "4–5年", "5年+"]
AGE_EDGES = [0, 180, 365, 545, 730, 1095, 1460, 1825, 3650]


def age_histogram(ages: pd.Series) -> dict:
    counts = [0] * len(AGE_LABELS)
    for a in ages:
        if pd.isna(a):
            continue
        idx = len(AGE_LABELS) - 1
        for i in range(1, len(AGE_EDGES)):
            if a < AGE_EDGES[i]:
                idx = i - 1
                break
        counts[idx] += 1
    return {"labels": AGE_LABELS, "counts": counts}


def load_tracked(conn) -> pd.DataFrame:
    df = pd.read_sql_query(
        """SELECT sat_id, norad_id, intl_designator, name, constellation_id, owner,
                  launch_date, decay_date, launch_site, launch_key, first_seen, last_seen
           FROM satellite WHERE constellation_id IS NOT NULL""",
        conn,
    )
    df["launch_date"] = pd.to_datetime(df["launch_date"])
    df["decay_date"] = pd.to_datetime(df["decay_date"])
    return df


def load_all(conn) -> pd.DataFrame:
    df = pd.read_sql_query(
        """SELECT sat_id, norad_id, intl_designator, name, constellation_id, owner,
                  launch_date, decay_date, launch_site, launch_key, first_seen, last_seen
           FROM satellite""",
        conn,
    )
    df["launch_date"] = pd.to_datetime(df["launch_date"])
    df["decay_date"] = pd.to_datetime(df["decay_date"])
    return df


def load_latest_orbit(conn, snapshot_date: str) -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT sat_id, constellation_id, decay_date, alt_mean, alt_gp, inclination, period,
                  shell, op_state, raan, plane, gp_epoch, gcat_status, operational
           FROM satellite_snapshot WHERE snapshot_date = ?""",
        conn,
        params=(snapshot_date,),
    )


def daily_series(sats: pd.DataFrame, reg: Registry, start: str, end: date) -> dict:
    dates = pd.date_range(start=start, end=pd.Timestamp(end), freq="D")
    out: dict[str, dict] = {}
    for c in reg.constellations:
        sub = sats[sats["constellation_id"] == c.id]
        launched = sub.groupby("launch_date").size()
        decayed = sub.dropna(subset=["decay_date"]).groupby("decay_date").size()
        # 先在整个事件历史上累计，再截取目标区间，避免丢掉期初余额（E06）
        all_idx = pd.concat([launched, decayed]).index
        full_start = min(all_idx.min(), dates[0]) if len(all_idx) else dates[0]
        full = pd.date_range(start=full_start, end=dates[-1], freq="D")
        cum_l = launched.reindex(full, fill_value=0).cumsum()
        cum_d = decayed.reindex(full, fill_value=0).cumsum()
        in_orbit_full = cum_l - cum_d
        negative = int((in_orbit_full.reindex(dates) < 0).sum())
        out[c.id] = {
            "in_orbit": [int(v) for v in in_orbit_full.reindex(dates).clip(lower=0)],
            "launched": [int(v) for v in cum_l.reindex(dates)],
            "decayed": [int(v) for v in cum_d.reindex(dates)],
            "negative_days": negative,
        }
    return {"dates": [d.strftime("%Y-%m-%d") for d in dates], "series": out}


def monthly_series(sats: pd.DataFrame, reg: Registry, end: date,
                   start: str | None = None) -> dict:
    months = pd.date_range(start=start or reg.start_date, end=pd.Timestamp(end), freq="MS")
    out: dict[str, dict] = {}
    for c in reg.constellations:
        sub = sats[sats["constellation_id"] == c.id].copy()
        launched = sub.groupby(sub["launch_date"].dt.to_period("M")).size()
        decayed = sub.dropna(subset=["decay_date"]).groupby(
            sub["decay_date"].dt.to_period("M")).size()
        launched = launched.reindex(months.to_period("M"), fill_value=0)
        decayed = decayed.reindex(months.to_period("M"), fill_value=0)
        out[c.id] = {
            "launched": [int(v) for v in launched.values],
            "decayed": [int(v) for v in decayed.values],
        }
    return {"months": [m.strftime("%Y-%m") for m in months], "series": out}


def epoch_age_hours(epoch: str | None, now: datetime | None = None) -> float | None:
    """GP 历元年龄（小时）。兼容带 Z / 不带时区 / 纯日期三种写法。"""
    if not isinstance(epoch, str) or not epoch.strip():
        return None
    try:
        dt = datetime.fromisoformat(epoch.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    return (ref - dt).total_seconds() / 3600


def constellation_summary(
    sats: pd.DataFrame,
    orbit: pd.DataFrame,
    reg: Registry,
    today: date,
) -> list[dict]:
    rows = []
    today_ts = pd.Timestamp(today)
    for c in reg.constellations:
        sub = sats[sats["constellation_id"] == c.id]
        launched = len(sub)
        in_orbit = int(sub["decay_date"].isna().sum())
        decayed = launched - in_orbit
        live = sub[sub["decay_date"].isna()]

        d30 = today_ts - pd.Timedelta(days=30)
        d7 = today_ts - pd.Timedelta(days=7)
        launched_30 = int((sub["launch_date"] > d30).sum())
        decayed_30 = int((sub["decay_date"] > d30).sum())
        launched_7 = int((sub["launch_date"] > d7).sum())
        decayed_7 = int((sub["decay_date"] > d7).sum())

        o = orbit[orbit["constellation_id"] == c.id]
        live_o = o[o["decay_date"].isna()] if "decay_date" in o.columns else o
        # 统一高度口径：GP 优先，缺失回退 SATCAT；壳层用同一高度判定（E08）
        alt = live_o["alt_gp"].where(live_o["alt_gp"].notna(), live_o["alt_mean"])
        shells = [reg.by_id(c.id).shell_of(a, i) if pd.notna(a) and pd.notna(i) else None
                  for a, i in zip(alt, live_o["inclination"])]
        in_shell = int(sum(1 for s in shells if s))
        gp_n = int(live_o["alt_gp"].notna().sum()) if len(live_o) else 0
        operational = int((live_o["operational"] == 1).sum()) if len(live_o) else 0
        gcat_n = int(live_o["operational"].notna().sum()) if len(live_o) else 0
        # 严格 GP 覆盖：历元在 72 小时内（未来容差 1 小时）
        fresh = 0
        for ep in live_o["gp_epoch"]:
            age_h = epoch_age_hours(ep)
            if age_h is not None and -1 <= age_h <= 72:
                fresh += 1

        shell_counts = []
        for s in c.shells:
            shell_counts.append({"name": s.name, "count": shells.count(s.name)})

        ages = (today_ts - live["launch_date"]).dt.days
        last = sub.sort_values("launch_date").tail(1)
        rows.append({
            "id": c.id,
            "name_cn": c.name_cn,
            "name_en": c.name_en,
            "operator": c.operator,
            "country": c.country,
            "color": c.color,
            "target": c.target,
            "target_note": c.target_note,
            "note": c.note,
            "launched": launched,
            "in_orbit": in_orbit,
            "decayed": decayed,
            "in_shell": in_shell,
            "in_shell_pct": round(in_shell / in_orbit * 100, 1) if in_orbit else 0.0,
            "gp_count": gp_n,
            "gp_pct": round(gp_n / in_orbit * 100, 1) if in_orbit else 0.0,
            "operational": operational,
            "operational_pct": round(operational / in_orbit * 100, 1) if in_orbit else 0.0,
            "gcat_count": gcat_n,
            "gcat_pct": round(gcat_n / in_orbit * 100, 1) if in_orbit else 0.0,
            "gp_fresh": fresh,
            "gp_fresh_pct": round(fresh / in_orbit * 100, 1) if in_orbit else 0.0,
            "launched_7d": launched_7,
            "decayed_7d": decayed_7,
            "launched_30d": launched_30,
            "decayed_30d": decayed_30,
            "net_30d": launched_30 - decayed_30,
            "first_launch": sub["launch_date"].min().strftime("%Y-%m-%d") if launched else None,
            "last_launch": sub["launch_date"].max().strftime("%Y-%m-%d") if launched else None,
            "last_launch_key": last["launch_key"].iloc[0] if launched else None,
            "progress": round(in_orbit / c.target * 100, 2) if c.target else None,
            "median_age_days": int(ages.median()) if len(ages) else None,
            "age_hist": age_histogram(ages),
            "shells": shell_counts,
        })
    return rows


def shell_points(orbit: pd.DataFrame, reg: Registry) -> dict:
    out = {}
    for c in reg.constellations:
        live = orbit[(orbit["constellation_id"] == c.id) & orbit["alt_mean"].notna()]
        if "decay_date" in live.columns:
            live = live[live["decay_date"].isna()]
        pts = []
        for a, i, g in zip(live["alt_mean"], live["inclination"], live["alt_gp"]):
            alt = g if pd.notna(g) else a
            if pd.notna(alt) and pd.notna(i):
                pts.append([round(float(alt), 1), round(float(i), 2)])
        out[c.id] = {"points": pts, "total": len(pts)}
    return out


def raan_histogram(orbit: pd.DataFrame, reg: Registry, bins: int = 72) -> dict:
    """只输出 RAAN 直方图，不推断"轨道面数量"（E07）。"""
    out = {}
    step = 360.0 / bins
    for c in reg.constellations:
        live = orbit[orbit["constellation_id"] == c.id]
        if "decay_date" in live.columns:
            live = live[live["decay_date"].isna()]
        live = live[live["raan"].notna()]
        hist = [0] * bins
        for r in live["raan"]:
            hist[min(int(float(r) % 360 // step), bins - 1)] += 1
        out[c.id] = {"hist": hist, "n": int(len(live)), "bin_deg": round(step, 2)}
    return out


def batches(conn, reg: Registry, limit: int = 800) -> dict:
    out = {}
    for c in reg.constellations:
        rows = conn.execute(
            """SELECT launch_key, launch_date, launch_site, payload_count, in_orbit, decayed
               FROM launch WHERE constellation_id=? ORDER BY launch_date DESC LIMIT ?""",
            (c.id, limit),
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["site"] = SITE_NAMES.get((d.get("launch_site") or "").strip(), d.get("launch_site"))
            items.append(d)
        out[c.id] = items
    return out


def satellite_index(sats: pd.DataFrame, orbit: pd.DataFrame) -> list[list]:
    merged = sats.merge(
        orbit[["sat_id", "alt_mean", "alt_gp", "inclination", "shell", "gp_epoch"]],
        on="sat_id", how="left",
    )
    rows = []
    for r in merged.itertuples(index=False):
        alt = r.alt_gp if pd.notna(r.alt_gp) else r.alt_mean
        inc = r.inclination if pd.notna(r.inclination) else None
        shell = r.shell if isinstance(r.shell, str) else None
        rows.append([
            r.sat_id,
            r.name,
            int(r.norad_id) if pd.notna(r.norad_id) else None,
            r.constellation_id,
            r.launch_date.strftime("%Y-%m-%d"),
            r.decay_date.strftime("%Y-%m-%d") if pd.notna(r.decay_date) else None,
            round(float(alt), 1) if alt is not None and pd.notna(alt) else None,
            round(float(inc), 2) if inc is not None else None,
            shell,
            r.gp_epoch if isinstance(r.gp_epoch, str) else None,
        ])
    return rows


def watchlist_details(watch: list[dict], sats: pd.DataFrame, orbit: pd.DataFrame,
                      today: date) -> list[dict]:
    o = orbit.drop_duplicates("sat_id").set_index("sat_id")
    by_norad = sats.drop_duplicates("norad_id").set_index("norad_id")
    out = []
    for w in watch:
        norad = w.get("norad")
        rec = by_norad.loc[norad] if norad in by_norad.index else None
        if rec is None:
            out.append({**w, "found": False})
            continue
        alt = inc = shell = None
        if rec["sat_id"] in o.index:
            row = o.loc[rec["sat_id"]]
            alt = round(float(row["alt_mean"]), 1) if pd.notna(row["alt_mean"]) else None
            inc = round(float(row["inclination"]), 2) if pd.notna(row["inclination"]) else None
            shell = row["shell"] if pd.notna(row["shell"]) else None
        decayed = pd.notna(rec["decay_date"])
        out.append({
            **w,
            "found": True,
            "sat_id": rec["sat_id"],
            "name": rec["name"],
            "constellation_id": rec["constellation_id"] if isinstance(rec["constellation_id"], str) else None,
            "status": "decayed" if decayed else "in_orbit",
            "launch_date": rec["launch_date"].strftime("%Y-%m-%d"),
            "decay_date": rec["decay_date"].strftime("%Y-%m-%d") if decayed else None,
            "age_days": int((pd.Timestamp(today) - rec["launch_date"]).days),
            "alt": alt,
            "inc": inc,
            "shell": shell,
        })
    return out


def global_stats(conn, sats: pd.DataFrame, snapshot_date: str, all_count: int = 0) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS c, SUM(CASE WHEN decay_date IS NULL THEN 1 ELSE 0 END) AS o,"
        " SUM(CASE WHEN raan IS NOT NULL THEN 1 ELSE 0 END) AS g,"
        " SUM(CASE WHEN operational = 1 THEN 1 ELSE 0 END) AS op"
        " FROM satellite_snapshot WHERE snapshot_date=?", (snapshot_date,)
    ).fetchone()
    return {
        "tracked_cataloged": int(row["c"] or 0),
        "tracked_in_orbit": int(row["o"] or 0),
        "tracked_operational": int(row["op"] or 0),
        "gp_count": int(row["g"] or 0),
        "all_payloads": int(all_count),
        "constellations": int(sats["constellation_id"].nunique()),
    }


def plane_analysis(conn, gap_deg: float = 1.5, min_size: int = 4) -> dict:
    """基于最新 GP 的 RAAN 对在轨卫星做轨道面聚类。

    只使用"最新快照中带 GP 数据"的卫星，避免 GP 缺失时混入历史轨道面数据。
    """
    from .orbit import assign_planes

    snap = conn.execute("SELECT MAX(snapshot_date) AS d FROM satellite_snapshot").fetchone()
    if not snap or not snap["d"]:
        return {}
    df = pd.read_sql_query(
        """SELECT s.sat_id, s.constellation_id,
                  COALESCE(s.inc_gp, s.inclination) AS inclination, s.raan
           FROM satellite_snapshot s
           WHERE s.snapshot_date = ? AND s.raan IS NOT NULL AND s.decay_date IS NULL""",
        conn, params=(snap["d"],),
    )
    if df.empty:
        return {}
    rows = [
        {
            "sat_id": r.sat_id,
            "constellation_id": r.constellation_id,
            "inclination": float(r.inclination or 0),
            "raan": float(r.raan),
        }
        for r in df.itertuples(index=False)
    ]
    return assign_planes(rows, gap_deg=gap_deg, min_size=min_size)


def source_status(conn) -> list[dict]:
    rows = conn.execute(
        """SELECT source, kind, status, rows, fetched_at, message
           FROM source_run_log
           WHERE id IN (SELECT MAX(id) FROM source_run_log GROUP BY kind)
           ORDER BY kind, source"""
    ).fetchall()
    return [dict(r) for r in rows]


def decay_list(conn, days: int = 30, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        """SELECT norad_id, sat_id, constellation_id, name, decay_epoch, window_days, msg_epoch
           FROM decay_prediction
           WHERE window_days IS NOT NULL AND window_days BETWEEN -0.5 AND ?
           ORDER BY window_days ASC LIMIT ?""",
        (days, limit),
    ).fetchall()
    return [dict(r) for r in rows]
