"""每日流水线：多源抓取 -> 解析 -> 轨道 -> 入库 -> 导出。

数据源优先级（可在 config/sources.json 调整）：
1. 编目：Space-Track（已配置账号时）> CelesTrak SATCAT > 本地缓存
2. GP：CelesTrak active（1 次请求覆盖全体）> Space-Track 分批查询 > 无
3. 再入预报：Space-Track（可选）
"""
from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import metrics, orbit, normalize
from .config import (
    DB_PATH,
    RAW_DIR,
    ensure_dirs,
    load_registry,
    load_sources,
    load_watchlist,
    utc_today,
)
from .export import export_all
from .net import RateLimitedError, RateLimiter
from .sources import celestrak, gcat, spacetrack
from .store import apply_ingest, connect, init_db, record_source, save_decay, save_recon


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _digest(path: str | Path | None) -> str:
    if not path:
        return ""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def build_recon(df, reg, gcat_data: dict[int, dict]) -> list[dict]:
    """我方编目 vs GCAT 的双源对账（不改数据，只暴露差异）。

    GCAT 侧按名称正则独立计数（不使用我方 NORAD 匹配），避免把覆盖缺口误当成差异。
    """
    import re

    def norm(s: str) -> str:
        return re.sub(r"\s+", " ", str(s or "").strip().upper())

    items = list(gcat_data.values())
    rows = []
    for c in reg.constellations:
        pats = [re.compile(p) for p in (c.gcat_patterns or c.patterns)]
        gmatched = [g for g in items if any(p.match(norm(g.get("name"))) for p in pats)]
        sub = df[df["constellation_id"] == c.id]
        live = sub[sub["decay_date"].isna()]
        ours_op = 0
        for r in live.itertuples(index=False):
            g = gcat_data.get(int(r.norad_id)) if pd.notna(r.norad_id) else None
            if g and g.get("status_class") == "operational":
                ours_op += 1
        rows.append({
            "id": c.id,
            "ours_launched": len(sub),
            "ours_in_orbit": len(live),
            "ours_operational": ours_op,
            "gcat_launched": len(gmatched),
            "gcat_in_orbit": sum(1 for g in gmatched if g.get("status_class") != "decayed"),
            "gcat_operational": sum(1 for g in gmatched if g.get("status_class") == "operational"),
        })
    return rows


def _with_celestrak_alias(df):
    """用最近一份 CelesTrak 编目做名称别名（离线，不产生请求）。"""
    files = sorted((RAW_DIR / "satcat").glob("satcat-*.csv"))
    if not files:
        return df
    try:
        alias_df = normalize.load_satcat(files[-1])
        return normalize.add_name_alias(df, alias_df)
    except Exception as e:  # noqa: BLE001
        print(f"      ⚠ 别名合并失败：{e}")
        return df


