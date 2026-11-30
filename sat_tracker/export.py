"""导出前端所需的 JSON 数据。"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone

import pandas as pd

from . import metrics
from .config import (
    EXPORT_DIR,
    Registry,
    load_registry,
    load_sources,
    load_watchlist,
    utc_now_iso,
)
from .quality import run_checks
from .sources.celestrak import SATCAT_URL
from .store import connect, init_db


def _clean(obj):
    """把 NaN / Inf / pandas NA 转成 null，保证输出严格合法 JSON。"""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    return obj


def _write(name: str, obj) -> int:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    p = EXPORT_DIR / name
    text = json.dumps(_clean(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    p.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


def _latest_snapshot(conn) -> str:
    row = conn.execute("SELECT MAX(snapshot_date) AS d FROM satellite_snapshot").fetchone()
    if not row or not row["d"]:
        raise RuntimeError("数据库为空，请先运行 ingest")
    return row["d"]


def export_all(reg: Registry | None = None) -> dict:
    reg = reg or load_registry()
    conn = connect()
    init_db(conn, reg)

    snapshot_date = _latest_snapshot(conn)
    today = date.fromisoformat(snapshot_date)
    sats = metrics.load_tracked(conn)
    all_sats = metrics.load_all(conn)
    orbit = metrics.load_latest_orbit(conn, snapshot_date)

    watch = load_watchlist()
    summary = metrics.constellation_summary(sats, orbit, reg, today)
    raan = metrics.raan_histogram(orbit, reg, bins=72)
    for row in summary:
        info = raan.get(row["id"], {"hist": [0] * 72, "n": 0, "bin_deg": 5.0})
        row["raan_hist"] = info["hist"]
        row["raan_n"] = info["n"]
        row["raan_bin_deg"] = info["bin_deg"]

    daily = metrics.daily_series(sats, reg, reg.start_date, today)
    monthly = metrics.monthly_series(sats, reg, today)
    shells = metrics.shell_points(orbit, reg)
    batch = metrics.batches(conn, reg)
    index = metrics.satellite_index(sats, orbit)
    watch_list = metrics.watchlist_details(watch, all_sats, orbit, today)
    gstats = metrics.global_stats(conn, sats, snapshot_date, all_count=len(all_sats))
    sources = metrics.source_status(conn)
    decay_days = int(load_sources().get("decay", {}).get("days_ahead", 30))
    decays = metrics.decay_list(conn, days=decay_days)
    decay_total = int(conn.execute("SELECT COUNT(*) AS n FROM decay_prediction").fetchone()["n"])
    recon = [dict(r) for r in conn.execute(
        "SELECT * FROM recon WHERE run_date=(SELECT MAX(run_date) FROM recon) ORDER BY ours_launched DESC"
    ).fetchall()]

    fail_map = {
        r["constellation_id"]: int(r["n"])
        for r in conn.execute(
            "SELECT constellation_id, COUNT(*) AS n FROM launch"
            " WHERE fail_code IS NOT NULL GROUP BY constellation_id"
        ).fetchall()
    }
    for row in summary:
        row["failed_launches"] = fail_map.get(row["id"], 0)

    ing = conn.execute("SELECT * FROM ingest ORDER BY id DESC LIMIT 1").fetchone()
    ing_msg = {}
    if ing and ing["message"]:
        try:
            ing_msg = json.loads(ing["message"])
        except json.JSONDecodeError:
            ing_msg = {}
    # 当前来源的编目总数（而不是本地累计登记数，避免多源并集造成数字虚高）
    if ing and ing["rows"]:
        gstats["all_payloads"] = int(ing["rows"])

    all_payloads = len(all_sats)
    quality = run_checks(conn, sats, orbit, reg, snapshot_date, all_payloads, today)

    source_row = next((s for s in sources if s["kind"] == "satcat"), None)
    source_is_st = bool(source_row and "spacetrack" in str(source_row["source"]))
    stale = bool((source_row and source_row["status"] != "ok") or ing_msg.get("stale"))
    fetched_at = (ing["fetched_at"] if ing else None) or ""
    data_age_hours = None
    if fetched_at:
        try:
            dt = datetime.strptime(fetched_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            data_age_hours = round((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 1)
        except ValueError:
            data_age_hours = None

    meta = {
        "generated_at": utc_now_iso(),
        "method_version": reg.method_version,
        "snapshot_date": snapshot_date,
        "catalog_last_launch": sats["launch_date"].max().strftime("%Y-%m-%d"),
        "source": {
            "name": source_row["source"] if source_row else "CelesTrak SATCAT",
            "url": ("https://www.space-track.org/basicspacedata/query/class/satcat"
                    if source_is_st else SATCAT_URL),
            "fetched_at": fetched_at or None,
            "cache_date": ing_msg.get("cache_date"),
            "stale": stale,
        },
        "data_age_hours": data_age_hours,
        "decay_counts": {
            "collected": decay_total,
            "in_window": len(decays),
            "window_days": decay_days,
        },
        "sources": sources,
        "global": gstats,
        "constellations": [c.to_public() for c in reg.constellations],
        "quality": quality["summary"],
    }

    sizes = {
        "meta.json": _write("meta.json", meta),
        "summary.json": _write("summary.json", {
            "generated_at": meta["generated_at"],
            "snapshot_date": snapshot_date,
            "constellations": summary,
            "watchlist": watch_list,
        }),
        "series_daily.json": _write("series_daily.json", daily),
        "series_monthly.json": _write("series_monthly.json", monthly),
        "shells.json": _write("shells.json", shells),
        "batches.json": _write("batches.json", batch),
        "satellites.json": _write("satellites.json", index),
        "quality.json": _write("quality.json", quality),
        "sources.json": _write("sources.json", sources),
        "decays.json": _write("decays.json", decays),
        "recon.json": _write("recon.json", recon),
    }

    # 单文件快照：供 ?snap=1 同步加载（截图/离线演示，避免异步渲染时序问题）
    bundle = {
        "generated_at": meta["generated_at"],
        "meta": meta,
        "summary": {
            "generated_at": meta["generated_at"],
            "snapshot_date": snapshot_date,
            "constellations": summary,
            "watchlist": watch_list,
        },
        "series_daily": daily,
        "series_monthly": monthly,
        "shells": shells,
        "batches": batch,
        "quality": quality,
        "sources": sources,
        "decays": decays,
        "recon": recon,
        "satellites": index,
    }
    sizes["all.json"] = _write("all.json", bundle)
    return {"snapshot_date": snapshot_date, "files": sizes, "quality": quality["summary"]}


if __name__ == "__main__":
    print(json.dumps(export_all(), ensure_ascii=False, indent=2))
