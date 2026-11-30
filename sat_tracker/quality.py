"""数据质量检查。"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pandas as pd

from .config import Registry


def _check(cid: str, name: str, level: str, value, message: str) -> dict:
    return {"id": cid, "name": name, "level": level, "value": value, "message": message}


def run_checks(conn, sats: pd.DataFrame, orbit: pd.DataFrame, reg: Registry,
               snapshot_date: str, all_payloads: int, today: date) -> dict:
    checks: list[dict] = []

    # 1. 数据新鲜度：以实际下载时间判断，而不是"最近一次发射"（E03）
    ing = conn.execute("SELECT * FROM ingest ORDER BY id DESC LIMIT 1").fetchone()
    msg: dict = {}
    if ing and ing["message"]:
        try:
            msg = json.loads(ing["message"])
        except json.JSONDecodeError:
            msg = {}
    age_h = None
    if ing and ing["fetched_at"]:
        try:
            dt = datetime.strptime(ing["fetched_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            age_h = round((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 1)
        except ValueError:
            age_h = None
    stale = bool(msg.get("stale"))
    level = "fail" if stale else ("ok" if age_h is not None and age_h <= 30 else "warn")
    checks.append(_check(
        "source_age", "数据新鲜度", level,
        age_h if age_h is not None else -1,
        f"最近一次成功采集距今 {age_h} 小时" + ("（当前为降级缓存，未写入新快照）" if stale else "")
    ))

    # 1b. 身份冲突（同一 sat_id 对应不同 NORAD/发射编号）
    conflicts = int(msg.get("id_conflicts", 0))
    checks.append(_check(
        "id_conflicts", "身份冲突", "ok" if conflicts == 0 else "warn",
        conflicts, f"检测到 {conflicts} 个 sat_id 身份冲突（已隔离，取首条）"))

    # 2. 追踪规模 vs 上一次快照
    prev = conn.execute(
        "SELECT snapshot_date, COUNT(*) AS n FROM satellite_snapshot"
        " WHERE snapshot_date < ? GROUP BY snapshot_date ORDER BY snapshot_date DESC LIMIT 1",
        (snapshot_date,),
    ).fetchone()
    cur_n = len(sats)
    if prev and prev["n"]:
        ratio = cur_n / prev["n"]
        delta = cur_n - prev["n"]
        level = "ok" if abs(ratio - 1) <= 0.02 else "warn"
        checks.append(_check(
            "count_delta", "追踪数量变化", level, delta,
            f"本次 {cur_n} 颗，上次 {prev['n']} 颗（{prev['snapshot_date']}），变化 {delta:+d}"))
    else:
        checks.append(_check("count_delta", "追踪数量变化", "ok", cur_n,
                             f"首次快照，共 {cur_n} 颗"))

    # 3. 有效期逻辑
    bad = sats[(sats["decay_date"].notna()) & (sats["decay_date"] < sats["launch_date"])]
    checks.append(_check(
        "date_order", "日期逻辑", "ok" if bad.empty else "fail", len(bad),
        f"衰减早于发射的记录 {len(bad)} 条"))

    # 4. NORAD 重复
    dup = sats[sats["norad_id"].notna()].groupby("norad_id").size()
    dup_n = int((dup > 1).sum())
    checks.append(_check(
        "dup_norad", "NORAD 编号重复", "ok" if dup_n == 0 else "warn", dup_n,
        f"重复 NORAD 编号 {dup_n} 个"))

    # 5. 在轨卫星轨道根数完整性
    miss = int(orbit["alt_mean"].isna().sum()) if len(orbit) else 0
    pct = round(miss / len(orbit) * 100, 2) if len(orbit) else 0
    checks.append(_check(
        "orbit_missing", "在轨轨道根数缺失", "ok" if pct < 1 else "warn", pct,
        f"{miss} 颗在轨卫星缺少高度信息（{pct}%）"))

    # 5b. GP 覆盖率（轨道面分析依赖 GP）
    gp_n = int(orbit["alt_gp"].notna().sum()) if len(orbit) else 0
    live_n = int(sats["decay_date"].isna().sum()) if len(sats) else 0
    gp_pct = round(gp_n / live_n * 100, 1) if live_n else 0
    checks.append(_check(
        "gp_coverage", "GP 轨道数据覆盖率",
        "ok" if gp_pct >= 90 else "warn",
        gp_pct, f"{gp_n} / {live_n} 颗在轨卫星有 GP 数据（{gp_pct}%）"))

    # 5c. GCAT 运营状态覆盖率
    live_mask = orbit["decay_date"].isna() if "decay_date" in orbit.columns else pd.Series(True, index=orbit.index)
    live_n = int(live_mask.sum()) if len(orbit) else 0
    gcat_n = int((orbit["operational"].notna() & live_mask).sum()) if "operational" in orbit.columns and len(orbit) else 0
    gcat_pct = round(gcat_n / live_n * 100, 1) if live_n else 0
    checks.append(_check(
        "gcat_coverage", "运营状态覆盖率",
        "ok" if gcat_pct >= 85 else "warn",
        gcat_pct, f"{gcat_n} / {live_n} 颗在轨卫星有 GCAT 运营状态（{gcat_pct}%）"))

    # 5d. 再入预报更新状态（失败时沿用旧数据需明确提示）
    dlog = conn.execute(
        "SELECT status, rows, fetched_at FROM source_run_log WHERE kind='decay' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if dlog:
        dn = int(conn.execute("SELECT COUNT(*) AS c FROM decay_prediction").fetchone()["c"])
        ok = dlog["status"] == "ok"
        checks.append(_check(
            "decay_source", "再入预报更新", "ok" if ok else "warn",
            dn, f"最近一次更新{'成功' if ok else '失败'}；库中保留 {dn} 条旧预报"))

    # 6. 星座匹配覆盖率（全部载荷中有多少被纳入追踪）
    cov = round(len(sats) / all_payloads * 100, 2) if all_payloads else 0
    checks.append(_check(
        "coverage", "星座覆盖率", "ok", cov,
        f"已追踪 {len(sats)} / 全库载荷 {all_payloads} 颗（{cov}%）"))

    # 7. 编目缺口：近 30 天发射批次的平均单批数量异常
    recent = sats[sats["launch_date"] > pd.Timestamp(today) - pd.Timedelta(days=30)]
    if not recent.empty:
        sizes = recent.groupby("launch_key").size()
        tiny = int((sizes < 2).sum())
        checks.append(_check(
            "batch_size", "近期批次完整性", "ok" if tiny == 0 else "warn", int(sizes.size),
            f"近 30 天 {sizes.size} 个发射批次，其中 {tiny} 个批次仅 1 颗（可能编目未完成）"))

    # 8. 事件流
    ev = conn.execute(
        "SELECT event_type, COUNT(*) AS n FROM event WHERE event_date >= ? GROUP BY event_type",
        (str(pd.Timestamp(today) - pd.Timedelta(days=30))[:10],),
    ).fetchall()
    checks.append(_check(
        "events", "近 30 天事件", "ok", {r["event_type"]: r["n"] for r in ev},
        "、".join(f"{r['event_type']} {r['n']}" for r in ev) or "无事件"))

    summary = {"ok": 0, "warn": 0, "fail": 0}
    for c in checks:
        summary[c["level"]] += 1
    summary["passed"] = summary["fail"] == 0
    return {"snapshot_date": snapshot_date, "checks": checks, "summary": summary}