def load_catalog(limiter: RateLimiter, force: bool, preferred: str = "auto") -> tuple:
    """返回 (DataFrame, meta)。preferred: auto | celestrak | spacetrack。"""
    cfg = load_sources()
    st_enabled = (
        preferred in ("auto", "spacetrack")
        and cfg.get("sources", {}).get("spacetrack", {}).get("enabled", True)
    )
    errors = []
    if preferred == "spacetrack" and not spacetrack.SpaceTrackClient.is_configured():
        print("      ⚠ 指定了 Space-Track 但未配置账号，回退 CelesTrak")
        st_enabled = False

    if st_enabled and spacetrack.SpaceTrackClient.is_configured():
        print("      尝试 Space-Track 编目 ...")
        try:
            raw_dir = RAW_DIR / "spacetrack"
            raw_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dir / f"satcat-{utc_today()}.json.gz"
            if raw_path.exists() and not force:
                rows = json.loads(gzip.decompress(raw_path.read_bytes()))
                print(f"      使用当日缓存：{len(rows)} 条")
            else:
                client = spacetrack.SpaceTrackClient(limiter)
                rows = client.satcat()
                raw_path.write_bytes(gzip.compress(
                    json.dumps(rows, ensure_ascii=False).encode("utf-8")))
            df = normalize.load_records(spacetrack.to_satcat_records(rows))
            df = _with_celestrak_alias(df)
            print(f"      Space-Track 返回 {len(rows)} 条，载荷 {len(df)} 条")
            return df, {"source": "spacetrack", "rows": len(rows), "fetched_at": _now(),
                        "path": str(raw_path), "cache_date": utc_today(), "stale": False}
        except Exception as e:  # noqa: BLE001  任何异常都回退，保证主流程可用
            errors.append(f"spacetrack: {e}")
            print(f"      ⚠ Space-Track 失败：{e}")
    else:
        errors.append("spacetrack: 未配置账号")

    print("      回退 CelesTrak SATCAT ...")
    path, meta = celestrak.fetch_satcat(force=force, limiter=limiter)
    df = normalize.load_satcat(path)
    meta = dict(meta)
    meta["source"] = "celestrak"
    meta["path"] = str(path)
    meta["errors"] = errors
    return df, meta


def load_gp(df, limiter: RateLimiter, force: bool) -> tuple[dict, dict]:
    """获取 GP 并计算轨道信息，返回 ({sat_id: orbit}, meta)。"""
    cfg = load_sources().get("gp", {})
    preferred = cfg.get("preferred", "auto")

    by_norad = {
        int(r.norad_id): {
            "sat_id": r.sat_id,
            "constellation_id": r.constellation_id,
            "name": r.name,
            "intl_designator": r.intl_designator,
        }
        for r in df.itertuples(index=False)
        if r.constellation_id is not None and not pd.isna(r.norad_id)
    }
    tracked_ids = list(by_norad.keys())

    records: list[dict] = []
    source = ""
    meta: dict = {}

    if preferred in ("auto", "celestrak"):
        path, gp_meta = celestrak.fetch_gp(force=force, limiter=limiter)
        if path:
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.suffix.lower() == ".tle":
                records = orbit.parse_tle(text)
                source = "celestrak-gp"
            else:
                records = orbit.parse_omm_csv(text)
                source = "celestrak-omm"
            meta = dict(gp_meta, source=source, path=str(path), records=len(records))
            print(f"      CelesTrak GP: {len(records)} 条（{source}）")
        else:
            print(f"      ⚠ CelesTrak GP 不可用：{gp_meta.get('error', 'unknown')}")

    if not records and preferred in ("auto", "spacetrack") and spacetrack.SpaceTrackClient.is_configured():
        try:
            client = spacetrack.SpaceTrackClient(limiter)
            rows = client.gp_for_ids(tracked_ids, chunk=100, max_chunks=10)
            records = [
                {**r, "eccentricity": float(r.get("ECCENTRICITY") or 0)}
                for r in spacetrack.to_gp_records(rows)
            ]
            # 统一字段名
            records = [
                {
                    "norad_id": int(r["NORAD_CAT_ID"]),
                    "name": r.get("OBJECT_NAME") or "",
                    "epoch": r.get("EPOCH") or "",
                    "inclination": float(r["INCLINATION"]),
                    "raan": float(r["RA_OF_ASC_NODE"]),
                    "eccentricity": float(r["ECCENTRICITY"]),
                    "mean_motion": float(r["MEAN_MOTION"]),
                    "source": "spacetrack-gp",
                }
                for r in records
                if r.get("MEAN_MOTION") and r.get("RA_OF_ASC_NODE") is not None
            ]
            source = "spacetrack-gp"
            meta = {"source": source, "records": len(records), "calls": client.calls}
            print(f"      Space-Track GP: {len(records)} 条（{client.calls} 次请求）")
        except Exception as e:  # noqa: BLE001
            print(f"      ⚠ Space-Track GP 失败：{e}")

    if not records:
        return {}, {"source": None, "records": 0, "error": "GP 不可用"}

    gp, conflicts = orbit.summarize_gp(records, by_norad)
    for sid, item in gp.items():
        item.setdefault("source", source)
    meta["matched"] = len(gp)
    meta["identity_conflicts"] = conflicts
    return gp, meta


