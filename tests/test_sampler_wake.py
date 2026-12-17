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
from app.readers import blockio, procio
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


def test_snapshot_timeout_kills_child(tmp_path, monkeypatch):
    """D 状态挂死防线：子进程快照超时被杀，父进程拿到 TimeoutError 且继续可用。

    真机背景（2026-12-05）：读 D 状态进程的 io 会永久挂起，v0.2.4 心跳停滞
    354 秒——procfs 内核态 read 无法用线程超时/信号打断，只能子进程隔离。
    独立解释器子进程 monkeypatch 够不到，用 script 参数注入 sleep 脚本。
    """
    s = _make_sampler(tmp_path, monkeypatch)
    slow = tmp_path / "slow_snap.py"
    slow.write_text("import time\nprint('null')\ntime.sleep(30)\n")
    t0 = time.time()
    try:
        s._snapshot_with_timeout(timeout=0.5, script=str(slow))
        raised = False
    except TimeoutError:
        raised = True
    assert raised, "慢快照未触发超时"
    assert time.time() - t0 < 6, "超时路径耗时异常（kill 未生效）"
    # 快照函数仍可用于下一轮（父进程未被拖死）
    pio = s._snapshot_with_timeout(timeout=8.0)
    assert "snap" in pio


def test_proc_loop_handles_nonempty_diff(tmp_path, monkeypatch):
    """回归：真实差分（rows 非空）时轮次必须成功出数。

    v0.2.0~0.2.9 全系真机「首轮成功、次轮起必炸」的根因：
    sum(b for _, b in rows) 迭代 dict 得到键（进程名字符串）去解包——
    fixtures 里快照恒同值、差分恒空，炸点从未被沙箱覆盖（Mock 太规整
    测不出真机问题，AGENTS 教训 0 再证）。
    """
    s = _make_sampler(tmp_path, monkeypatch)
    s._snapshot_with_timeout = lambda timeout=8.0, script=None: {
        "snap": {123: 2_500_000_000, 999: 0},
        "comms": {123: "writer", 999: "idle"},
        "readable": 2, "total": 2}
    s.prev_io = {123: 1_000_000_000}  # 上一轮已写 1GB → 本轮差分约 1.4GB
    s.start()
    try:
        deadline = time.time() + 5.0
        while time.time() < deadline and s.io_latest is None:
            time.sleep(0.05)
        assert s.io_latest is not None, "差分非空轮次失败，未出窗"
        assert s.io_latest["total_mb"] > 0, "差分非空但合计为 0"
        assert any(r["comm"] == "writer" for r in s.io_latest["rows"]), "榜首缺写入进程"
        assert s.proc_reader_ts is not None, "差分非空轮次未更新心跳"
    finally:
        s.stop()


def test_snapshot_json_keys_are_int(tmp_path, monkeypatch):
    """JSON 回传键转 int 回归：不转则 proc_io_diff 永远差不出数据（隐藏 bug）。

    JSON 对象键只能为字符串；mp/pickle 时代键是 int，换 JSON 引擎后必须由
    父进程转回，否则 for pid, w in cur.items() 里 prev.get(pid) 永远 miss。
    """
    s = _make_sampler(tmp_path, monkeypatch)
    pio = s._snapshot_with_timeout(timeout=8.0)
    assert all(isinstance(k, int) for k in pio["snap"].keys())
    assert all(isinstance(k, int) for k in pio["comms"].keys())


def test_snapshot_normal_path(tmp_path, monkeypatch):
    s = _make_sampler(tmp_path, monkeypatch)
    pio = s._snapshot_with_timeout(timeout=8.0)
    assert isinstance(pio["snap"], dict)
    assert pio["total"] >= 0


