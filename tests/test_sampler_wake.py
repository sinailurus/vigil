# -*- coding: utf-8 -*-
"""采样器「请求即唤醒」：API touch() 打断闲置长等待，页面打开立即回快档。

背景（2026-12-05 真机）：闲置档间隔长，打开写入来源页会看到 148 秒前的旧
窗——等待中的线程不会因请求提前醒来。修复后 touch() 置位 _wake 事件，
_loop 的 wait 立即返回、下一 tick 马上执行。

断言用 tick_count 而不是秒级时间戳：同一秒内多次 tick 时时间戳撞值会误报
（2026-12-05 实测：fake 被调了 3 次但 ts 全等，直接跑偶然通过纯属整秒错开）。

沙箱无 eMMC，tick 会在磁盘统计处提前返回；因此 monkeypatch 造一个假
mmcblk0 让 tick 走全路径。
"""
import os
import time

from app import config, store
from app.readers import blockio
from app.sampler import DEV, Sampler


def _make_sampler(tmp_path, monkeypatch):
    conn = store.open_db(os.path.join(tmp_path, "vigil.db"))
    base = config.load_settings()
    base["idle_interval_s"] = 600   # 闲置档拉到 600s：不唤醒的话 1 秒内绝不会有第二个 tick
    base["idle_after_s"] = 0        # 启动即进入闲置档，制造长等待场景
    base["live_interval_s"] = 600   # live 档也拉长：只要等待被打断即证明 wake 生效
    wr = {"n": 0}

    def fake_diskstats():
        wr["n"] += 1
        return {DEV: {"rd_sectors": 100, "wr_sectors": 200 + wr["n"] * 10}}

    monkeypatch.setattr(blockio, "read_diskstats", fake_diskstats)
    monkeypatch.setattr(blockio, "read_boot_id", lambda: "boot-test")
    return Sampler(conn, settings_provider=lambda: base)


def _wait_tick(s, count, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if s.tick_count >= count:
            return True
        time.sleep(0.05)
    return False


def test_touch_breaks_idle_wait(tmp_path, monkeypatch):
    s = _make_sampler(tmp_path, monkeypatch)
    s.start()
    assert _wait_tick(s, 1), "首轮 tick 未完成"
    first = s.tick_count
    s.touch()                       # 模拟一次 API 请求
    try:
        # 600s 等待被打断：touch 后 3 秒内 tick_count 必须前进
        assert _wait_tick(s, first + 1, 3.0), "touch 后未出现新 tick，唤醒未生效"
    finally:
        s.stop()


def test_touch_updates_request_ts(tmp_path, monkeypatch):
    s = _make_sampler(tmp_path, monkeypatch)
    before = s.last_request_ts
    time.sleep(0.01)
    s.touch()
    assert s.last_request_ts > before
    assert s._wake.is_set() and s._proc_wake.is_set()


def test_proc_loop_updates_reader_ts(tmp_path, monkeypatch):
    """进程采样独立线程：即使主 tick 提前返回，reader 心跳也独立推进。"""
    s = _make_sampler(tmp_path, monkeypatch)
    s.start()
    try:
        assert _wait_tick(s, 1, 5.0)
        deadline = time.time() + 5.0
        while time.time() < deadline and s.proc_reader_ts is None:
            time.sleep(0.05)
        assert s.proc_reader_ts is not None, "proc_loop 未产出首轮心跳"
        assert s.io_latest is not None
    finally:
        s.stop()