def run(force: bool = False, do_export: bool = True, source: str = "auto") -> dict:
    ensure_dirs()
    reg = load_registry()
    limiter = RateLimiter()
    t0 = datetime.now(timezone.utc)
    snapshot_date = utc_today()

    print("[1/6] 获取编目数据 ...")
    df, cat_meta = load_catalog(limiter, force, preferred=source)
    df = normalize.assign_constellations(df, reg)
    matched = int(df["constellation_id"].notna().sum())
    print(f"      载荷 {len(df)} 条，命中星座 {matched} 条，来源 {cat_meta.get('source')}")

    conn = connect()
    init_db(conn, reg)

    # 降级缓存不冒充今日快照：只记录状态并沿用上一份快照（E03）
    if cat_meta.get("stale"):
        record_source(conn, snapshot_date, cat_meta.get("source") or "unknown", "satcat",
                      "stale", len(df), cat_meta.get("fetched_at", ""),
                      json.dumps({"cache_date": cat_meta.get("cache_date"),
                                  "error": cat_meta.get("error"),
                                  "errors": cat_meta.get("errors", [])}, ensure_ascii=False))
        print(f"      ⚠ 编目来自缓存（{cat_meta.get('cache_date')}），本次不写入新快照")
        result = {"stale": True, "catalog": cat_meta, "gp": {}, "decay": 0}
        if do_export:
            exp = export_all(reg)
            result["export"] = exp
        return result

    print("[2/6] 获取 GP 轨道数据 ...")
    gp, gp_meta = load_gp(df, limiter, force)
    print(f"      匹配 {len(gp)} 颗，来源 {gp_meta.get('source') or '无'}"
          f"（身份冲突 {gp_meta.get('identity_conflicts', 0)}）")

    print("[3/6] 获取 GCAT 运营状态 ...")
    gcat_data: dict[int, dict] = {}
    gcat_meta: dict = {"records": 0}
    gpath = None
    if load_sources().get("sources", {}).get("gcat", {}).get("enabled", True):
        try:
            gpath, gmeta = gcat.fetch_satcat(force=force, limiter=limiter)
            gcat_data, gcat_meta = gcat.status_by_norad(gpath)
            gcat_meta.update(gmeta)
            print(f"      GCAT：{gcat_meta['records']} 条状态记录")
        except Exception as e:  # noqa: BLE001
            print(f"      ⚠ GCAT 不可用：{e}")
    else:
        print("      跳过（配置中已禁用）")

    recon_rows = build_recon(df, reg, gcat_data)

    # 失败发射（GCAT launch.tsv 的 FailCode，排除 '-' 与 'U'）
    failures: dict[str, str] = {}
    lpath = None
    if load_sources().get("sources", {}).get("gcat", {}).get("enabled", True):
        try:
            lpath, lmeta = gcat.fetch_launch(force=force, limiter=limiter)
            if lpath:
                failures = gcat.parse_launch_failures(lpath)
                print(f"      GCAT 失败发射标记：{len(failures)} 次（历史全部）")
        except Exception as e:  # noqa: BLE001
            print(f"      ⚠ GCAT 发射表不可用：{e}")

    print("[4/6] 写入数据库 ...")
    stats = apply_ingest(
        conn, df, reg, snapshot_date,
        fetched_at=cat_meta.get("fetched_at") or "",
        raw_path=cat_meta.get("path", ""),
        extra_norads={int(w["norad"]) for w in load_watchlist() if w.get("norad")},
        gp=gp,
        gcat=gcat_data,
        failures=failures,
        source_name=f"{cat_meta.get('source')}-satcat",
    )
    stats["stale"] = False
    stats["cache_date"] = cat_meta.get("cache_date")
    stats["id_conflicts"] = int(df.attrs.get("id_conflicts", 0))
    stats["gp_identity_conflicts"] = int(gp_meta.get("identity_conflicts", 0))
    conn.execute("UPDATE ingest SET message=? WHERE id=(SELECT MAX(id) FROM ingest)",
                 (json.dumps(stats, ensure_ascii=False),))
    conn.commit()
    save_recon(conn, snapshot_date, recon_rows)
    record_source(conn, snapshot_date, cat_meta.get("source") or "unknown", "satcat",
                  "ok" if cat_meta.get("source") else "error",
                  len(df), cat_meta.get("fetched_at", ""),
                  json.dumps(cat_meta.get("errors", []), ensure_ascii=False),
                  observed_at=cat_meta.get("fetched_at", ""),
                  sha256=_digest(cat_meta.get("path")))
    gp_status = "ok" if gp and not gp_meta.get("error") else ("cached" if gp else "error")
    record_source(conn, snapshot_date, gp_meta.get("source") or "none", "gp",
                  gp_status, len(gp), _now(),
                  json.dumps({"error": gp_meta.get("error", ""),
                              "identity_conflicts": gp_meta.get("identity_conflicts", 0)},
                             ensure_ascii=False),
                  observed_at=gp_meta.get("fetched_at", _now()),
                  sha256=_digest(gp_meta.get("path")))
    record_source(conn, snapshot_date, "gcat", "gcat",
                  "ok" if gcat_data else "error", len(gcat_data), _now(),
                  gcat_meta.get("error", ""),
                  observed_at=gcat_meta.get("fetched_at", _now()),
                  sha256=_digest(gpath))
    record_source(conn, snapshot_date, "gcat", "gcat_launch",
                  "ok" if failures else "error", len(failures), _now(),
                  "", observed_at=_now(), sha256=_digest(lpath))
    print(f"      快照 {snapshot_date}，写入 {stats['tracked']} 颗（GP {stats['gp_matched']} 颗）")

    print("[5/6] 再入预报 ...")
    decay_n = 0
    if spacetrack.SpaceTrackClient.is_configured():
        try:
            decay_cfg = load_sources().get("decay", {})
            client = spacetrack.SpaceTrackClient(limiter)
            rows = client.decay_predictions(limit=int(decay_cfg.get("limit", 800)))
            sat_by_norad = {
                int(r.norad_id): {"sat_id": r.sat_id, "constellation_id": r.constellation_id,
                                  "name": r.name}
                for r in df.itertuples(index=False)
                if not pd.isna(r.norad_id)
            }
            decay_n = save_decay(conn, rows, sat_by_norad,
                                 window_days=float(decay_cfg.get("days_ahead", 30)))
            record_source(conn, snapshot_date, "spacetrack", "decay", "ok", decay_n, _now())
            print(f"      {decay_n} 条预报（窗口 {decay_cfg.get('days_ahead', 30)} 天）")
        except Exception as e:  # noqa: BLE001
            record_source(conn, snapshot_date, "spacetrack", "decay", "error", 0, _now(), str(e))
            print(f"      ⚠ 再入预报失败：{e}")
    else:
        print("      跳过（未配置 Space-Track 账号）")

    result = {"ingest": stats, "catalog": cat_meta, "gp": gp_meta, "decay": decay_n}
    if do_export:
        print("[6/6] 计算指标并导出 ...")
        exp = export_all(reg)
        result["export"] = exp
        q = exp["quality"]
        print(f"      导出 {len(exp['files'])} 个文件，质量 ok={q['ok']} warn={q['warn']} fail={q['fail']}")

    result["elapsed_s"] = round((datetime.now(timezone.utc) - t0).total_seconds(), 1)
    print(f"完成，用时 {result['elapsed_s']}s")
    return result
