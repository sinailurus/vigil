# -*- coding: utf-8 -*-
"""eMMC sysfs 读取。

sysfs 的寿命寄存器（life_time / pre_eol_info）是开机时的快照，
运行中不会变化，所以界面文案统一写「开机读数」。
所有读取失败都返回 None/空值，绝不抛异常：外部内核接口的形状不可信。
"""
import os
import re

from .. import config

LIFE_LABELS = {i: f"{(i - 1) * 10}~{i * 10}%" for i in range(1, 11)}
LIFE_LABELS[11] = "超限"
PRE_EOL_LABELS = {1: "正常", 2: "警告", 3: "紧急"}

# 内置静态兜底（挂载表不可读时用）。依据：Vigil 真机实测（DXP4800 GT，
# 2026-12-04）+ UGREEN 社区降磨脚本实证 p5=swap；p6/p7 为同一固件家族布局。
# 固件版本间可能差异，优先级仍低于挂载表与人工修正。
STATIC_ROLES = {5: "swap", 6: "logs", 7: "system"}


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            t = f.read().strip()
        return t or None
    except OSError:
        return None


def _read_int(path, base=10):
    t = _read_text(path)
    if t is None:
        return None
    try:
        return int(t, base)
    except ValueError:
        return None


def mask_serial(s):
    """序列号只留头尾各两位，中间打码。输入异常时原样返回空串。"""
    if not isinstance(s, str) or not s.startswith("0x") or len(s) <= 6:
        return s or ""
    body = s[2:]
    return "0x" + body[:2] + "••" + body[-2:]


def read_identity(sys_root=None):
    """芯片身份与容量。type 不是 MMC 时视为没有直通 eMMC。"""
    root = (sys_root or config.SYS_ROOT).rstrip("/")
    base = os.path.join(root, "block", "mmcblk0", "device")
    if _read_text(os.path.join(base, "type")) != "MMC":
        return {"present": False}

    size_sectors = _read_int(os.path.join(root, "block", "mmcblk0", "size")) or 0
    rpmb_mult = _read_int(os.path.join(base, "raw_rpmb_size_mult"), 16) or 0
    enh_sectors = _read_int(os.path.join(base, "enhanced_area_size"), 16) or 0
    boot_parts = 0
    for i in (0, 1):
        n = _read_int(os.path.join(root, "block", f"mmcblk0boot{i}", "size"))
        if n:
            boot_parts += 1
    return {
        "present": True,
        "dev": "mmcblk0",
        "name": _read_text(os.path.join(base, "name")),
        "manfid": _read_text(os.path.join(base, "manfid")),
        "oemid": _read_text(os.path.join(base, "oemid")),
        "date": _read_text(os.path.join(base, "date")),
        "serial": _read_text(os.path.join(base, "serial")),
        "fwrev": _read_text(os.path.join(base, "fwrev")),
        "hwrev": _read_text(os.path.join(base, "hwrev")),
        "capacity_bytes": size_sectors * 512,
        "rpmb_bytes": rpmb_mult * 131072,
        # ENH_SIZE 的单位是 KCIB（512 字节 × 1024）
        "enhanced_bytes": enh_sectors * 512 * 1024,
        "boot_parts": boot_parts,
    }


def read_life(sys_root=None):
    """寿命档位（A/B 两组）与备用块预警。

    life_time 形如「0x01 0x01」，两组分别是 Type A / Type B，
    界面取较差者（数值较大者）展示。0x00 表示寄存器未定义。
    """
    root = (sys_root or config.SYS_ROOT).rstrip("/")
    base = os.path.join(root, "block", "mmcblk0", "device")

    life_a = life_b = None
    t = _read_text(os.path.join(base, "life_time"))
    if t:
        parts = t.split()
        if len(parts) == 2:
            try:
                life_a = int(parts[0], 16)
                life_b = int(parts[1], 16)
            except ValueError:
                life_a = life_b = None
    eol = _read_int(os.path.join(base, "pre_eol_info"), 16)

    level = max(x for x in (life_a, life_b) if x is not None) if (life_a or life_b) else None
    return {
        "life_a": life_a,
        "life_b": life_b,
        "pre_eol": eol,
        "level": level,
        "life_label": LIFE_LABELS.get(level, "未定义"),
        "pre_eol_label": PRE_EOL_LABELS.get(eol, "未定义"),
        "life_source": "boot",
    }


def read_partitions(sys_root=None):
    """分区表，含 boot0/boot1（kind=boot）。start/size 单位都是扇区。"""
    root = (sys_root or config.SYS_ROOT).rstrip("/")
    base = os.path.join(root, "block", "mmcblk0")
    out = []
    try:
        entries = os.listdir(base)
    except OSError:
        return out
    pat = re.compile(r"^mmcblk0p(\d+)$")
    for name in entries:
        m = pat.match(name)
        if m:
            start = _read_int(os.path.join(base, name, "start"))
            size = _read_int(os.path.join(base, name, "size"))
            if start is None or size is None:
                continue
            out.append({"dev": name, "index": int(m.group(1)), "kind": "part",
                        "start_sector": start, "size_bytes": size * 512})
    out.sort(key=lambda r: r["index"])
    for i in (0, 1):
        n = _read_int(os.path.join(root, "block", f"mmcblk0boot{i}", "size"))
        if n:
            out.append({"dev": f"mmcblk0boot{i}", "index": None, "kind": "boot",
                        "start_sector": None, "size_bytes": n * 512})
    return out


def read_zram(sys_root=None):
    """zram 设备列表，用于 swap 卡展示。"""
    root = (sys_root or config.SYS_ROOT).rstrip("/")
    out = []
    try:
        names = sorted(n for n in os.listdir(os.path.join(root, "block")) if n.startswith("zram"))
    except OSError:
        return out
    for name in names:
        size = _read_int(os.path.join(root, "block", name, "disksize"))
        if size:
            out.append({"dev": name, "size_bytes": size})
    return out
