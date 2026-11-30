"""项目配置与路径常量。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_DIR = DATA_DIR / "db"
DB_PATH = DB_DIR / "sat.db"
WEB_DIR = ROOT / "web"
EXPORT_DIR = WEB_DIR / "data"
CONFIG_PATH = ROOT / "config" / "constellations.json"
WATCHLIST_PATH = ROOT / "config" / "watchlist.json"
SOURCES_PATH = ROOT / "config" / "sources.json"
CREDENTIALS_PATH = ROOT / "config" / "credentials.json"

USER_AGENT = (
    "sat-tracker/1.0 (personal research dashboard; contact: local user)"
)

# SATCAT 发射场代码 -> 中文名（未收录的保留原代码）
SITE_NAMES = {
    "AFETR": "卡纳维拉尔角",
    "AFWTR": "范登堡",
    "STARB": "星舰基地",
    "STARRB": "星舰基地",
    "WSC": "文昌",
    "TAISC": "太原",
    "JSC": "酒泉",
    "JQSC": "酒泉",
    "XSC": "西昌",
    "XICLF": "西昌",
    "BAIK": "拜科努尔",
    "TYMSC": "拜科努尔",
    "PLMSC": "普列谢茨克",
    "KWAJ": "夸贾林",
    "SRIL": "斯里哈里科塔",
    "SRI": "斯里哈里科塔",
    "TSC": "太原",
    "TTMTR": "拜科努尔",
    "BOCA": "星舰基地",
    "SRILR": "斯里哈里科塔",
    "TANEG": "种子岛",
    "FRGUI": "库鲁",
    "VOSTO": "东方航天发射场",
    "SEMLS": "海上平台",
    "YSLA": "黄海海上平台",
    "SCSLA": "南海海上平台",
    "CAPE": "卡纳维拉尔角",
    "VAFB": "范登堡",
}


@dataclass(frozen=True)
class Shell:
    name: str
    alt: float
    inc: float
    tol_alt: float = 70.0
    tol_inc: float = 3.0

    def contains(self, alt: float | None, inc: float | None) -> bool:
        if alt is None or inc is None:
            return False
        return abs(alt - self.alt) <= self.tol_alt and abs(inc - self.inc) <= self.tol_inc


@dataclass(frozen=True)
class Constellation:
    id: str
    name_cn: str
    name_en: str
    operator: str
    country: str
    color: str
    patterns: tuple[str, ...]
    exclude: tuple[str, ...]
    target: int
    target_note: str
    shells: tuple[Shell, ...]
    note: str = ""
    gcat_patterns: tuple[str, ...] = ()

    def shell_of(self, alt: float | None, inc: float | None) -> str | None:
        for s in self.shells:
            if s.contains(alt, inc):
                return s.name
        return None

    def to_public(self) -> dict:
        return {
            "id": self.id,
            "name_cn": self.name_cn,
            "name_en": self.name_en,
            "operator": self.operator,
            "country": self.country,
            "color": self.color,
            "target": self.target,
            "target_note": self.target_note,
            "note": self.note,
            "shells": [
                {"name": s.name, "alt": s.alt, "inc": s.inc,
                 "tol_alt": s.tol_alt, "tol_inc": s.tol_inc}
                for s in self.shells
            ],
        }


@dataclass
class Registry:
    method_version: str
    start_date: str
    constellations: list[Constellation] = field(default_factory=list)

    def by_id(self, cid: str) -> Constellation | None:
        for c in self.constellations:
            if c.id == cid:
                return c
        return None


def load_registry(path: Path | None = None) -> Registry:
    p = path or CONFIG_PATH
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    cons: list[Constellation] = []
    for c in raw["constellations"]:
        cons.append(
            Constellation(
                id=c["id"],
                name_cn=c["name_cn"],
                name_en=c["name_en"],
                operator=c.get("operator", ""),
                country=c.get("country", ""),
                color=c["color"],
                patterns=tuple(c.get("patterns", [])),
                gcat_patterns=tuple(c.get("gcat_patterns", [])),
                exclude=tuple(c.get("exclude", [])),
                target=int(c.get("target", 0)),
                target_note=c.get("target_note", ""),
                shells=tuple(
                    Shell(
                        name=s["name"],
                        alt=float(s["alt"]),
                        inc=float(s["inc"]),
                        tol_alt=float(s.get("tol_alt", 70)),
                        tol_inc=float(s.get("tol_inc", 3)),
                    )
                    for s in c.get("shells", [])
                ),
                note=c.get("note", ""),
            )
        )
    return Registry(
        method_version=raw.get("method_version", "1.0"),
        start_date=raw.get("start_date", "2019-01-01"),
        constellations=cons,
    )


def load_watchlist(path: Path | None = None) -> list[dict]:
    p = path or WATCHLIST_PATH
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8-sig")).get("watchlist", [])


def load_sources(path: Path | None = None) -> dict:
    p = path or SOURCES_PATH
    if not p.exists():
        return {"user_agent": USER_AGENT, "sources": {}, "gp": {}, "decay": {}}
    return json.loads(p.read_text(encoding="utf-8-sig"))


def load_spacetrack_credentials() -> tuple[str, str] | None:
    """优先环境变量 SPACETRACK_USER / SPACETRACK_PASS，其次 config/credentials.json。

    credentials.json 格式：{"spacetrack": {"username": "...", "password": "..."}}
    """
    import os

    user = os.environ.get("SPACETRACK_USER", "").strip()
    pwd = os.environ.get("SPACETRACK_PASS", "").strip()
    if user and pwd:
        return user, pwd
    if CREDENTIALS_PATH.exists():
        try:
            data = json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8-sig"))
            st = data.get("spacetrack", {})
            if st.get("username") and st.get("password"):
                return str(st["username"]), str(st["password"])
        except (json.JSONDecodeError, OSError):
            return None
    return None


def utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_dirs() -> None:
    for d in (RAW_DIR, DB_DIR, EXPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
