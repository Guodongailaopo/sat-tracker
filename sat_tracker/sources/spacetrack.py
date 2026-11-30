"""Space-Track 数据源（需要免费账号）。

- 认证：POST /ajaxauth/login，会话 cookie 保存在内存；
- 限流：默认每 2.5 秒一次、每日 300 次（官方限制 30 次/分钟）；
- 未配置账号时 `is_configured()` 为 False，整个数据源自动跳过，不影响主流程。

凭据读取顺序：
1. 环境变量 SPACETRACK_USER / SPACETRACK_PASS
2. config/credentials.json：{"spacetrack": {"username": "...", "password": "..."}}
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

from ..config import load_sources, load_spacetrack_credentials
from ..net import RateLimitedError, RateLimiter

HOST = "space-track.org"
BASE = "https://www.space-track.org"
LOGIN_URL = f"{BASE}/ajaxauth/login"
QUERY_BASE = f"{BASE}/basicspacedata/query/class"


class SpaceTrackError(RuntimeError):
    pass


class SpaceTrackClient:
    def __init__(self, limiter: RateLimiter | None = None):
        cfg = load_sources()
        self.cfg = {
            "min_interval_s": 2.5,
            "daily_max_requests": 300,
            "timeout_s": 150,
            **cfg.get("sources", {}).get("spacetrack", {}),
        }
        self.ua = cfg.get("user_agent", "sat-tracker/1.1")
        self.limiter = limiter or RateLimiter()
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._logged_in = False
        self.calls = 0

    @staticmethod
    def is_configured() -> bool:
        return load_spacetrack_credentials() is not None

    def login(self) -> None:
        creds = load_spacetrack_credentials()
        if not creds:
            raise SpaceTrackError("未配置 Space-Track 账号")
        user, pwd = creds
        self.limiter.acquire(HOST, float(self.cfg["min_interval_s"]),
                             int(self.cfg["daily_max_requests"]))
        data = urllib.parse.urlencode({"identity": user, "password": pwd}).encode()
        req = urllib.request.Request(
            LOGIN_URL, data=data,
            headers={"User-Agent": self.ua, "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self.opener.open(req, timeout=int(self.cfg["timeout_s"])) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise SpaceTrackError("Space-Track 登录失败：账号或密码错误") from e
            raise SpaceTrackError(f"Space-Track 登录异常：HTTP {e.code}") from e
        if "Failed" in body or "Invalid" in body:
            raise SpaceTrackError("Space-Track 登录失败：请检查账号密码")
        self._logged_in = True

    def query(self, path: str, timeout: int | None = None) -> list[dict]:
        if not self._logged_in:
            self.login()
        url = f"{QUERY_BASE}/{path.lstrip('/')}/format/json".replace(" ", "%20")
        self.limiter.acquire(HOST, float(self.cfg["min_interval_s"]),
                             int(self.cfg["daily_max_requests"]))
        self.calls += 1
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept": "application/json"})
        try:
            with self.opener.open(req, timeout=timeout or int(self.cfg["timeout_s"])) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise SpaceTrackError("Space-Track 会话失效，请检查账号") from e
            if e.code in (403, 429):
                self.limiter.block(HOST, 3600, f"HTTP {e.code}")
                raise RateLimitedError(f"Space-Track 返回 {e.code}，已进入冷却") from e
            raise SpaceTrackError(f"Space-Track 查询失败：HTTP {e.code}") from e
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise SpaceTrackError("Space-Track 返回非 JSON（可能是登录页）") from e
        if isinstance(data, dict):
            if "error" in data:
                raise SpaceTrackError(f"Space-Track 错误：{data['error']}")
            return [data]
        return data

    # ---------- 业务查询 ----------

    def satcat(self) -> list[dict]:
        """全部载荷编目（字段与 CelesTrak SATCAT 基本一致）。"""
        return self.query("satcat/OBJECT_TYPE/PAYLOAD/orderby/NORAD_CAT_ID")

    def gp_for_ids(self, norad_ids: list[int], chunk: int = 100,
                   max_chunks: int = 40) -> list[dict]:
        """按 NORAD 编号批量取 GP，分块请求并限制总块数。

        单块失败不中断整体：连续 3 块失败则提前结束。
        """
        ids = [str(int(i)) for i in norad_ids if i]
        out: list[dict] = []
        failures = 0
        for start in range(0, min(len(ids), chunk * max_chunks), chunk):
            part = ids[start:start + chunk]
            try:
                out.extend(self.query(f"gp/NORAD_CAT_ID/{','.join(part)}"))
                failures = 0
            except (SpaceTrackError, RateLimitedError) as e:
                failures += 1
                if failures >= 3:
                    break
        return out

    def decay_predictions(self, limit: int = 800) -> list[dict]:
        """最新的衰减消息（含预报与历史），按消息时间倒序。

        调用方再按 DECAY_EPOCH 的窗口筛选，避免拉取全量历史。
        """
        return self.query(f"decay/orderby/MSG_EPOCH desc/limit/{int(limit)}")


def probe() -> dict:
    """连通性/凭据探测，供 CLI 使用。"""
    if not SpaceTrackClient.is_configured():
        return {"configured": False, "ok": False, "message": "未配置账号"}
    try:
        c = SpaceTrackClient()
        c.login()
        rows = c.query("satcat/limit/1")
        return {"configured": True, "ok": True, "sample": rows[0] if rows else None,
                "calls": c.calls}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "ok": False, "message": str(e)}


def to_satcat_records(rows: list[dict]) -> list[dict]:
    """把 Space-Track satcat 记录转成 CelesTrak SATCAT 的列名，便于复用解析逻辑。

    Space-Track 的字段名与 CelesTrak 不同（LAUNCH / DECAY / SITE，没有 LAUNCH_DATE 等），
    这里做兼容映射。
    """
    out = []
    for r in rows:
        otype = str(r.get("OBJECT_TYPE") or "").upper()
        rec = {
            "OBJECT_NAME": r.get("OBJECT_NAME") or r.get("SATNAME"),
            "OBJECT_ID": r.get("OBJECT_ID") or r.get("INTLDES"),
            "NORAD_CAT_ID": r.get("NORAD_CAT_ID") or r.get("OBJECT_NUMBER"),
            "OBJECT_TYPE": "PAY" if otype in ("PAYLOAD", "PAY") else otype,
            "OPS_STATUS_CODE": r.get("OPS_STATUS_CODE"),
            "OWNER": r.get("OWNER") or r.get("COUNTRY"),
            "LAUNCH_DATE": r.get("LAUNCH_DATE") or r.get("LAUNCH"),
            "LAUNCH_SITE": r.get("LAUNCH_SITE") or r.get("SITE"),
            "DECAY_DATE": r.get("DECAY_DATE") or r.get("DECAY"),
            "PERIOD": r.get("PERIOD"),
            "INCLINATION": r.get("INCLINATION"),
            "APOGEE": r.get("APOGEE"),
            "PERIGEE": r.get("PERIGEE"),
            "RCS": r.get("RCS") or r.get("RCSVALUE") or r.get("RCS_SIZE"),
        }
        if str(rec["DECAY_DATE"] or "").strip() == "":
            rec["DECAY_DATE"] = None
        out.append(rec)
    return out


def to_gp_records(rows: list[dict]) -> list[dict]:
    """统一 GP 字段名，供 orbit 模块消费。"""
    out = []
    for r in rows:
        out.append({
            "NORAD_CAT_ID": r.get("NORAD_CAT_ID"),
            "OBJECT_NAME": r.get("OBJECT_NAME"),
            "EPOCH": r.get("EPOCH"),
            "INCLINATION": r.get("INCLINATION"),
            "RA_OF_ASC_NODE": r.get("RA_OF_ASC_NODE"),
            "ECCENTRICITY": r.get("ECCENTRICITY"),
            "MEAN_MOTION": r.get("MEAN_MOTION"),
            "SOURCE": "spacetrack",
        })
    return out
