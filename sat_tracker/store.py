"""SQLite 存储层。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pandas as pd

from .config import DB_PATH, Registry, ensure_dirs
from .normalize import shell_lookup

SCHEMA = """
CREATE TABLE IF NOT EXISTS constellation (
    id TEXT PRIMARY KEY,
    name_cn TEXT, name_en TEXT, operator TEXT, country TEXT, color TEXT,
    target INTEGER, payload TEXT
);

CREATE TABLE IF NOT EXISTS satellite (
    sat_id TEXT PRIMARY KEY,
    norad_id INTEGER,
    intl_designator TEXT,
    name TEXT,
    norm_name TEXT,
    constellation_id TEXT,
    object_type TEXT,
    owner TEXT,
    launch_date TEXT,
    decay_date TEXT,
    launch_site TEXT,
    launch_key TEXT,
    first_seen TEXT,
    last_seen TEXT
);
CREATE INDEX IF NOT EXISTS idx_sat_cons ON satellite(constellation_id);
CREATE INDEX IF NOT EXISTS idx_sat_launch ON satellite(launch_date);
CREATE INDEX IF NOT EXISTS idx_sat_decay ON satellite(decay_date);

CREATE TABLE IF NOT EXISTS satellite_snapshot (
    snapshot_date TEXT NOT NULL,
    sat_id TEXT NOT NULL,
    constellation_id TEXT,
    in_catalog INTEGER,
    decay_date TEXT,
    ops_status TEXT,
    period REAL,
    inclination REAL,
    apogee REAL,
    perigee REAL,
    alt_mean REAL,
    shell TEXT,
    op_state TEXT,
    PRIMARY KEY (snapshot_date, sat_id)
);
CREATE INDEX IF NOT EXISTS idx_snap_cons ON satellite_snapshot(constellation_id, snapshot_date);

CREATE TABLE IF NOT EXISTS launch (
    launch_key TEXT NOT NULL,
    constellation_id TEXT NOT NULL,
    launch_date TEXT,
    launch_site TEXT,
    payload_count INTEGER,
    in_orbit INTEGER,
    decayed INTEGER,
    fail_code TEXT,
    PRIMARY KEY (launch_key, constellation_id)
);

CREATE TABLE IF NOT EXISTS event (
    event_date TEXT NOT NULL,
    sat_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    constellation_id TEXT,
    detail TEXT,
    created_at TEXT,
    PRIMARY KEY (event_date, sat_id, event_type)
);

CREATE TABLE IF NOT EXISTS ingest (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT,
    fetched_at TEXT,
    snapshot_date TEXT,
    rows INTEGER,
    tracked INTEGER,
    status TEXT,
    message TEXT,
    raw_path TEXT
);

CREATE TABLE IF NOT EXISTS orbit (
    sat_id TEXT PRIMARY KEY,
    constellation_id TEXT,
    epoch TEXT,
    source TEXT,
    inclination REAL,
    raan REAL,
    eccentricity REAL,
    mean_motion REAL,
    semi_major_km REAL,
    alt_km REAL,
    perigee_km REAL,
    apogee_km REAL,
    period_min REAL,
    plane TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_orbit_cons ON orbit(constellation_id);

CREATE TABLE IF NOT EXISTS source_run (
    run_date TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT,
    rows INTEGER,
    fetched_at TEXT,
    message TEXT,
    PRIMARY KEY (run_date, source, kind)
);

CREATE TABLE IF NOT EXISTS decay_prediction (
    norad_id INTEGER PRIMARY KEY,
    sat_id TEXT,
    constellation_id TEXT,
    name TEXT,
    decay_epoch TEXT,
    window_days REAL,
    msg_epoch TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS source_run_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT,
    run_date TEXT,
    source TEXT,
    kind TEXT,
    status TEXT,
    rows INTEGER,
    fetched_at TEXT,
    observed_at TEXT,
    sha256 TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_srlog ON source_run_log(kind, id DESC);

CREATE TABLE IF NOT EXISTS recon (
    run_date TEXT NOT NULL,
    constellation_id TEXT NOT NULL,
    ours_launched INTEGER,
    ours_in_orbit INTEGER,
    ours_operational INTEGER,
    gcat_launched INTEGER,
    gcat_in_orbit INTEGER,
    gcat_operational INTEGER,
    PRIMARY KEY (run_date, constellation_id)
);
"""


def migrate(conn: sqlite3.Connection) -> None:
    """对旧库做增量迁移（SQLite 的 ADD COLUMN 是幂等的）。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(satellite_snapshot)")}
    for col, typ in (("raan", "REAL"), ("alt_gp", "REAL"), ("inc_gp", "REAL"),
                     ("plane", "TEXT"), ("gp_epoch", "TEXT"),
                     ("gcat_status", "TEXT"), ("operational", "INTEGER")):
        if col not in cols:
            conn.execute(f"ALTER TABLE satellite_snapshot ADD COLUMN {col} {typ}")
    dcols = {r["name"] for r in conn.execute("PRAGMA table_info(decay_prediction)")}
    if "msg_epoch" not in dcols:
        conn.execute("ALTER TABLE decay_prediction ADD COLUMN msg_epoch TEXT")
    scols = {r["name"] for r in conn.execute("PRAGMA table_info(source_run_log)")}
    for col in ("observed_at", "sha256"):
        if col not in scols:
            conn.execute(f"ALTER TABLE source_run_log ADD COLUMN {col} TEXT")
    lcols = {r["name"] for r in conn.execute("PRAGMA table_info(launch)")}
    if "fail_code" not in lcols:
        conn.execute("ALTER TABLE launch ADD COLUMN fail_code TEXT")


def connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection, reg: Registry) -> None:
    conn.executescript(SCHEMA)
    migrate(conn)
    for c in reg.constellations:
        conn.execute(
            "INSERT OR REPLACE INTO constellation(id,name_cn,name_en,operator,country,color,target,payload)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (c.id, c.name_cn, c.name_en, c.operator, c.country, c.color,
             c.target, json.dumps(c.to_public(), ensure_ascii=False)),
        )
    conn.commit()


