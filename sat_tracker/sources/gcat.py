"""GCAT（Jonathan McDowell 的 General Catalog）数据源：运营/失效/再入状态。

GCAT 的 satcat.tsv 约 19 MB、7 万行，包含每颗卫星的 Status 字段：
- O / OX  : 运营中（operational）
- R / DK  : 已再入 / 已衰减
- L / N / D / AR / DSO ... : 失效、丢失、非运营等

我们用 Status 给"在轨"卫星补充「运营中 / 失效」二分类，这是 SATCAT 的
OPS_STATUS_CODE 无法提供的粒度。

限流：静态大文件，默认 10 秒间隔、每日最多 3 次，按日缓存 gzip。
"""
from __future__ import annotations

import gzip
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from ..config import RAW_DIR, load_sources
from ..net import RateLimitedError, RateLimiter, fetch

HOST = "planet4589.org"
DEFAULT_URL = "https://planet4589.org/space/gcat/tsv/cat/satcat.tsv"
LAUNCH_URL = "https://planet4589.org/space/gcat/tsv/launch/launch.tsv"
GCAT_DIR = RAW_DIR / "gcat"

OPERATIONAL = {"O", "OX"}
DECAYED = {"R", "DK", "D", "R?"}


def _cfg() -> dict:
    cfg = load_sources()
    base = {
        "min_interval_s": 10,
        "daily_max_requests": 3,
        "timeout_s": 240,
        "keep_days": 14,
        "url": DEFAULT_URL,
    }
    return {**base, **cfg.get("sources", {}).get("gcat", {}),
            "user_agent": cfg.get("user_agent", "sat-tracker/1.2")}


def fetch_satcat(force: bool = False, limiter: RateLimiter | None = None) -> tuple[Path | None, dict]:
    """下载（或复用当日缓存）GCAT satcat.tsv，返回 (gzip 路径, meta)。"""
    cfg = _cfg()
    GCAT_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    target = GCAT_DIR / f"satcat-{today}.tsv.gz"
    meta_path = GCAT_DIR / "meta.json"

    if target.exists() and not force:
        return target, {"cached": True, "bytes": target.stat().st_size,
                        "fetched_at": _read_meta(meta_path).get("fetched_at", "")}

    try:
        res = fetch(
            cfg["url"],
            host=HOST,
            min_interval_s=float(cfg["min_interval_s"]),
            daily_max=int(cfg["daily_max_requests"]),
            user_agent=cfg["user_agent"],
            timeout=int(cfg["timeout_s"]),
            limiter=limiter,
        )
        if len(res.body) < 5_000_000:
            raise ValueError(f"GCAT 响应过小：{len(res.body)} 字节")
        target.write_bytes(gzip.compress(res.body))
        meta_path.write_text(json.dumps(
            {"fetched_at": res.fetched_at, "bytes": len(res.body), "url": cfg["url"]},
            ensure_ascii=False, indent=2), encoding="utf-8")
        _prune(int(cfg["keep_days"]))
        return target, {"cached": False, "bytes": len(res.body), "fetched_at": res.fetched_at}
    except RateLimitedError as e:
        prev = _latest()
        if prev:
            return prev, {"cached": True, "stale": True, "error": str(e)}
        return None, {"error": str(e), "blocked": True}
    except Exception as e:  # noqa: BLE001
        prev = _latest()
        if prev:
            return prev, {"cached": True, "stale": True, "error": str(e)}
        return None, {"error": str(e)}


def _latest() -> Path | None:
    files = sorted(GCAT_DIR.glob("satcat-*.tsv.gz"))
    return files[-1] if files else None


def _read_meta(p: Path) -> dict:
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError:
            return {}
    return {}


def _prune(keep_days: int) -> None:
    files = sorted(GCAT_DIR.glob("satcat-*.tsv.gz"))
    for f in files[:-keep_days] if len(files) > keep_days else []:
        f.unlink(missing_ok=True)


def classify(status: str | None) -> str | None:
    """把 GCAT Status 归一为 operational / failed / decayed / unknown。"""
    s = str(status or "").strip().upper()
    if not s:
        return None
    if s in OPERATIONAL:
        return "operational"
    if s in DECAYED:
        return "decayed"
    return "failed"


def parse(path: Path) -> dict[int, dict]:
    """解析 satcat.tsv，返回 {NORAD: {status, status_class, name, ddate}}。"""
    raw = gzip.decompress(path.read_bytes())
    df = pd.read_csv(
        io.BytesIO(raw), sep="\t", low_memory=False,
        usecols=["Satcat", "Name", "Type", "Status", "DDate", "LDate"],
    )
    df["Satcat"] = pd.to_numeric(df["Satcat"], errors="coerce")
    df = df[df["Satcat"].notna()].copy()
    # 只保留载荷（Type 首字符 P），碎片/末级不参与统计
    df = df[df["Type"].astype(str).str.strip().str.startswith("P")]

    out: dict[int, dict] = {}
    for r in df.itertuples(index=False):
        try:
            norad = int(r.Satcat)
        except (TypeError, ValueError):
            continue
        out[norad] = {
            "status": str(r.Status or "").strip(),
            "status_class": classify(r.Status),
            "name": str(r.Name or "").strip(),
            "launch_date": str(r.LDate or "").strip(),
            "decay_date": str(r.DDate or "").strip(),
        }
    return out


def fetch_launch(force: bool = False, limiter: RateLimiter | None = None) -> tuple[Path | None, dict]:
    """下载 GCAT 发射表（含 FailCode），用于标注失败发射。"""
    cfg = _cfg()
    GCAT_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    target = GCAT_DIR / f"launch-{today}.tsv.gz"
    if target.exists() and not force:
        return target, {"cached": True}
    try:
        res = fetch(LAUNCH_URL, host=HOST, min_interval_s=float(cfg["min_interval_s"]),
                    daily_max=int(cfg["daily_max_requests"]),
                    user_agent=cfg["user_agent"], timeout=int(cfg["timeout_s"]), limiter=limiter)
        if len(res.body) < 3_000_000:
            raise ValueError(f"launch.tsv 响应过小：{len(res.body)}")
        target.write_bytes(gzip.compress(res.body))
        return target, {"cached": False, "bytes": len(res.body)}
    except Exception as e:  # noqa: BLE001
        prev = sorted(GCAT_DIR.glob("launch-*.tsv.gz"))
        if prev:
            return prev[-1], {"cached": True, "stale": True, "error": str(e)}
        return None, {"error": str(e)}


def parse_launch_failures(path: Path) -> dict[str, str]:
    """返回 {Launch_Tag: FailCode}，只保留明确失败（排除 '-' 与 'U'）。"""
    df = pd.read_csv(gzip.open(path), sep="\t", low_memory=False)
    df.columns = [c.lstrip("#") for c in df.columns]
    df["Launch_Tag"] = df["Launch_Tag"].astype(str).str.strip()
    df["FailCode"] = df["FailCode"].astype(str).str.strip()
    mask = (~df["FailCode"].isin(["-", "U", "", "nan"])) & df["Launch_Tag"].str.match(r"^\d{4}-\d{3}$")
    return dict(zip(df.loc[mask, "Launch_Tag"], df.loc[mask, "FailCode"]))


def status_by_norad(path: Path | None) -> tuple[dict[int, dict], dict]:
    if path is None:
        return {}, {"records": 0}
    data = parse(path)
    return data, {"records": len(data)}
