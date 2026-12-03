# -*- coding: utf-8 -*-
"""块设备 I/O 与内存换页相关 /proc 读取。

diskstats 每行 17+ 个字段，只关心：
  第 3 列 设备名、第 6 列 读扇区数、第 10 列 写扇区数（512 字节/扇区）。
字段不足的行（老内核或畸形数据）直接跳过。
"""
import os
import re

from .. import config

MMC_NAME = re.compile(r"^mmcblk\d+(p\d+)?$")
BOOT_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def read_diskstats(proc_root=None):
    """{name: {rd_ios, rd_sectors, wr_ios, wr_sectors}}，扇区数原样保留。"""
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    text = _read_text(os.path.join(root, "diskstats"))
    out = {}
    if not text:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 10 or not MMC_NAME.match(parts[2]):
            continue
        try:
            out[parts[2]] = {
                "rd_ios": int(parts[3]),
                "rd_sectors": int(parts[5]),
                "wr_ios": int(parts[7]),
                "wr_sectors": int(parts[9]),
            }
        except ValueError:
            continue
    return out


def read_uptime(proc_root=None):
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    text = _read_text(os.path.join(root, "uptime"))
    if not text:
        return 0.0
    try:
        return float(text.split()[0])
    except (ValueError, IndexError):
        return 0.0


def read_boot_id(proc_root=None):
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    t = _read_text(os.path.join(root, "sys", "kernel", "random", "boot_id"))
    return t if t and BOOT_ID.match(t) else None


def read_swaps(proc_root=None):
    """/proc/swaps 首行是表头；dev 含 mmcblk 视为落在 eMMC 上。"""
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    text = _read_text(os.path.join(root, "swaps"))
    out = []
    if not text:
        return out
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 5 or parts[0] == "Filename":
            continue
        try:
            out.append({"dev": parts[0], "kind": parts[1],
                        "total_kb": int(parts[2]), "used_kb": int(parts[3]),
                        "prio": int(parts[4])})
        except ValueError:
            continue
    return out


def read_vmstat(proc_root=None, keys=("pswpin", "pswpout")):
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    text = _read_text(os.path.join(root, "vmstat"))
    out = {k: 0 for k in keys}
    if not text:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in out:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                continue
    return out


def _read_int(path):
    t = _read_text(path)
    if t is None:
        return None
    try:
        return int(t)
    except ValueError:
        return None


def read_dirty(proc_root=None):
    """刷盘参数。centiseconds 原值返回，换算交给展示层。"""
    root = (proc_root or config.PROC_ROOT).rstrip("/")
    names = ("dirty_writeback_centisecs", "dirty_expire_centisecs",
             "dirty_ratio", "dirty_background_ratio")
    return {n: _read_int(os.path.join(root, "sys", "vm", n)) for n in names}
