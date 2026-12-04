# -*- coding: utf-8 -*-
"""readers 单测：正常值、边界值、畸形夹具全部不许抛异常。"""
import os

from app.readers import blockio, emmc, host

HOST = os.path.join(os.path.dirname(__file__), "fixtures", "host")
BAD = os.path.join(os.path.dirname(__file__), "fixtures", "host-bad")
EMPTY = os.path.join(os.path.dirname(__file__), "fixtures", "empty")
SYS = os.path.join(HOST, "sys")
PROC = os.path.join(HOST, "proc")


def test_identity_normal():
    d = emmc.read_identity(SYS)
    assert d["present"] is True
    assert d["name"] == "CG1051"
    assert d["date"] == "08/2025"
    assert d["capacity_bytes"] == 122142720 * 512
    assert d["rpmb_bytes"] == 0x20 * 131072
    assert d["boot_parts"] == 1


def test_identity_empty_tree():
    assert emmc.read_identity(os.path.join(EMPTY, "sys")) == {"present": False}
    assert emmc.read_partitions(os.path.join(EMPTY, "sys")) == []
    assert emmc.read_zram(os.path.join(EMPTY, "sys")) == []


def test_life_normal():
    d = emmc.read_life(SYS)
    assert (d["life_a"], d["life_b"], d["pre_eol"], d["level"]) == (1, 1, 1, 1)
    assert d["life_label"] == "0~10%"
    assert d["pre_eol_label"] == "正常"
    assert d["life_source"] == "boot"


def test_life_boundary_labels():
    assert emmc.LIFE_LABELS[10] == "90~100%"
    assert emmc.LIFE_LABELS[11] == "超限"
    assert emmc.LIFE_LABELS.get(12) is None
    assert emmc.PRE_EOL_LABELS[3] == "紧急"


def test_life_malformed():
    d = emmc.read_life(os.path.join(BAD, "sys"))
    assert d["life_a"] is None and d["life_b"] is None
    assert d["life_label"] == "未定义"
    assert d["pre_eol"] is None
    assert d["pre_eol_label"] == "未定义"


def test_partitions_sorted_with_boot():
    parts = emmc.read_partitions(SYS)
    assert [p["index"] for p in parts if p["kind"] == "part"] == [5, 6, 7]
    p5 = next(p for p in parts if p["dev"] == "mmcblk0p5")
    assert p5["start_sector"] == 1024000
    assert p5["size_bytes"] == 8388608 * 512
    boots = [p for p in parts if p["kind"] == "boot"]
    assert len(boots) == 1 and boots[0]["dev"] == "mmcblk0boot0"


def test_diskstats_filter_and_fields():
    d = blockio.read_diskstats(PROC)
    assert "sda" not in d
    assert set(d) == {"mmcblk0", "mmcblk0p5", "mmcblk0p6", "mmcblk0p7"}
    assert d["mmcblk0"]["wr_sectors"] == 51200
    assert d["mmcblk0"]["rd_sectors"] == 102400
    assert d["mmcblk0p7"]["wr_sectors"] == 25600


def test_diskstats_malformed():
    d = blockio.read_diskstats(os.path.join(BAD, "proc"))
    # 字段不足的整盘行被跳过，合法的分区行保留
    assert "mmcblk0" not in d and d["mmcblk0p7"]["wr_sectors"] == 25600


def test_uptime_bootid_swaps_vmstat_dirty():
    assert blockio.read_uptime(PROC) == 256000.5
    assert blockio.read_uptime(os.path.join(BAD, "proc")) == 0.0
    assert blockio.read_boot_id(PROC) == "11111111-2222-3333-4444-555555555555"
    assert blockio.read_boot_id(os.path.join(BAD, "proc")) is None
    swaps = blockio.read_swaps(PROC)
    assert len(swaps) == 1 and swaps[0]["dev"] == "/dev/zram0"
    assert swaps[0]["total_kb"] == 2048000 and swaps[0]["used_kb"] == 310000
    assert blockio.read_swaps(os.path.join(BAD, "proc")) == []
    v = blockio.read_vmstat(PROC)
    assert v == {"pswpin": 0, "pswpout": 0}
    d = blockio.read_dirty(PROC)
    assert d["dirty_writeback_centisecs"] == 600
    assert d["dirty_expire_centisecs"] == 3000
    assert d["dirty_ratio"] == 20 and d["dirty_background_ratio"] == 10
    assert blockio.read_dirty(os.path.join(BAD, "proc"))["dirty_writeback_centisecs"] is None


def test_identity_malformed_size():
    d = emmc.read_identity(os.path.join(BAD, "sys"))
    assert d["present"] is True
    assert d["capacity_bytes"] == 0
    assert d["serial"] is None


def test_mask_serial():
    assert emmc.mask_serial("0x1ad8c027") == "0x1a••27"
    assert emmc.mask_serial("0xab") == "0xab"
    assert emmc.mask_serial(None) == ""
    assert emmc.mask_serial("nonsense") == "nonsense"


def test_zram():
    z = emmc.read_zram(SYS)
    assert len(z) == 1 and z[0]["dev"] == "zram0" and z[0]["size_bytes"] == 2147483648


def test_host_info():
    d = host.read_host(PROC, SYS)
    assert d["model"] == "DXP4800 GT"
    assert d["os"] == "UGOS Pro 1.21.3"
    assert d["os_source"] == "host"
    assert isinstance(d["kernel"], str) and d["kernel"]
    assert d["temp_c"] == 48.0


def test_mounts_and_roles():
    mounts = host.read_mounts(PROC)
    assert len(mounts) == 3
    parts = emmc.read_partitions(SYS)
    swaps = blockio.read_swaps(PROC)

    roles = host.resolve_roles(parts, mounts, swaps, {})
    assert roles["mmcblk0p7"] == {"role": "system", "role_source": "mounts"}
    assert roles["mmcblk0p6"] == {"role": "logs", "role_source": "mounts"}
    assert roles["mmcblk0p5"] == {"role": "swap", "role_source": "static"}
    assert roles["mmcblk0boot0"] == {"role": "boot", "role_source": "static"}

    # 真机形态：p7 挂 /overlay（DXP4800 GT 实测）而非 /
    ov_mounts = [m if m["source"] != "/dev/mmcblk0p7" else
                 {**m, "mount": "/overlay"} for m in mounts]
    roles = host.resolve_roles(parts, ov_mounts, swaps, {})
    assert roles["mmcblk0p7"] == {"role": "system", "role_source": "mounts"}

    roles = host.resolve_roles(parts, mounts, swaps, {"mmcblk0p6": "data"})
    assert roles["mmcblk0p6"] == {"role": "data", "role_source": "override"}

    # 挂载表不可读：回落到静态表（p5/p6/p7 有内置兜底）
    roles = host.resolve_roles(parts, [], swaps, {})
    assert roles["mmcblk0p7"] == {"role": "system", "role_source": "static"}
    assert roles["mmcblk0p6"] == {"role": "logs", "role_source": "static"}
    assert roles["mmcblk0p5"]["role"] == "swap"

    # 非法 override 值忽略
    roles = host.resolve_roles(parts, [], swaps, {"mmcblk0p5": "hacker"})
    assert roles["mmcblk0p5"]["role_source"] == "static"
