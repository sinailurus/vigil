# -*- coding: utf-8 -*-
"""宿主进程 IO 快照（pid: host 模式下容器内 /proc 即宿主 /proc）。

读权限模型：/proc/<pid>/io 要求与目标进程同 uid 或 CAP_SYS_PTRACE。
现网容器为 root + pid: host，compose 补 cap_add: [SYS_PTRACE] 后可全量读取；
无权限时 io 打不开，readable/total 下降，前端据此给引导提示。

单位注意（2026-12-05 实测标定）：write_bytes 的 man 手册写 kB，实际单位是
字节——照文档换算会虚高 1024 倍，教训清单 4b。
"""
import os

from .. import config


def read_proc_io():
    """扫全部进程，返回 {"snap": {pid: bytes}, "comms": {pid: comm}, "readable": n, "total": n}。"""
    snap, comms = {}, {}
    total = readable = 0
    try:
        pids = [p for p in os.listdir(config.PROC_ROOT) if p.isdigit()]
    except OSError:
        return {"snap": {}, "comms": {}, "readable": 0, "total": 0}
    total = len(pids)
    for p in pids:
        try:
            with open(os.path.join(config.PROC_ROOT, p, "io"), "rb") as f:
                w = None
                for line in f:
                    if line.startswith(b"write_bytes:"):
                        w = int(line.split()[1])
                        break
            if w is None:
                continue
            snap[int(p)] = w
            readable += 1
            try:
                with open(os.path.join(config.PROC_ROOT, p, "comm"), "rb") as f:
                    comms[int(p)] = f.read().decode(errors="replace").strip() or f"pid{p}"
            except OSError:
                comms[int(p)] = f"pid{p}"
        except (OSError, ValueError):
            continue
    return {"snap": snap, "comms": comms, "readable": readable, "total": total}


def capable():
    """pid 1 的 io 读得到 = 权限齐（root + SYS_PTRACE）；夹具/无权限环境返回 False。"""
    try:
        with open(os.path.join(config.PROC_ROOT, "1", "io"), "rb") as f:
            return b"write_bytes" in f.read()
    except OSError:
        return False


CAP_SYS_PTRACE_BIT = 1 << 19  # 0x80000


def has_sys_ptrace():
    """容器内自证：CapEff 是否含 CAP_SYS_PTRACE。

    读 /proc/self/status 无需任何权限，用于区分「部署器丢了 cap_add」与
    「能力在但内核安全模块（yama/AppArmor）拦截」两种失败。
    """
    try:
        with open(os.path.join(config.PROC_ROOT, "self", "status"), "rb") as f:
            for line in f:
                if line.startswith(b"CapEff:"):
                    return bool(int(line.split()[1], 16) & CAP_SYS_PTRACE_BIT)
    except (OSError, ValueError, IndexError):
        pass
    return False
