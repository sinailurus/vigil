# -*- coding: utf-8 -*-
"""给 e2e/截图用的假数据种子。

思路：直接往运行库写入 36 次历史开机（凑出约 1.4 TB 累计）、30 天日汇总、
近 60 分钟样本与几条事件；当前开机用夹具的 boot_id，让采样线程的首轮
upsert 与种子数据合并而不是另起一行。数值全部虚构。

注意：调用方必须先设好 VIGIL_* 环境变量再导入本模块（config 在 import 时读环境）。
"""
import random
import time
from datetime import datetime, timedelta

from app import store

BOOT_CURRENT = "11111111-2222-3333-4444-555555555555"


def seed(conn):
    rnd = random.Random(19)
    now = int(time.time())

    # 历史开机：36 次 × 约 39.6 GB ≈ 1.43 TB
    for i in range(36):
        bid = f"seed-{i:04d}-{rnd.getrandbits(32):08x}"
        store.upsert_boot(conn, bid, now - (40 - i) * 86400,
                          77_400_000 + rnd.randint(-2_000_000, 2_000_000), 0)
    # 当前开机：与夹具 boot_id 合并，写入计数凑出 11.9 GB
    store.upsert_boot(conn, BOOT_CURRENT, now - 255600, 23_242_432, 4_890_000)

    # 近 30 天日汇总（今天不写，由当日样本现算）
    for i in range(30, 0, -1):
        day = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
        ts_from = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
        gb = rnd.uniform(2.2, 5.8)
        sectors = int(gb * 1e9 / 512)
        conn.execute("INSERT OR REPLACE INTO samples_1d"
                     "(date,ts_from,ts_to,sectors_w,sectors_r,hours) VALUES(?,?,?,?,?,?)",
                     (day, ts_from, ts_from + 86399, sectors, int(sectors * 0.18), 24.0))
    conn.commit()

    # 近 26 小时样本：约 4 GB/天 折到每分钟，p7 承担约八成（24h 视图有完整柱形）
    for i in range(26 * 60, 0, -1):
        ts = now - i * 60
        w = int(2.7e6 * (0.6 + rnd.random() * 0.8) / 512)
        p7 = int(w * 0.768)
        store.insert_minute(conn, ts, BOOT_CURRENT, w, int(w * 0.2),
                            {"mmcblk0p7": {"w": p7, "r": 0},
                             "mmcblk0p6": {"w": w - p7, "r": 0}})

    store.add_event(conn, now - 255600, "boot", "开机 · 第 37 次", "累计写入续接 1.43 TB")
    store.add_event(conn, now - 3 * 86400, "firmware", "系统版本 UGOS Pro 1.21.2 → UGOS Pro 1.21.3")
    store.meta_set(conn, "first_seen", now - 40 * 86400)
    store.meta_set(conn, "life_first", 1)
