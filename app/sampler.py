# -*- coding: utf-8 -*-
"""采样线程。

设计要点：
- /proc/diskstats 是累计计数器，任意采样间隔下做差分都精确；
  计数器变小（新盘/异常）按 0 计并重置基准。
- 1 分钟聚合行只写增量，日汇总由「当天样本求和」现算，重启不丢数。
- 所有异常就地捕获，线程永不退出；外部接口读不到就当本轮没发生。
"""
import collections
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta

from . import config, store
from .readers import blockio, emmc, host, procio

DEV = "mmcblk0"


def _fmt_gb_text(gb):
    if gb >= 1000:
        return f"{gb / 1000:.2f} TB"
    return f"{gb:.2f} GB"


def proc_io_diff(prev, cur, comms):
    """两轮 /proc/*/io 快照做差，按进程名聚合（仅 >0）。

    上轮不存在的 pid（新进程/短命进程）跳过：起始值未知，计入会虚报。
    """
    out = {}
    if not prev:
        return out
    for pid, w in cur.items():
        old = prev.get(pid)
        if old is None:
            continue
        d = w - old
        if d > 0:
            name = comms.get(pid) or f"pid{pid}"
            out[name] = out.get(name, 0) + d
    return out


class Sampler:
    def __init__(self, conn, settings_provider=None):
        self.conn = conn
        self.get_settings = settings_provider or config.load_settings
        self.ring = collections.deque(maxlen=60)
        self.prev = None            # 上一轮 diskstats 计数
        self.boot_id = None
        self.acc = {"w": 0, "r": 0, "parts": {}}
        self.last_persist_ts = None
        self.persist_acc = None   # 上次落盘时的 acc 快照：落盘增量 = acc - persist_acc
        self.last_date = None
        self.last_request_ts = time.time()
        self.last_sample_ts = None
        self.interval = None
        self._stop = threading.Event()
        # 给 API 用的缓存
        self.identity = {"present": False}
        self.life = {}
        self.hostinfo = {}
        self.swaps = []
        self.zram = []
        self.dirty = {}
        self.vmstat = {}
        self.parts = []
        self.mounts = []
        self.mounts_readable = False
        # 写入来源（/proc/*/io 差分）
        self.prev_io = None
        self.io_acc = {}          # 落盘窗口内 {comm: bytes} 累计
        self.io_latest = None     # 最新一轮 diff（给 API 实时显示）
        self.io_capable = False
        self.io_readable = 0
        self.io_total = 0
        self.io_lock = threading.Lock()
        self._proc_wake = threading.Event()
        self._proc_stop = threading.Event()
        self.proc_reader_ts = None   # 进程采样线程最近完成时刻（健康心跳）
        self._proc_last_err = 0.0
        self._proc_rounds = 0        # 进程采样轮次计数：区分线程死/轮次卡/每轮失败
        self._proc_fail_streak = 0   # 连续失败轮数：≥3 才记事件（偶发 D 超时降噪）
        self.tick_count = 0
        self._wake = threading.Event()  # API 请求即唤醒：页面打开立即回快档，不等闲置长等待到期
        self._purge_wrong_scale()

    def touch(self):
        """API 请求时调用：刷新活跃时间戳并打断当前等待，下一 tick 立刻执行。"""
        self.last_request_ts = time.time()
        self._wake.set()
        self._proc_wake.set()

    def _purge_wrong_scale(self):
        """一次性清掉 v0.2.13 及之前误按累计口径落盘的 1m/1d 样本（门闩 meta）。

        proc 表与 boots 表口径正确，保留；清后日写入/分区占比历史空白重新积累。
        """
        try:
            if store.meta_get(self.conn, "scale_fix_purged"):
                return
            with store._LOCK, self.conn:
                self.conn.execute("DELETE FROM samples_1m")
                self.conn.execute("DELETE FROM samples_1d")
            store.meta_set(self.conn, "scale_fix_purged", "1")
            store.add_event(self.conn, int(time.time()), "maintenance",
                            "修复落盘口径：历史日写入/趋势样本因口径错误已清空，重新积累")
        except Exception as e:
            print("[vigil] scale purge failed:", type(e).__name__, str(e)[:120])

    # ---------- 生命周期 ----------
    def start(self):
        self.tick()
        t = threading.Thread(target=self._loop, daemon=True, name="vigil-sampler")
        t.start()
        pt = threading.Thread(target=self._proc_loop, daemon=True, name="vigil-procio")
        pt.start()

    def stop(self):
        self._stop.set()
        self._proc_stop.set()

    def _loop(self):
        while not self._stop.is_set():
            self.tick()
            self._wake.wait(self.interval or 10)
            self._wake.clear()

    def _proc_loop(self):
        """进程写入来源独立线程：与主采样解耦。

        读 /proc/<pid>/io 可能因目标进程卡在 D 状态（不可中断 I/O，eMMC 高
        负载机器常见）而永久阻塞——放主循环会拖死全部页面（2026-12-05 真机
        500 秒旧窗），解耦后最坏只冻结写入来源页，其余功能照常。

        且挂死会发生在内核态 read 上：线程超时、信号中断全部无效
        （TASK_UNINTERRUPTIBLE 不响应 EINTR，v0.2.4 真机心跳停滞 354 秒实锤
        首轮可过、次轮挂死）。因此快照读取放进子进程，超时即杀、下轮换新——
        主进程永不阻塞。仅 Linux（容器环境）。

        线程永活纪律（2026-12-05 v0.2.5 真机复盘）：轮次内任何一步（含
        get_settings 的 DB 读取）失败都只跳过本轮，绝不退出线程——v0.2.5
        的 get_settings 撞落盘写锁抛异常走外层 break，心跳冻结形态与挂死
        一致且事件表无痕，真机 356 秒停滞由此而来。
        """
        while not self._proc_stop.is_set():
            try:
                s = self.get_settings()
                interval = (s["idle_interval_s"]
                            if time.time() - self.last_request_ts > s["idle_after_s"]
                            else s["live_interval_s"])
            except Exception as e:
                self._proc_note_error("读设置：" + type(e).__name__)
                self._proc_wake.wait(3)
                self._proc_wake.clear()
                continue
            try:
                pio = self._snapshot_with_timeout()
                # capable 直接从快照推导（pid 1 可读=权限齐）：父线程内不再有任何
                # procfs 读取——capable() 原实现读 /proc/1/io，同样可能被挂起点拖死
                # （v0.2.6 仍停滞 499 秒的剩余嫌疑，2026-12-05 深夜清零）
                with self.io_lock:
                    self.io_readable, self.io_total = pio["readable"], pio["total"]
                    self.io_capable = 1 in pio["snap"]
                    rows = proc_io_diff(self.prev_io, pio["snap"], pio["comms"])
                    for name, b in rows.items():
                        self.io_acc[name] = self.io_acc.get(name, 0) + b
                    self.prev_io = pio["snap"]
                    now = int(time.time())
                    top = sorted(rows.items(), key=lambda kv: -kv[1])[:10]
                    self.io_latest = {"ts": now,
                                      "rows": [{"comm": k, "mb": round(b / config.MB, 2)} for k, b in top],
                                      "total_mb": round(sum(rows.values()) / config.MB, 2)}
                    self.proc_reader_ts = now
            except Exception as e:  # 单轮失败不影响线程存活；连续失败才记事件（降噪）
                self._proc_fail_streak += 1
                if self._proc_fail_streak >= 3 and time.time() - (self._proc_last_err or 0) > 120:
                    self._proc_note_error(
                        f"连续 {self._proc_fail_streak} 轮失败，"
                        f"{type(e).__name__}: {str(e)[:100]}\n{traceback.format_exc()[-500:]}")
            else:
                self._proc_fail_streak = 0
            self._proc_rounds += 1
            self._proc_wake.wait(interval)
            self._proc_wake.clear()

    def _proc_note_error(self, what):
        """采样线程异常限频入事件表（60 秒一条），并保证线程不退出。"""
        try:
            if time.time() - (self._proc_last_err or 0) > 60:
                self._proc_last_err = time.time()
                store.add_event(self.conn, int(time.time()), "sampler",
                                f"进程采样异常：{what}")
        except Exception:
            pass

    def _snapshot_with_timeout(self, timeout=12.0, script=None):
        """独立解释器子进程读 /proc 快照，超时杀掉换新（subprocess 引擎）。

        调用形态（2026-12-05 真机迭代定稿）：绝对路径脚本 + 显式 PYTHONPATH，
        不依赖继承 cwd（script 参数供测试注入慢脚本验证超时路径）；JSON 回
        传，键由父进程转回 int（JSON 对象键只能为字符串，不转则差分永远为
        空——隐藏 bug 修复）。
        """
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if script is None:
            script = os.path.join(base, "app", "readers", "snap_child.py")
        env = dict(os.environ)
        env["PYTHONPATH"] = base + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.Popen(
            [sys.executable, script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            raise TimeoutError(
                "proc snapshot exceeded %.0fs (likely D-state process)" % timeout)
        if proc.returncode != 0 or not out:
            tail = (err or b"")[-200:].decode(errors="replace").strip()
            raise RuntimeError(f"snapshot child rc={proc.returncode} {tail}")
        pio = json.loads(out)
        pio["snap"] = {int(k): int(v) for k, v in pio.get("snap", {}).items()}
        pio["comms"] = {int(k): str(v) for k, v in pio.get("comms", {}).items()}
        pio["readable"] = int(pio.get("readable", 0))
        pio["total"] = int(pio.get("total", 0))
        return pio

    # ---------- 主逻辑 ----------
    def tick(self):
        self.tick_count += 1
        try:
            return self._tick_inner()
        except Exception as e:  # 线程绝不退出，异常进事件表（限频+堆栈尾部，同进程采样）
            try:
                now = int(time.time())
                if now - getattr(self, "_last_tick_err", 0) > 60:
                    self._last_tick_err = now
                    store.add_event(self.conn, now, "sampler",
                                    f"采样异常：{type(e).__name__}: {str(e)[:100]}\n"
                                    f"{traceback.format_exc()[-500:]}")
            except Exception:
                pass
            return self.interval or 10

    def _tick_inner(self):
        now = int(time.time())
        s = self.get_settings()
        stats = blockio.read_diskstats()
        bid = blockio.read_boot_id()
        if not stats or DEV not in stats or not bid:
            self.interval = s["idle_interval_s"]
            return self.interval

        dev = stats[DEV]
        is_new_boot = store.upsert_boot(self.conn, bid, now, dev["wr_sectors"], dev["rd_sectors"])
        boot_count = store.boot_count(self.conn)

        rebase = False
        if self.boot_id is None:
            self.boot_id = bid
            if store.meta_get(self.conn, "boot_id") not in (None, "", bid):
                store.add_event(self.conn, now, "boot",
                                f"开机 · 第 {boot_count} 次",
                                f"累计写入续接 {_fmt_gb_text(store.cumulative(self.conn)['gb'])}")
            rebase = True
        elif bid != self.boot_id or is_new_boot:
            store.add_event(self.conn, now, "boot",
                            f"开机 · 第 {boot_count} 次",
                            f"累计写入续接 {_fmt_gb_text(store.cumulative(self.conn)['gb'])}")
            self.boot_id = bid
            rebase = True
        store.meta_set(self.conn, "boot_id", bid)
        if rebase:
            # 开机切换：落盘基准对齐当前累计，增量不跨开机混算
            self.persist_acc = {"w": self.acc["w"], "r": self.acc["r"],
                                "parts": dict(self.acc["parts"])}

        # ---- 差分 ----
        d_w = d_r = 0
        part_delta = {}
        if not rebase and self.prev:
            pd = self.prev
            d_w = max(dev["wr_sectors"] - pd.get(DEV, (0, 0))[1], 0)
            d_r = max(dev["rd_sectors"] - pd.get(DEV, (0, 0))[0], 0)
            for name, c in stats.items():
                if name == DEV or name not in pd:
                    continue
                pw = max(c["wr_sectors"] - pd[name][1], 0)
                if pw:
                    part_delta[name] = pw
        self.prev = {name: (c["rd_sectors"], c["wr_sectors"]) for name, c in stats.items()}

        interval = max(now - (self.last_sample_ts or now), 1) if not rebase else s["live_interval_s"]
        self.last_sample_ts = now
        if not rebase:
            w_bytes = d_w * 512
            r_bytes = d_r * 512
            self.ring.append({
                "t": now,
                "mb_day_w": round(w_bytes / interval * 86400 / config.MB, 1),
                "mb_day_r": round(r_bytes / interval * 86400 / config.MB, 1),
                "w": w_bytes, "r": r_bytes,
            })
            self.acc["w"] += d_w
            self.acc["r"] += d_r
            for name, pw in part_delta.items():
                self.acc["parts"].setdefault(name, 0)
                self.acc["parts"][name] += pw

        # ---- 进程写入来源：由 _proc_loop 独立线程采样（见其 docstring），主循环只消费 ----

        # ---- 1 分钟落盘 ----
        if self.last_persist_ts is None:
            self.last_persist_ts = now
        elif now - self.last_persist_ts >= s["persist_interval_s"]:
            with self.io_lock:
                io_acc_copy = self.io_acc
                self.io_acc = {}
            # 落盘区间增量（v0.2.14 修复：此前误落 acc 累计值，日切/趋势 SUM 后膨胀成天文数字）
            pa = self.persist_acc or {"w": 0, "r": 0, "parts": {}}
            dw = max(self.acc["w"] - pa["w"], 0)
            dr = max(self.acc["r"] - pa["r"], 0)
            pd_parts = {}
            for k, v in self.acc["parts"].items():
                d = v - pa["parts"].get(k, 0)
                if d > 0:
                    pd_parts[k] = {"w": d, "r": 0}
            store.insert_minute(self.conn, now, bid, dw, dr, pd_parts)
            store.insert_proc_minute(self.conn, now, io_acc_copy)
            self.persist_acc = {"w": self.acc["w"], "r": self.acc["r"],
                                "parts": dict(self.acc["parts"])}
            self.last_persist_ts = now

        # ---- 日切：收昨日、清过期、重置阈值标记 ----
        today = datetime.now().strftime("%Y-%m-%d")
        if self.last_date and today != self.last_date:
            store.finish_day(self.conn, self.last_date)
            store.purge_minutes(self.conn, s["retention_1m_days"])
            store.purge_proc(self.conn, 2)
            store.meta_set(self.conn, "warn_date", "")
        self.last_date = today

        # ---- 健康寄存器：变化即记事件 ----
        life = emmc.read_life()
        self.life = life
        first_run = store.meta_get(self.conn, "life_a") is None
        if first_run:
            store.meta_set(self.conn, "life_first", life["level"] or 0)
        if life["level"] is not None:
            old = store.meta_get(self.conn, "life_a")
            if old is not None and str(life["level"]) != str(old):
                store.add_event(self.conn, now, "tier",
                                f"寿命档位变化 {emmc.LIFE_LABELS.get(int(old), '未定义')} → {life['life_label']}",
                                json.dumps({"life_a": life["life_a"], "life_b": life["life_b"]}))
            if str(life["level"]) != str(old):
                store.meta_set(self.conn, "life_a", life["level"])
        if life["pre_eol"] is not None:
            old_eol = store.meta_get(self.conn, "pre_eol")
            if old_eol is not None and str(life["pre_eol"]) != str(old_eol):
                store.add_event(self.conn, now, "pre_eol",
                                f"备用块预警 {emmc.PRE_EOL_LABELS.get(int(old_eol), '未定义')} → {life['pre_eol_label']}")
            if str(life["pre_eol"]) != str(old_eol):
                store.meta_set(self.conn, "pre_eol", life["pre_eol"])

        # ---- 宿主信息：版本变化记事件 ----
        self.hostinfo = host.read_host()
        self.swaps = blockio.read_swaps()
        self.zram = emmc.read_zram()
        self.dirty = blockio.read_dirty()
        self.vmstat = blockio.read_vmstat()
        old_os = store.meta_get(self.conn, "firmware_version")
        if old_os is None:
            store.meta_set(self.conn, "firmware_version", self.hostinfo["os"] or "")
        elif self.hostinfo["os"] and self.hostinfo["os"] != old_os:
            store.add_event(self.conn, now, "firmware",
                            f"系统版本 {old_os or '未知'} → {self.hostinfo['os']}")
            store.meta_set(self.conn, "firmware_version", self.hostinfo["os"])
        if not store.meta_get(self.conn, "first_seen"):
            store.meta_set(self.conn, "first_seen", now)
        if self.parts:
            pass
        self.parts = emmc.read_partitions() or self.parts
        self.mounts = host.read_mounts()
        self.mounts_readable = bool(self.mounts)
        self.identity = emmc.read_identity()

        # ---- 阈值事件（当天 / 当小时各记一次）----
        self._thresholds(now, today, s)

        self.interval = (s["idle_interval_s"]
                         if now - self.last_request_ts > s["idle_after_s"] else s["live_interval_s"])
        return self.interval

    def _thresholds(self, now, today, s):
        midnight = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        row = self.conn.execute("SELECT COALESCE(SUM(sectors_w),0) FROM samples_1m WHERE ts>=?",
                                (midnight,)).fetchone()
        today_gb = row[0] * 512 / config.GB
        if today_gb >= s["daily_gb_warn"] and store.meta_get(self.conn, "warn_date") != today:
            store.add_event(self.conn, now, "threshold",
                            f"日写入达到 {s['daily_gb_warn']:g} GB（当前 {_fmt_gb_text(today_gb)}）")
            store.meta_set(self.conn, "warn_date", today)

        row = self.conn.execute("SELECT COALESCE(SUM(sectors_w),0) FROM samples_1m WHERE ts>=?",
                                (now - 3600,)).fetchone()
        hour_gb = row[0] * 512 / config.GB
        bucket = str(now // 3600)
        if hour_gb >= s["hour_gb_warn"] and store.meta_get(self.conn, "hour_warn") != bucket:
            store.add_event(self.conn, now, "threshold",
                            f"小时写入达到 {s['hour_gb_warn']:g} GB（当前 {_fmt_gb_text(hour_gb)}）")
            store.meta_set(self.conn, "hour_warn", bucket)

    # ---------- 给 API 的读取 ----------
    def snapshot(self):
        return {
            "identity": self.identity,
            "life": self.life,
            "host": self.hostinfo,
            "swaps": self.swaps,
            "zram": self.zram,
            "dirty": self.dirty,
            "vmstat": self.vmstat,
            "parts": self.parts,
            "mounts": self.mounts,
            "mounts_readable": self.mounts_readable,
            "ring": list(self.ring),
            "boot_id": self.boot_id,
            "last_sample_ts": self.last_sample_ts,
            "interval": self.interval,
            "procio": {"capable": self.io_capable, "readable": self.io_readable,
                       "total": self.io_total, "latest": self.io_latest},
        }

    def apply_settings(self):
        """设置变化后让空闲判断立刻按新间隔生效。"""
        self.last_request_ts = 0.0