def test_snapshot_no_fd_leak(tmp_path, monkeypatch):
    """fd 纪律：连续快照后 /proc/self/fd 数量不得增长。

    v0.2.5~0.2.7 早期实现的 parent_conn 从不关闭——每轮漏一条 fd，默认上限
    1024，长期跑必耗尽导致 fork 全挂（全局 review 2026-12-05 揪出）。
    """
    s = _make_sampler(tmp_path, monkeypatch)
    fd_dir = "/proc/self/fd"

    def fd_count():
        try:
            return len(os.listdir(fd_dir))
        except OSError:
            return -1

    for _ in range(3):
        s._snapshot_with_timeout(timeout=8.0)      # 预热（导入期 fd 稳定）
    before = fd_count()
    if before < 0:
        return  # 非 Linux 环境跳过
    for _ in range(30):
        s._snapshot_with_timeout(timeout=8.0)
    after = fd_count()
    assert after <= before + 2, f"fd 泄漏：{before} -> {after}"


def test_proc_loop_survives_settings_errors(tmp_path, monkeypatch):
    """线程永活纪律：get_settings 撞 DB 锁抛异常绝不能退出 _proc_loop。

    v0.2.5 真机复盘：get_settings 在外层 try 里，落盘写锁引发
    database-islocked 异常走 break，心跳冻结且事件表无痕——形态与挂死一致。
    """
    import threading
    s = _make_sampler(tmp_path, monkeypatch)
    orig = s.get_settings
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] <= 3:
            raise Exception("database is locked")
        return orig()

    s.get_settings = flaky
    s.start()
    try:
        assert _wait_tick(s, 1, 5.0), "首轮 tick 未完成"
        deadline = time.time() + 15.0
        while time.time() < deadline and s.proc_reader_ts is None:
            time.sleep(0.05)
        assert s.proc_reader_ts is not None, "设置读取连炸 3 次后线程死亡，未恢复心跳"
        assert any(t.name == "vigil-procio" for t in threading.enumerate()), "_proc_loop 线程已退出"
    finally:
        s.stop()


def test_persist_writes_increment_not_accumulated(tmp_path, monkeypatch):
    """落盘口径回归（v0.2.14）：samples_1m 必须是区间增量，不是开机累计。

    v0.2.0~0.2.13 误落 acc 累计值，日切/趋势 SUM 后膨胀成天文数字
    （真机 2026-12-16 显示「日写入 129.9 TB」实为 1440 行累计值求和）。
    """
    conn = store.open_db(os.path.join(tmp_path, "vigil.db"))
    base = config.load_settings()
    base["persist_interval_s"] = 0      # 每轮 tick 都落盘
    base["live_interval_s"] = 1       # 每秒一轮，短窗口内攒够多轮落盘
    base["idle_after_s"] = 99999
    base["idle_interval_s"] = 600
    wr = {"n": 0}

    def fake_diskstats():
        wr["n"] += 1
        # 每轮固定 +10 扇区（首轮 rebase 差分为 0）
        return {DEV: {"rd_sectors": 0, "wr_sectors": 1000 + wr["n"] * 10}}

    monkeypatch.setattr(blockio, "read_diskstats", fake_diskstats)
    monkeypatch.setattr(blockio, "read_boot_id", lambda: "boot-test")
    s = Sampler(conn, settings_provider=lambda: base)
    s.start()
    try:
        assert _wait_tick(s, 4, 8.0), "4 轮 tick 未完成"
    finally:
        s.stop()
    rows = conn.execute("SELECT ts,sectors_w FROM samples_1m ORDER BY ts").fetchall()
    assert rows, "无落盘行"
    acc = sum(r[1] for r in rows)
    # 每轮差分恒为 10 扇区：N 轮落盘合计应 ≈ N×10（首轮 rebase 为 0），
    # 若口径回归成累计值，acc 会达到数十倍以上
    assert acc <= 10 * len(rows) + 10, f"落盘口径回归为累计值：总增 {acc} vs {len(rows)} 行"
    assert acc >= 10, f"增量全为 0：{rows}"
