# -*- coding: utf-8 -*-
"""环境变量与设置文件。路径全部可注入，测试时指向夹具目录。"""
import copy
import json
import os

PROC_ROOT = os.environ.get("VIGIL_PROC_ROOT", "/proc").rstrip("/")
SYS_ROOT = os.environ.get("VIGIL_SYS_ROOT", "/sys").rstrip("/")
DATA_DIR = os.environ.get("VIGIL_DATA_DIR", "/data").rstrip("/")
PORT = int(os.environ.get("VIGIL_PORT", "8686"))
# 分享模式（2026-12-05 临时穿透给朋友看）：禁用数据导出与历史清空接口，
# 前端隐藏对应入口。VIGIL_SHARE_MODE=1 开启；正式版恢复（beta.5+ 默认关）
SHARE_MODE = os.environ.get("VIGIL_SHARE_MODE", "") == "1"

# 容量单位用十进制（GB=1e9），与 eMMC 标称容量一致
GB = 1_000_000_000
MB = 1_000_000

DEFAULT_SETTINGS = {
    "live_interval_s": 10,
    "persist_interval_s": 60,
    "idle_interval_s": 60,
    "idle_after_s": 120,
    "daily_gb_warn": 10,
    "hour_gb_warn": 2,
    "retention_1m_days": 7,
    "scenario_pe": [1000, 3000],
    "scenario_waf": [1, 3, 5],
    "scenario_current": {"pe": 1000, "waf": 5},
    "wallpaper": "builtin",
    "roles_override": {},
}


def db_path() -> str:
    return os.path.join(DATA_DIR, "vigil.db")


def settings_path() -> str:
    return os.path.join(DATA_DIR, "settings.json")


def load_settings() -> dict:
    """读设置文件，缺键用默认补齐；文件损坏时回退默认，不抛异常。"""
    s = copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(settings_path(), encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        return s
    if isinstance(user, dict):
        s.update({k: v for k, v in user.items()})
    return s


def save_settings(d: dict) -> None:
    """原子写，避免写一半被读到残缺 JSON。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = settings_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, settings_path())
