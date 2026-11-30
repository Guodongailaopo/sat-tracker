"""SATCAT 原始数据解析与星座归属。"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pandas as pd

from .config import Constellation, Registry

COLUMN_MAP = {
    "OBJECT_NAME": "name",
    "OBJECT_ID": "intl_designator",
    "NORAD_CAT_ID": "norad_id",
    "OBJECT_TYPE": "object_type",
    "OPS_STATUS_CODE": "ops_status",
    "OWNER": "owner",
    "LAUNCH_DATE": "launch_date",
    "LAUNCH_SITE": "launch_site",
    "DECAY_DATE": "decay_date",
    "PERIOD": "period",
    "INCLINATION": "inclination",
    "APOGEE": "apogee",
    "PERIGEE": "perigee",
    "RCS": "rcs",
}

_WS = re.compile(r"\s+")


def norm_name(name: str) -> str:
    return _WS.sub(" ", str(name).strip().upper())


_COSPAR_RE = re.compile(r"^\d{4}-\d{3}[A-Z]{1,3}$")


def launch_key_of(intl_designator: str | None) -> str | None:
    """COSPAR 前 8 位即一次发射，如 2026-104AB -> 2026-104。

    严格校验完整编号格式，拒绝 ABCD-XYZB 这类脏值（审查 E05）。
    """
    if not intl_designator:
        return None
    s = str(intl_designator).strip().upper()
    if not _COSPAR_RE.match(s):
        return None
    return s[:8]


def _to_date(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, errors="coerce", utc=False).dt.date


def load_satcat(path: Path) -> pd.DataFrame:
    """读取 SATCAT CSV，只保留载荷（PAY），并补齐派生字段。"""
    df = pd.read_csv(path, low_memory=False)
    missing = [c for c in COLUMN_MAP if c not in df.columns]
    if missing:
        raise ValueError(f"SATCAT 缺少字段: {missing}")
    return prepare(df)


def load_records(rows: list[dict]) -> pd.DataFrame:
    """从 Space-Track 的 JSON 记录构建同构 DataFrame。"""
    if not rows:
        raise ValueError("空记录")
    df = pd.DataFrame(rows)
    missing = [c for c in COLUMN_MAP if c not in df.columns]
    if missing:
        raise ValueError(f"记录缺少字段: {missing}")
    return prepare(df)


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """把列名统一为内部字段，过滤载荷，生成 sat_id / launch_key / 高度。"""
    df = df[list(COLUMN_MAP)].rename(columns=COLUMN_MAP).copy()
    df["object_type"] = df["object_type"].astype(str).str.strip()
    df = df[df["object_type"] == "PAY"].copy()

    df["name"] = df["name"].astype(str).str.strip()
    df["norm_name"] = df["name"].map(norm_name)
    df["intl_designator"] = df["intl_designator"].fillna("").astype(str).str.strip()
    df["norad_id"] = pd.to_numeric(df["norad_id"], errors="coerce").astype("Int64")
    df["launch_date"] = _to_date(df["launch_date"])
    df["decay_date"] = _to_date(df["decay_date"])
    df = df[df["launch_date"].notna()].copy()

    for col in ("apogee", "perigee", "inclination", "period"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df["alt_mean"] = (df["apogee"] + df["perigee"]) / 2.0
    df["launch_key"] = df["intl_designator"].map(launch_key_of)

    # 主键优先用 COSPAR（稳定），缺失时退回 NORAD
    sat_id = df["intl_designator"].where(df["intl_designator"] != "", None)
    df["sat_id"] = [
        s if s else (f"N{int(n)}" if pd.notna(n) else None)
        for s, n in zip(sat_id, df["norad_id"])
    ]
    df["id_kind"] = ["cospar" if s else "norad" for s in sat_id]

    # 同一 sat_id 若对应不同 NORAD/发射编号，视为身份冲突并隔离（E05）
    dup = df[df["sat_id"].notna() & df.duplicated("sat_id", keep=False)]
    conflicts = 0
    if len(dup):
        grouped = dup.groupby("sat_id").agg(
            n_norad=("norad_id", "nunique"),
            n_desig=("intl_designator", "nunique"),
        )
        conflicts = int(((grouped["n_norad"] > 1) | (grouped["n_desig"] > 1)).sum())

    df = df[df["sat_id"].notna()].drop_duplicates(subset=["sat_id"], keep="first")
    df.attrs["id_conflicts"] = conflicts
    return df.reset_index(drop=True)


def add_name_alias(df: pd.DataFrame, alias_df: pd.DataFrame) -> pd.DataFrame:
    """用另一份编目的名称做别名，解决 Space-Track 与 CelesTrak 命名不一致。

    关键约束（E05）：只有 COSPAR 兼容（相同或其一为空）时才采用别名，
    避免同一 NORAD 对应不同发射编号时被错误合并。
    """
    df = df.copy()
    a = alias_df.dropna(subset=["norad_id"]).drop_duplicates(subset=["norad_id"])
    alias = a[["norad_id", "norm_name", "intl_designator"]].rename(columns={
        "norm_name": "alias_norm", "intl_designator": "alias_cospar",
    })
    merged = df.merge(alias, on="norad_id", how="left")
    same = (
        merged["alias_cospar"].isna()
        | (merged["alias_cospar"].astype(str).str.strip() == "")
        | (merged["intl_designator"].astype(str).str.strip() == "")
        | (merged["intl_designator"].astype(str).str.strip()
           == merged["alias_cospar"].astype(str).str.strip())
    )
    merged["alias_norm"] = merged["alias_norm"].where(same)
    merged = merged.drop(columns=["alias_cospar"])
    return merged


def assign_constellations(df: pd.DataFrame, reg: Registry) -> pd.DataFrame:
    """按名称正则把载荷映射到星座；按配置顺序先到先得。"""
    df = df.copy()
    df["constellation_id"] = None
    taken = pd.Series(False, index=df.index)
    alias = df["alias_norm"].fillna("") if "alias_norm" in df.columns else None

    for c in reg.constellations:
        mask = pd.Series(False, index=df.index)
        for pat in c.patterns:
            mask |= df["norm_name"].str.match(pat, na=False)
            if alias is not None:
                mask |= alias.str.match(pat, na=False)
        for pat in c.exclude:
            mask &= ~df["norm_name"].str.match(pat, na=False)
        mask &= ~taken
        df.loc[mask, "constellation_id"] = c.id
        taken |= mask
    return df


def shell_lookup(df: pd.DataFrame, reg: Registry) -> pd.Series:
    """为每行标注所属壳层名称（在轨才标）。"""
    out = pd.Series(None, index=df.index, dtype=object)
    for c in reg.constellations:
        sub = df[df["constellation_id"] == c.id]
        if sub.empty:
            continue
        names = [
            c.shell_of(alt, inc)
            for alt, inc in zip(sub["alt_mean"], sub["inclination"])
        ]
        out.loc[sub.index] = names
    return out
