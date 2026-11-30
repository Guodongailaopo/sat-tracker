"""带持久化限流的 HTTP 客户端。

审查整改（E02）：
- 状态文件加跨进程文件锁，避免多进程同时读到相同额度；
- 默认不自动重试：任何非 200（含 5xx）都视为上游异常，进入冷却并停止；
- 校验最终 URL 主机，防止被重定向到非预期站点；
- 每个主机独立最小间隔 + 每日硬上限，缓存命中不消耗额度。
"""
from __future__ import annotations

import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "state" / "rate_limit.json"


class RateLimitedError(RuntimeError):
    """上游返回非 200，或触发本地配额限制。"""


def _load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError:
            return {}
    return {}


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def _file_lock(path: Path, timeout: float = 10.0):
    """最小可用的跨进程互斥（Windows/Linux 通用）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    start = time.time()
    fd = None
    while fd is None:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError:
            # 清理超 30 秒的僵尸锁
            try:
                if time.time() - path.stat().st_mtime > 30:
                    path.unlink()
                    continue
            except OSError:
                pass
            if time.time() - start > timeout:
                raise RateLimitedError("限流状态文件被其他进程占用")
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.close(fd)
        finally:
            path.unlink(missing_ok=True)


class RateLimiter:
    """按主机限流，状态持久化到 data/state/rate_limit.json。"""

    def __init__(self, state_path: Path | None = None):
        self.path = state_path or STATE_PATH
        self.lock_path = self.path.with_suffix(".lock")
        self.state = _load_state(self.path)

    def _host(self, host: str) -> dict:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        h = self.state.setdefault(host, {})
        if h.get("day") != today:
            h["day"] = today
            h["requests_today"] = 0
        h.setdefault("requests_today", 0)
        h.setdefault("last_request", 0.0)
        h.setdefault("blocked_until", 0.0)
        return h

    def check(self, host: str, daily_max: int) -> dict:
        h = self._host(host)
        now = time.time()
        if h["blocked_until"] > now:
            raise RateLimitedError(
                f"{host} 处于冷却期，剩余 {int(h['blocked_until'] - now)} 秒"
            )
        if h["requests_today"] >= daily_max:
            raise RateLimitedError(
                f"{host} 今日请求已达上限 {daily_max} 次，请明天再试"
            )
        return h

    def acquire(self, host: str, min_interval_s: float, daily_max: int) -> float:
        # 读-改-写整体加锁，避免多进程竞争（E02）
        with _file_lock(self.lock_path):
            self.state = _load_state(self.path)
            h = self.check(host, daily_max)
            wait = h["last_request"] + min_interval_s - time.time()
            if wait > 0:
                time.sleep(wait)
            h["last_request"] = time.time()
            h["requests_today"] += 1
            _save_state(self.path, self.state)
            return h["last_request"]

    def block(self, host: str, seconds: int, reason: str = "") -> None:
        with _file_lock(self.lock_path):
            self.state = _load_state(self.path)
            h = self._host(host)
            h["blocked_until"] = time.time() + seconds
            h["blocked_reason"] = reason
            _save_state(self.path, self.state)

    def unblock(self, host: str | None = None, reason: str = "") -> list[str]:
        """人工解除冷却（需先核查上游政策与错误原因）。"""
        with _file_lock(self.lock_path):
            self.state = _load_state(self.path)
            hosts = [host] if host else list(self.state.keys())
            for h in hosts:
                if h in self.state:
                    self.state[h]["blocked_until"] = 0
                    self.state[h]["blocked_reason"] = f"manual unblock: {reason}"
            _save_state(self.path, self.state)
            return hosts

    def snapshot(self) -> dict:
        self.state = _load_state(self.path)
        return {
            hu: {
                "requests_today": h.get("requests_today", 0),
                "blocked_until": h.get("blocked_until", 0),
                "blocked_reason": h.get("blocked_reason", ""),
            }
            for hu, h in self.state.items()
        }


@dataclass
class FetchResult:
    body: bytes
    status: int
    etag: str
    fetched_at: str
    final_url: str


def _same_host(url: str, expected: str) -> bool:
    got = urllib.parse.urlparse(url).hostname or ""
    exp = expected.lower()
    got = got.lower()
    return got == exp or got == "www." + exp or exp == "www." + got


def fetch(
    url: str,
    *,
    host: str,
    min_interval_s: float,
    daily_max: int,
    user_agent: str,
    timeout: int = 120,
    limiter: RateLimiter | None = None,
    etag: str | None = None,
    retries: int = 0,
) -> FetchResult:
    limiter = limiter or RateLimiter()
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Accept-Encoding": "gzip",
    }
    if etag:
        headers["If-None-Match"] = etag

    limiter.acquire(host, min_interval_s, daily_max)
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final = resp.geturl()
            if not _same_host(final, host):
                limiter.block(host, 3600, f"重定向到非预期主机 {final}")
                raise RateLimitedError(f"{host} 被重定向到 {final}，已停止")
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return FetchResult(
                body=raw,
                status=resp.status,
                etag=resp.headers.get("ETag", ""),
                fetched_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                final_url=final,
            )
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return FetchResult(body=b"", status=304, etag=etag or "", fetched_at="", final_url=url)
        # 非 200 一律停查，不做自动重试（E02）
        limiter.block(host, 6 * 3600, f"HTTP {e.code}")
        raise RateLimitedError(f"{host} 返回 HTTP {e.code}，已进入 6 小时冷却") from e
    except RateLimitedError:
        raise
    except Exception as e:  # noqa: BLE001
        limiter.block(host, 3600, f"网络异常 {type(e).__name__}")
        raise RateLimitedError(f"{host} 请求失败（{type(e).__name__}），已进入 1 小时冷却") from e
