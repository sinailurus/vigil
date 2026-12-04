# -*- coding: utf-8 -*-
"""机型、系统版本、温度、刷盘参数、宿主挂载表与分区角色。

系统版本读取顺序：
  1. /host/os-release（compose 只读挂载，最稳）
  2. /proc/1/root/etc/os-release（需要 pid: host）
  3. /etc/os-release（容器自身的，视为 unknown）
"""
import os

from .. import config
from .emmc import STATIC_ROLES

_BASE_IMAGE_HINTS = ("debian", "ubuntu", "alpine", "python", "fedora", "centos", "arch")

ROLE_LABELS = {
    "system": "系统区",
    "logs": "日志区",
    "swap": "交换分区",
    "boot": "启动区",
    "data": "数据区",
    "unknown": "未知",
}


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _parse_os_release(text):
    out = {}
    if not text:
        return out
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"')
    return out


def _read_os(proc_root):
    """返回 (PRETTY_NAME, source)；source ∈ host | container | unknown。"""
    candidates = [
        ("/host/os-release", "host"),
        (os.path.join(proc_root, "1", "root", "etc", "os-release"), "host"),
        ("/etc/os-release", "container"),
    ]
    for path, src in candidates:
        d = _parse_os_release(_read_text(path))
        pretty = d.get("PRETTY_NAME", "")
        if pretty:
            if src == "container" and any(h in pretty.lower() for h in _BASE_IMAGE_HINTS):
                return "", "unknown"
            return pretty, src
    return "", "unknown"


def read_host(proc_root=None, sys_root=None):
    proc_root = (proc_root or config.PROC_ROOT).rstrip("/")
    sys_root = (sys_root or config.SYS_ROOT).rstrip("/")

    model = _read_text(os.path.join(sys_root, "class", "dmi", "id", "product_name"))
    if not model:
        dt = _read_text(os.path.join(proc_root, "device-tree", "model"))
        if dt:
            model = dt.replace("\x00", "").strip()

    os_name, os_source = _read_os(proc_root)

    # 测试钩子：e2e/截图环境下内核号来自夹具，不暴露运行容器自身
    kernel = os.environ.get("VIGIL_KERNEL") or os.uname().release

    temp_c = None
    try:
        hwmons = sorted(os.listdir(os.path.join(sys_root, "class", "hwmon")))
    except OSError:
        hwmons = []
    for hw in hwmons:
        mv = _read_text(os.path.join(sys_root, "class", "hwmon", hw, "temp1_input"))
        if mv:
            try:
                temp_c = round(int(mv) / 1000, 1)
                break
            except ValueError:
                continue

    return {
        "model": model or "",
        "os": os_name,
        "os_source": os_source,
        "kernel": kernel,
        "temp_c": temp_c,
    }


def read_mounts(proc_root=None):
    """/proc/1/mounts，需要 pid: host；读不到返回空表，上层据此降级。"""
    proc_root = (proc_root or config.PROC_ROOT).rstrip("/")
    text = _read_text(os.path.join(proc_root, "1", "mounts"))
    out = []
    if not text:
        return out
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        out.append({"source": parts[0], "mount": parts[1],
                    "fstype": parts[2], "options": parts[3]})
    return out


def resolve_roles(parts, mounts, swaps, override):
    """分区角色解析。优先级：人工修正 > 挂载表 > 内置静态表 > 未知。

    parts: read_partitions 的结果；mounts: read_mounts；swaps: read_swaps
    override: {dev: role}，来自设置里的 roles_override，空串或未知值忽略
    """
    swap_devs = {s["dev"] for s in swaps}
    by_source = {}
    for m in mounts:
        by_source.setdefault(m["source"], []).append(m)

    roles = {}
    for p in parts:
        dev = p["dev"]
        if p.get("kind") == "boot":
            roles[dev] = {"role": "boot", "role_source": "static"}
            continue
        ov = (override or {}).get(dev)
        if isinstance(ov, str) and ov in ROLE_LABELS and ov != "unknown":
            roles[dev] = {"role": ov, "role_source": "override"}
            continue
        if dev in swap_devs:
            roles[dev] = {"role": "swap", "role_source": "mounts"}
            continue
        role = None
        for m in by_source.get("/dev/" + dev, []):
            t, fs = m["mount"], m["fstype"]
            if "/var/log" in t:
                role = "logs"
            elif fs == "swap":
                role = "swap"
            elif t == "/" or t == "/overlay" or t.startswith("/overlay/"):
                role = "system"
            elif t == "/boot" or t.startswith("/boot/"):
                role = "boot"
            elif t.startswith("/volume") or t.startswith("/mnt"):
                role = "data"
            if role:
                break
        if role:
            roles[dev] = {"role": role, "role_source": "mounts"}
        elif STATIC_ROLES.get(p.get("index")):
            roles[dev] = {"role": STATIC_ROLES[p["index"]], "role_source": "static"}
        else:
            roles[dev] = {"role": "unknown", "role_source": "unknown"}
    return roles
