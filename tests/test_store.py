# -*- coding: utf-8 -*-
"""store 单测：开机续接、1 分钟样本、日汇总、保留策略、事件。"""
import time
from datetime import datetime, timedelta

import pytest

from app import store


@pytest.fixture()
def conn(tmp_path):
    return store.open_db(str(tmp_path / "t.db"))


def test_upsert_boot(conn):
    now = int(time.time())
    assert store.upsert_boot(conn, "aaa", now, 1000, 100) is True
    assert store.upsert_boot(conn, "aaa", now + 10, 500, 50) is False   # 计数取最大值
    row = store.boot_row(conn, "aaa")
    assert row["sectors_w"] == 1000 and row["last_ts"] == now + 10
    assert store.upsert_boot(conn, "bbb", now + 20, 2000, 200) is True
    assert store.boot_count(conn) == 2


def test_cumulative_across_boots(conn):
    now = int(time.time())
    store.upsert_boot(conn, "aaa", now, 1_000_000_000, 0)
    store.upsert_boot(conn, "bbb", now + 5, 2_000_000_000, 0)
    store.meta_set(conn, "first_seen", now)
    c = store.cumulative(conn)
    assert c["gb"] == round(3_000_000_000 * 512 / 1e9, 2)
    assert c["boots"] == 2 and c["since"]


def test_minute_series(conn):
    store.insert_minute(conn, 1000, "aaa", 10, 5, {"mmcblk0p7": {"w": 8, "r": 0}})
    store.insert_minute(conn, 1060, "aaa", 12, 6, {})
    store.insert_minute(conn, 500, "zzz", 1, 1, {})
    rows = store.minute_series(conn, 900)
    assert len(rows) == 2 and rows[0]["per_part"]["mmcblk0p7"]["w"] == 8


def test_finish_day_and_series(conn):
    base = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0)
    ts0 = int(base.timestamp())
    total = 0
    for i in range(3):
        store.insert_minute(conn, ts0 + i * 60, "aaa", 1_000_000, 100, {})
        total += 1_000_000
    assert store.finish_day(conn, base.strftime("%Y-%m-%d")) is True
    rows = store.daily_series(conn, days=3)
    assert rows[-1]["gb"] == round(total * 512 / 1e9, 2)
    # 无样本的日子补 0
    assert any(r["gb"] == 0 for r in rows)


def test_finish_day_without_samples(conn):
    assert store.finish_day(conn, "2026-01-01") is False


def test_purge_minutes(conn):
    now = int(time.time())
    old = int((datetime.now() - timedelta(days=10)).timestamp())
    store.insert_minute(conn, old, "aaa", 1, 1, {})
    store.insert_minute(conn, now, "aaa", 2, 2, {})
    store.purge_minutes(conn, keep_days=7)
    assert [r["ts"] for r in store.minute_series(conn, 0)] == [now]


def test_purge_minutes_zero_means_forever(conn):
    """保留 0 天=永久：不清理任何样本（含远超保留期的）。"""
    old = int((datetime.now() - timedelta(days=999)).timestamp())
    store.insert_minute(conn, old, "aaa", 1, 1, {})
    store.purge_minutes(conn, keep_days=0)
    assert len(store.minute_series(conn, 0)) == 1, "永久保留被清掉了"
    store.purge_minutes(conn, keep_days=7)  # 正常保留期仍会清
    assert store.minute_series(conn, 0) == []


def test_events(conn):
    store.add_event(conn, 100, "boot", "开机 · 第 1 次", "detail")
    store.add_event(conn, 200, "tier", "档位变化")
    ev = store.list_events(conn, limit=1)
    assert ev[0]["kind"] == "tier" and ev[0]["ts"] == 200
    ev = store.list_events(conn, limit=10)
    assert ev[-1]["detail"] == "detail"


def test_meta(conn):
    assert store.meta_get(conn, "k") is None
    store.meta_set(conn, "k", "v1")
    store.meta_set(conn, "k", "v2")
    assert store.meta_get(conn, "k") == "v2"
