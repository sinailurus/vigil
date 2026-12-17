# -*- coding: utf-8 -*-
"""SQLite 读写。写操作集中在单线程（采样器），加锁是防御 API 侧并发写。"""
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta

from . import config

_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS boots(
  boot_id TEXT PRIMARY KEY, first_ts INTEGER, last_ts INTEGER,
  sectors_w INTEGER, sectors_r INTEGER);
CREATE TABLE IF NOT EXISTS samples_1m(
  ts INTEGER PRIMARY KEY, boot_id TEXT, sectors_w INTEGER, sectors_r INTEGER, per_part TEXT);
CREATE TABLE IF NOT EXISTS samples_1d(
  date TEXT PRIMARY KEY, ts_from INTEGER, ts_to INTEGER,
  sectors_w INTEGER, sectors_r INTEGER, hours REAL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, text TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS samples_proc(
  ts INTEGER, comm TEXT, kb INTEGER);
CREATE INDEX IF NOT EXISTS idx_proc_ts ON samples_proc(ts);
"""


def open_db(path=None):
    path = path or config.db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _gb(sectors):
    return round(sectors * 512 / config.GB, 2)


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key, value):
    with _LOCK:
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        conn.commit()


def upsert_boot(conn, boot_id, ts, sectors_w, sectors_r):
    """记录一次开机。返回 True 表示是新开机（boot_id 首次出现）。"""
    with _LOCK:
        row = conn.execute("SELECT 1 FROM boots WHERE boot_id=?", (boot_id,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO boots(boot_id,first_ts,last_ts,sectors_w,sectors_r) "
                         "VALUES(?,?,?,?,?)", (boot_id, ts, ts, max(sectors_w, 0), max(sectors_r, 0)))
        else:
            conn.execute("UPDATE boots SET last_ts=?, "
                         "sectors_w=MAX(sectors_w,?), sectors_r=MAX(sectors_r,?) WHERE boot_id=?",
                         (ts, max(sectors_w, 0), max(sectors_r, 0), boot_id))
        conn.commit()
        return row is None


def boot_row(conn, boot_id):
    row = conn.execute("SELECT boot_id,first_ts,last_ts,sectors_w,sectors_r "
                       "FROM boots WHERE boot_id=?", (boot_id,)).fetchone()
    if not row:
        return None
    return {"boot_id": row[0], "first_ts": row[1], "last_ts": row[2],
            "sectors_w": row[3], "sectors_r": row[4]}


def boot_count(conn):
    return conn.execute("SELECT COUNT(*) FROM boots").fetchone()[0]


def _part_sums(rows):
    """把一批 1 分钟样本的 per_part JSON 聚合成 {dev: {"w": 扇区, "r": 扇区}}。"""
    out = {}
    for r in rows:
        for dev, d in (r.get("per_part") or {}).items():
            slot = out.setdefault(dev, {"w": 0, "r": 0})
            slot["w"] += int(d.get("w", 0) or 0)
            slot["r"] += int(d.get("r", 0) or 0)
    return out


def part_boot_sums(conn, boot_id):
    """某次开机的分区写入合计（面板在线期间）。"""
    rows = conn.execute("SELECT per_part FROM samples_1m WHERE boot_id=?", (boot_id,)).fetchall()
    return _part_sums({"per_part": json.loads(r[0] or "{}")} for r in rows)


def part_sums_since(conn, since_ts):
    rows = minute_series(conn, since_ts)
    return _part_sums(rows)


def insert_minute(conn, ts, boot_id, sectors_w, sectors_r, per_part):
    with _LOCK:
        conn.execute("INSERT OR REPLACE INTO samples_1m(ts,boot_id,sectors_w,sectors_r,per_part) "
                     "VALUES(?,?,?,?,?)",
                     (int(ts), boot_id, int(sectors_w), int(sectors_r),
                      json.dumps(per_part, ensure_ascii=False)))
        conn.commit()


def minute_series(conn, since_ts):
    rows = conn.execute("SELECT ts,boot_id,sectors_w,sectors_r,per_part FROM samples_1m "
                        "WHERE ts>=? ORDER BY ts", (int(since_ts),)).fetchall()
    return [{"ts": r[0], "boot_id": r[1], "sectors_w": r[2], "sectors_r": r[3],
             "per_part": json.loads(r[4] or "{}")} for r in rows]


def _day_range(date_str, tz=None):
    d = datetime.strptime(date_str, "%Y-%m-%d")
    start = d.timestamp()
    end = (d + timedelta(days=1)).timestamp() - 1
    return int(start), int(end)


def finish_day(conn, date_str):
    """把某一天的 1 分钟样本汇总成日行。无样本时不动已有数据。"""
    ts_from, ts_to = _day_range(date_str)
    row = conn.execute("SELECT SUM(sectors_w),SUM(sectors_r),MIN(ts),MAX(ts),COUNT(*) "
                       "FROM samples_1m WHERE ts BETWEEN ? AND ?", (ts_from, ts_to)).fetchone()
    if not row or not row[4]:
        return False
    with _LOCK:
        conn.execute("INSERT OR REPLACE INTO samples_1d(date,ts_from,ts_to,sectors_w,sectors_r,hours) "
                     "VALUES(?,?,?,?,?,?)",
                     (date_str, ts_from, ts_to, int(row[0] or 0), int(row[1] or 0),
                      round((row[3] - row[2]) / 3600.0, 2) if row[2] and row[3] else 0.0))
        conn.commit()
    return True


def daily_series(conn, days=30):
    """最近 N 天日写入，缺的日子补 0，升序返回。"""
    today = datetime.now().strftime("%Y-%m-%d")
    dates = [(datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
             for i in range(days - 1, -1, -1)]
    rows = dict(conn.execute("SELECT date,sectors_w FROM samples_1d WHERE date<=? AND date>=?",
                             (today, dates[0])).fetchall())
    return [{"date": d, "gb": _gb(rows.get(d, 0))} for d in dates]


def purge_minutes(conn, keep_days):
    if keep_days is None or keep_days <= 0:
        return  # 永久保留
    cutoff = int((datetime.now() - timedelta(days=keep_days)).timestamp())
    with _LOCK:
        conn.execute("DELETE FROM samples_1m WHERE ts<?", (cutoff,))
        conn.commit()


def insert_proc_minute(conn, ts, comm_bytes):
    """落一轮进程写入聚合（comm_bytes: {进程名: 字节增量}）。空轮插占位行标记轮次。"""
    rows = [(int(ts), c, int(b // 1024)) for c, b in comm_bytes.items() if b > 0]
    if not rows:
        rows = [(int(ts), "", 0)]
    with _LOCK:
        conn.executemany("INSERT INTO samples_proc(ts,comm,kb) VALUES(?,?,?)", rows)
        conn.commit()


def proc_top(conn, since_ts, limit=15):
    """窗口内按进程名聚合的写入排行，降序。"""
    rows = conn.execute(
        "SELECT comm, SUM(kb) FROM samples_proc WHERE ts>=? AND comm!='' "
        "GROUP BY comm ORDER BY 2 DESC LIMIT ?", (int(since_ts), int(limit))).fetchall()
    return [{"comm": r[0], "kb": int(r[1])} for r in rows]


def proc_window_total_kb(conn, since_ts):
    row = conn.execute("SELECT COALESCE(SUM(kb),0) FROM samples_proc "
                       "WHERE ts>=? AND comm!=''", (int(since_ts),)).fetchone()
    return int(row[0])


def purge_proc(conn, keep_days=2):
    cutoff = int((datetime.now() - timedelta(days=keep_days)).timestamp())
    with _LOCK:
        conn.execute("DELETE FROM samples_proc WHERE ts<?", (cutoff,))
        conn.commit()


def add_event(conn, ts, kind, text, detail=""):
    with _LOCK:
        conn.execute("INSERT INTO events(ts,kind,text,detail) VALUES(?,?,?,?)",
                     (int(ts), kind, text, detail))
        conn.commit()


def list_events(conn, limit=50):
    rows = conn.execute("SELECT ts,kind,text,detail FROM events ORDER BY id DESC LIMIT ?",
                        (int(limit),)).fetchall()
    return [{"ts": r[0], "kind": r[1], "text": r[2], "detail": r[3]} for r in rows]


def clear_history(conn):
    """清空写入历史与健康事件；boots 保留（累计口径锚点），设置不在这里。"""
    with _LOCK:
        for t in ("samples_1m", "samples_1d", "events", "samples_proc"):
            conn.execute("DELETE FROM " + t)
        conn.commit()


def cumulative(conn):
    """跨重启累计：各次开机的写入计数之和（面板离线期间不计）。"""
    row = conn.execute("SELECT COALESCE(SUM(sectors_w),0),COUNT(*) FROM boots").fetchone()
    first = meta_get(conn, "first_seen")
    since = ""
    if first:
        try:
            since = datetime.fromtimestamp(int(first)).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            since = ""
    return {"gb": _gb(row[0]), "boots": row[1], "since": since}
