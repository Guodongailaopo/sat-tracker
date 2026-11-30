"""命令行入口：python -m sat_tracker <command>"""
from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from .config import WEB_DIR, load_registry
from .export import export_all
from .store import connect, init_db


def cmd_init(args) -> int:
    reg = load_registry()
    conn = connect()
    init_db(conn, reg)
    print(f"数据库已初始化，星座 {len(reg.constellations)} 个")
    return 0


def cmd_ingest(args) -> int:
    from .pipeline import run
    run(force=args.force, do_export=False)
    return 0


def cmd_export(args) -> int:
    res = export_all()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["quality"]["fail"] == 0 else 1


def cmd_run(args) -> int:
    from .pipeline import run
    res = run(force=args.force, do_export=True, source=getattr(args, "source", "auto"))
    return 0 if res.get("export", {}).get("quality", {}).get("fail", 0) == 0 else 1


def cmd_status(args) -> int:
    conn = connect()
    rows = conn.execute(
        "SELECT constellation_id, COUNT(*) n, SUM(CASE WHEN decay_date IS NULL THEN 1 ELSE 0 END) in_orbit"
        " FROM satellite WHERE constellation_id IS NOT NULL GROUP BY constellation_id"
    ).fetchall()
    for r in rows:
        print(f"{r['constellation_id']:10s} launched={r['n']:6d} in_orbit={r['in_orbit']:6d}")
    last = conn.execute("SELECT * FROM ingest ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        print(f"最近采集: {last['fetched_at']}  快照日: {last['snapshot_date']}  rows={last['rows']}")
    return 0


def cmd_login(args) -> int:
    """保存/删除 Space-Track 凭据，并可选地验证登录。"""
    import getpass

    from .config import CREDENTIALS_PATH
    from .sources.spacetrack import SpaceTrackClient

    if args.remove:
        if CREDENTIALS_PATH.exists():
            CREDENTIALS_PATH.unlink()
            print("已删除 config/credentials.json")
        else:
            print("没有已保存的凭据")
        return 0

    user = (args.user or input("Space-Track 邮箱: ")).strip()
    pwd = args.password or getpass.getpass("密码（输入时不显示）: ")
    if not user or not pwd:
        print("用户名和密码不能为空")
        return 1

    data = {}
    if CREDENTIALS_PATH.exists():
        try:
            data = json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError:
            data = {}
    data["spacetrack"] = {"username": user, "password": pwd}
    CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CREDENTIALS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"凭据已保存到 {CREDENTIALS_PATH}（该文件已被 .gitignore 排除）")

    try:
        SpaceTrackClient().login()
        print("Space-Track 登录验证成功")
    except Exception as e:  # noqa: BLE001
        print(f"⚠ 登录验证失败：{e}")
        return 1
    return 0


def cmd_unblock(args) -> int:
    from .net import RateLimiter

    hosts = RateLimiter().unblock(args.host, args.reason)
    print(f"已解除冷却：{', '.join(hosts) if hosts else '无'}")
    print("注意：解除冷却不会清除当日请求额度；请先确认上游政策与错误原因。")
    return 0


def cmd_probe(args) -> int:
    from .net import RateLimiter
    from .sources import spacetrack

    print("== 限流状态 ==")
    print(json.dumps(RateLimiter().snapshot(), ensure_ascii=False, indent=2))
    print("== Space-Track ==")
    print(json.dumps(spacetrack.probe(), ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_serve(args) -> int:
    handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"仪表盘: http://127.0.0.1:{args.port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sat_tracker", description="卫星星座每日追踪")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="初始化数据库")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("ingest", help="抓取并入库（不导出）")
    sp.add_argument("--force", action="store_true", help="强制重新下载")
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("export", help="从数据库计算指标并导出 JSON")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("run", help="完整流水线：抓取+入库+导出")
    sp.add_argument("--force", action="store_true", help="强制重新下载")
    sp.add_argument("--source", choices=["auto", "celestrak", "spacetrack"], default="auto",
                    help="编目数据源，默认 auto（优先 Space-Track）")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("status", help="查看当前统计")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("probe", help="探测数据源与凭据（会消耗少量请求）")
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("unblock", help="人工解除主机冷却（不恢复当日额度）")
    sp.add_argument("--host", help="主机名，省略则解除全部")
    sp.add_argument("--reason", default="", help="解除原因，写入状态文件")
    sp.set_defaults(func=cmd_unblock)

    sp = sub.add_parser("login", help="保存 Space-Track 账号并验证登录")
    sp.add_argument("--user", help="邮箱；省略则交互输入")
    sp.add_argument("--password", help="密码；省略则交互输入（更安全）")
    sp.add_argument("--remove", action="store_true", help="删除已保存的凭据")
    sp.set_defaults(func=cmd_login)

    sp = sub.add_parser("serve", help="启动本地仪表盘")
    sp.add_argument("--port", type=int, default=8787)
    sp.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
