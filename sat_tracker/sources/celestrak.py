"""CelesTrak 数据源：SATCAT 全量编目 + GP（TLE）分组数据。

限流策略（见 config/sources.json）：
- 每个主机最小请求间隔默认 6 秒（CelesTrak 官方要求 >= 2 秒）；
- 每日最多 10 次请求；
- 当天已有缓存时直接复用，不产生请求；
- 命中 403/429 进入 1 小时冷却，并回退到最近一份缓存。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..config import RAW_DIR, load_sources
from ..net import RateLimitedError, RateLimiter, fetch

HOST = "celestrak.org"
BASE = "https://celestrak.org"
SATCAT_URL = f"{BASE}/pub/satcat.csv"
GP_URL = BASE + "/NORAD/elements/gp.php?GROUP={group}&FORMAT=csv"

SATCAT_DIR = RAW_DIR / "satcat"
GP_DIR = RAW_DIR / "gp"


def _source_cfg() -> dict:
    cfg = load_sources()
    return {
        **{"min_interval_s": 6, "daily_max_requests": 10, "timeout_s": 150},
        **cfg.get("sources", {}).get("celestrak", {}),
        "user_agent": cfg.get("user_agent", "sat-tracker/1.1"),
    }


def _meta_path(directory: Path) -> Path:
    return directory / "meta.json"


def _read_meta(directory: Path) -> dict:
    p = _meta_path(directory)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def _write_meta(directory: Path, meta: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    _meta_path(directory).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _latest(directory: Path, pattern: str) -> Path | None:
    files = sorted(directory.glob(pattern))
    return files[-1] if files else None


def _latest_gp() -> Path | None:
    """GP 缓存可能同时存在 .csv（OMM）与历史 .tle，取最新一份。"""
    files = [p for p in GP_DIR.glob("gp-*") if p.suffix.lower() in (".csv", ".tle")]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def _cache_date(path: Path) -> str:
    """从文件名 satcat-2026-11-30[.HHMMSS].csv 提取日期。"""
    name = path.name
    parts = name.split("-", 1)[1] if "-" in name else name
    return parts[:10]


def _cached_download(
    url: str,
    directory: Path,
    filename: str,
    *,
    force: bool,
    min_bytes: int,
    limiter: RateLimiter | None = None,
) -> tuple[Path | None, dict]:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    cfg = _source_cfg()
    meta = _read_meta(directory)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if target.exists() and not force:
        return target, {
            "cached": True,
            "stale": _cache_date(target) != today,
            "cache_date": _cache_date(target),
            "fetched_at": meta.get("fetched_at", ""),
            "bytes": target.stat().st_size,
        }

    # 强制刷新时先归档旧文件，保证原始层不可变（E10）
    if force and target.exists():
        stamp = datetime.now(timezone.utc).strftime("%H%M%S")
        target.rename(target.with_name(f"{target.stem}.{stamp}{target.suffix}"))

    etag = meta.get("etag") if target.exists() else None
    try:
        res = fetch(
            url,
            host=HOST,
            min_interval_s=float(cfg["min_interval_s"]),
            daily_max=int(cfg["daily_max_requests"]),
            user_agent=cfg["user_agent"],
            timeout=int(cfg["timeout_s"]),
            limiter=limiter,
            etag=etag,
        )
        if res.status == 304 and target.exists():
            return target, {"cached": True, "not_modified": True, "stale": False,
                            "cache_date": _cache_date(target),
                            "fetched_at": meta.get("fetched_at", "")}
        if len(res.body) < min_bytes:
            raise ValueError(f"响应过小（{len(res.body)} 字节），疑似异常页")
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(res.body)
        tmp.replace(target)
        meta = {
            "fetched_at": res.fetched_at,
            "etag": res.etag,
            "bytes": len(res.body),
            "url": url,
            "cache_date": today,
        }
        _write_meta(directory, meta)
        return target, {"cached": False, "stale": False, **meta}
    except RateLimitedError as e:
        prev = _latest_gp() if directory == GP_DIR else _latest(directory, "*.csv")
        if prev:
            return prev, {"cached": True, "stale": _cache_date(prev) != today,
                          "cache_date": _cache_date(prev),
                          "error": str(e), "fetched_at": meta.get("fetched_at", "")}
        raise
    except Exception as e:  # noqa: BLE001  降级到最近缓存
        prev = _latest_gp() if directory == GP_DIR else _latest(directory, "*.csv")
        if prev:
            return prev, {"cached": True, "stale": _cache_date(prev) != today,
                          "cache_date": _cache_date(prev),
                          "error": str(e), "fetched_at": meta.get("fetched_at", "")}
        raise RuntimeError(f"CelesTrak 下载失败且无缓存: {e}") from e


def fetch_satcat(force: bool = False, limiter: RateLimiter | None = None) -> tuple[Path, dict]:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path, meta = _cached_download(
        SATCAT_URL, SATCAT_DIR, f"satcat-{today}.csv",
        force=force, min_bytes=1_000_000, limiter=limiter,
    )
    if path is None:
        raise RuntimeError("SATCAT 不可用")
    return path, meta


def fetch_gp(group: str | None = None, force: bool = False,
             limiter: RateLimiter | None = None) -> tuple[Path | None, dict]:
    """下载 GP（OMM CSV 格式）；active 组包含全部在编目目标。

    使用 FORMAT=csv 而非 tle：TLE 的 5 位编号已耗尽，新对象只以 OMM 提供（E01）。
    """
    group = group or load_sources().get("gp", {}).get("celestrak_group", "active")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        return _cached_download(
            GP_URL.format(group=group), GP_DIR, f"gp-{group}-{today}.csv",
            force=force, min_bytes=300_000, limiter=limiter,
        )
    except RateLimitedError as e:
        return None, {"error": str(e), "blocked": True}