def load_previous(conn: sqlite3.Connection) -> dict[str, tuple[str, str | None, str]]:
    rows = conn.execute("SELECT sat_id, name, decay_date, constellation_id FROM satellite").fetchall()
    return {r["sat_id"]: (r["name"], r["decay_date"], r["constellation_id"]) for r in rows}


def apply_ingest(
    conn: sqlite3.Connection,
    df: pd.DataFrame,
    reg: Registry,
    snapshot_date: str,
    fetched_at: str,
    raw_path: str,
    extra_norads: set[int] | None = None,
    gp: dict[str, dict] | None = None,
    gcat: dict[int, dict] | None = None,
    failures: dict[str, str] | None = None,
    source_name: str = "celestrak-satcat",
) -> dict:
    """写入卫星维度、当日快照、轨道、事件与发射表。幂等：同日重跑覆盖快照。

    - satellite 表保存全部载荷（含未纳入星座的），便于检索与关注清单；
    - satellite_snapshot 只保存星座内卫星 + 关注清单卫星；
    - gp 为 {sat_id: {raan, alt_km, plane, epoch, inclination, ...}}，可缺省。
    """
    gp = gp or {}
    gcat = gcat or {}
    failures = failures or {}
    extra_norads = extra_norads or set()
    prev = load_previous(conn)
    initial_load = len(prev) == 0
    tracked = df[df["constellation_id"].notna()].copy()
    tracked["shell"] = shell_lookup(tracked, reg)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sat_rows = []
    for r in df.itertuples(index=False):
        old = prev.get(r.sat_id)
        first_seen = now if old is None else _first_seen(conn, r.sat_id, now)
        sat_rows.append((
            r.sat_id, int(r.norad_id) if pd.notna(r.norad_id) else None,
            r.intl_designator, r.name, r.norm_name,
            r.constellation_id if isinstance(r.constellation_id, str) else None,
            r.object_type, r.owner, r.launch_date.isoformat(),
            r.decay_date.isoformat() if pd.notna(r.decay_date) else None,
            r.launch_site, r.launch_key, first_seen, now,
        ))

    conn.executemany(
        """INSERT INTO satellite(sat_id,norad_id,intl_designator,name,norm_name,constellation_id,
             object_type,owner,launch_date,decay_date,launch_site,launch_key,first_seen,last_seen)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(sat_id) DO UPDATE SET
             norad_id=excluded.norad_id, name=excluded.name, norm_name=excluded.norm_name,
             constellation_id=excluded.constellation_id, owner=excluded.owner,
             decay_date=excluded.decay_date, launch_site=excluded.launch_site,
             launch_key=excluded.launch_key, last_seen=excluded.last_seen""",
        sat_rows,
    )

    conn.execute("DELETE FROM satellite_snapshot WHERE snapshot_date = ?", (snapshot_date,))
    snap_src = df[
        df["constellation_id"].notna()
        | df["norad_id"].isin(list(extra_norads))
    ].copy()
    snap_src["shell"] = shell_lookup(snap_src, reg)
    snap_rows = []
    for r in snap_src.itertuples(index=False):
        in_orbit = pd.isna(r.decay_date)
        g = gp.get(r.sat_id, {})
        gc = gcat.get(int(r.norad_id)) if pd.notna(r.norad_id) else None
        operational = None
        if not in_orbit:
            operational = 0
        elif gc:
            operational = 1 if gc.get("status_class") == "operational" else 0
        snap_rows.append((
            snapshot_date, r.sat_id, r.constellation_id, 1,
            r.decay_date.isoformat() if pd.notna(r.decay_date) else None,
            None if pd.isna(r.ops_status) else str(r.ops_status),
            None if pd.isna(r.period) else float(r.period),
            None if pd.isna(r.inclination) else float(r.inclination),
            None if pd.isna(r.apogee) else float(r.apogee),
            None if pd.isna(r.perigee) else float(r.perigee),
            None if pd.isna(r.alt_mean) else float(r.alt_mean),
            None if not in_orbit else r.shell,
            "in_orbit" if in_orbit else "decayed",
            None if not g else g.get("raan"),
            None if not g else g.get("alt_km"),
            None if not g else g.get("inclination"),
            None if not g else g.get("plane"),
            None if not g else g.get("epoch"),
            None if not gc else gc.get("status"),
            operational,
        ))
    conn.executemany(
        """INSERT OR REPLACE INTO satellite_snapshot(snapshot_date,sat_id,constellation_id,in_catalog,
             decay_date,ops_status,period,inclination,apogee,perigee,alt_mean,shell,op_state,
             raan,alt_gp,inc_gp,plane,gp_epoch,gcat_status,operational)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        snap_rows,
    )

    if gp:
        upsert_orbit(conn, gp)

    if not initial_load:
        _emit_events(conn, tracked, prev, snapshot_date, now)

    rebuild_launches(conn)
    if failures:
        conn.executemany(
            "UPDATE launch SET fail_code=? WHERE launch_key=?",
            [(code, key) for key, code in failures.items()],
        )

    stats = {
        "rows": int(len(df)),
        "tracked": int(len(tracked)),
        "constellations": tracked["constellation_id"].value_counts().to_dict(),
        "snapshot_date": snapshot_date,
        "initial_load": initial_load,
        "gp_matched": len(gp),
    }
    conn.execute(
        "INSERT INTO ingest(source,fetched_at,snapshot_date,rows,tracked,status,message,raw_path)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (source_name, fetched_at, snapshot_date, stats["rows"], stats["tracked"],
         "ok", json.dumps(stats, ensure_ascii=False), raw_path),
    )
    conn.commit()
    return stats


def _first_seen(conn: sqlite3.Connection, sat_id: str, default: str) -> str:
    row = conn.execute("SELECT first_seen FROM satellite WHERE sat_id=?", (sat_id,)).fetchone()
    return row["first_seen"] if row else default


def upsert_orbit(conn: sqlite3.Connection, gp: dict[str, dict]) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for sat_id, g in gp.items():
        rows.append((
            sat_id, g.get("constellation_id"), g.get("epoch"), g.get("source", "celestrak-gp"),
            g.get("inclination"), g.get("raan"), g.get("eccentricity"), g.get("mean_motion"),
            g.get("semi_major_km"), g.get("alt_km"), g.get("perigee_km"), g.get("apogee_km"),
            g.get("period_min"), g.get("plane"), now,
        ))
    conn.executemany(
        """INSERT OR REPLACE INTO orbit(sat_id,constellation_id,epoch,source,inclination,raan,
             eccentricity,mean_motion,semi_major_km,alt_km,perigee_km,apogee_km,period_min,plane,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )


def record_source(conn: sqlite3.Connection, run_date: str, source: str, kind: str,
                  status: str, rows: int, fetched_at: str, message: str = "",
                  observed_at: str = "", sha256: str = "") -> None:
    """追加式审计日志：不删除历史，前端取每类最新一条（E10）。"""
    conn.execute(
        "INSERT INTO source_run_log(run_at,run_date,source,kind,status,rows,fetched_at,"
        "observed_at,sha256,message) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         run_date, source, kind, status, rows, fetched_at, observed_at, sha256, message),
    )
    conn.commit()


def save_recon(conn: sqlite3.Connection, run_date: str, rows: list[dict]) -> None:
    conn.executemany(
        """INSERT OR REPLACE INTO recon(run_date,constellation_id,ours_launched,ours_in_orbit,
             ours_operational,gcat_launched,gcat_in_orbit,gcat_operational)
           VALUES(?,?,?,?,?,?,?,?)""",
        [(run_date, r["id"], r["ours_launched"], r["ours_in_orbit"], r["ours_operational"],
          r["gcat_launched"], r["gcat_in_orbit"], r["gcat_operational"]) for r in rows],
    )
    conn.commit()


def _parse_epoch(s: str) -> datetime | None:
    s = str(s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def save_decay(conn: sqlite3.Connection, rows: list[dict], sat_by_norad: dict[int, dict],
               window_days: float = 30.0) -> int:
    """保存未来再入预报。

    - 同一 NORAD 可能有多条消息（不同 MSG_EPOCH），只保留最新一条（E09）；
    - 只保留最近 10 天内发布、且落在窗口内的预测；
    - 保存 MSG_EPOCH，便于追溯预测版本。
    """
    now = datetime.now(timezone.utc)
    best: dict[int, dict] = {}
    for r in rows:
        try:
            norad = int(r.get("NORAD_CAT_ID"))
        except (TypeError, ValueError):
            continue
        decay_dt = _parse_epoch(r.get("DECAY_EPOCH"))
        msg_dt = _parse_epoch(r.get("MSG_EPOCH"))
        if decay_dt is None:
            continue
        if msg_dt is not None and (now - msg_dt).days > 10:
            continue
        prev = best.get(norad)
        if prev is None or (msg_dt and (prev["msg_dt"] is None or msg_dt > prev["msg_dt"])):
            best[norad] = {"decay_dt": decay_dt, "msg_dt": msg_dt,
                           "row": r, "norad": norad}

    out = []
    for norad, item in best.items():
        window = round((item["decay_dt"] - now).total_seconds() / 86400, 2)
        if window < -2 or window > window_days:
            continue
        sat = sat_by_norad.get(norad, {})
        out.append((
            norad, sat.get("sat_id"), sat.get("constellation_id"),
            sat.get("name") or item["row"].get("OBJECT_NAME"),
            item["decay_dt"].strftime("%Y-%m-%dT%H:%M:%SZ"), window,
            item["msg_dt"].strftime("%Y-%m-%dT%H:%M:%SZ") if item["msg_dt"] else None,
            now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ))
    conn.execute("DELETE FROM decay_prediction")
    conn.executemany(
        "INSERT OR REPLACE INTO decay_prediction(norad_id,sat_id,constellation_id,name,"
        "decay_epoch,window_days,msg_epoch,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        out,
    )
    conn.commit()
    return len(out)


def _emit_events(conn, tracked, prev, snapshot_date, now) -> None:
    """对比上一次状态，生成编目/再入/改名事件。"""
    events = []
    for r in tracked.itertuples(index=False):
        old = prev.get(r.sat_id)
        new_decay = r.decay_date.isoformat() if pd.notna(r.decay_date) else None
        if old is None:
            events.append((snapshot_date, r.sat_id, "cataloged", r.constellation_id,
                           f"首次编目: {r.name}", now))
            continue
        old_name, old_decay, old_cons = old
        if old_decay is None and new_decay is not None:
            events.append((snapshot_date, r.sat_id, "decay", r.constellation_id,
                           f"再入: {r.name} ({new_decay})", now))
        if old_name and old_name != r.name:
            events.append((snapshot_date, r.sat_id, "rename", r.constellation_id,
                           f"{old_name} -> {r.name}", now))
        if old_cons and old_cons != r.constellation_id:
            events.append((snapshot_date, r.sat_id, "reassign", r.constellation_id,
                           f"{old_cons} -> {r.constellation_id}", now))
    conn.executemany(
        "INSERT OR IGNORE INTO event(event_date,sat_id,event_type,constellation_id,detail,created_at)"
        " VALUES(?,?,?,?,?,?)",
        events,
    )


def rebuild_launches(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM launch")
    conn.execute(
        """
        INSERT INTO launch(launch_key,constellation_id,launch_date,launch_site,payload_count,in_orbit,decayed)
        SELECT launch_key, constellation_id,
               MIN(launch_date) AS launch_date,
               MAX(launch_site) AS launch_site,
               COUNT(*) AS payload_count,
               SUM(CASE WHEN decay_date IS NULL THEN 1 ELSE 0 END) AS in_orbit,
               SUM(CASE WHEN decay_date IS NOT NULL THEN 1 ELSE 0 END) AS decayed
        FROM satellite
        WHERE constellation_id IS NOT NULL AND launch_key IS NOT NULL
        GROUP BY launch_key, constellation_id
        """
    )


def snapshot_counts(conn: sqlite3.Connection, snapshot_date: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM satellite_snapshot WHERE snapshot_date=?", (snapshot_date,)
    ).fetchone()
    return int(row["n"])
