# -*- coding: utf-8 -*-
"""API 单测：契约字段齐全、畸形夹具不 500、设置校验、壁纸、导出。"""
import io
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import APP_VERSION, config
from app.main import app

client = TestClient(app)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True and d["version"] == APP_VERSION


def test_index_placeholder():
    r = client.get("/")
    assert r.status_code == 200


def test_overview_fields():
    r = client.get("/api/overview")
    assert r.status_code == 200
    d = r.json()
    for key in ("version", "now", "device", "emmc", "boot", "live", "partitions",
                "swap", "daily", "cumulative", "scenarios", "events", "freshness"):
        assert key in d, key
    assert d["emmc"]["present"] is True
    assert d["emmc"]["serial_masked"] == "0x1a••27"
    assert d["emmc"]["status"] == "normal"
    assert d["emmc"]["capacity_bytes"] == 122142720 * 512
    assert d["device"]["model"] == "DXP4800 GT"
    assert d["device"]["os"] == "UGOS Pro 1.21.3"
    assert d["boot"]["hours"] > 0
    assert d["swap"]["emmc_enabled"] is False
    assert d["swap"]["zram_total_mb"] == 2147  # 十进制 MB（契约 MB=1e6）
    assert d["swap"]["dirty_writeback_cs"] == 600
    assert isinstance(d["partitions"], list)


def test_overview_fields_missing_device():
    """没有 eMMC 的机器：overview 仍 200，present=false。

    用冻结的 stub sampler：真 sampler 的后台线程会随 tick 覆盖 identity，
    与断言竞态（2026-12-05 曾因解耦线程改变时序而间歇失败）。
    """
    from types import SimpleNamespace
    from app.api import ctx
    real = ctx["sampler"]
    stub = SimpleNamespace(snapshot=lambda: {
        "identity": {"present": False}, "life": {}, "host": {},
        "boot_id": None, "swaps": [], "zram": [], "parts": [], "mounts": [],
        "mounts_readable": False, "ring": [], "acc": {"w": 0, "r": 0},
        "dirty": {}, "vmstat": {}, "interval": 10, "last_sample_ts": None,
    }, io_capable=False, io_readable=0, io_total=0, io_latest=None,
        proc_reader_ts=None, tick_count=0, last_sample_ts=None)
    ctx["sampler"] = stub
    try:
        r = client.get("/api/overview")
        assert r.status_code == 200
        assert r.json()["emmc"]["present"] is False
    finally:
        ctx["sampler"] = real


def test_status_rule():
    from app.api import _status_from
    assert _status_from(1, 1) == "normal"
    assert _status_from(10, 1) == "watch"
    assert _status_from(3, 2) == "watch"
    assert _status_from(11, 1) == "warn"
    assert _status_from(3, 3) == "warn"
    assert _status_from(None, None) == "normal"


def test_trends_ranges():
    for rng in ("10m", "24h", "30d", "365d"):
        r = client.get(f"/api/trends?range={rng}")
        assert r.status_code == 200, rng
        d = r.json()
        assert d["range"] == rng
        assert "points" in d and "cumulative" in d and "interval_s" in d
    assert client.get("/api/trends?range=abc").status_code == 422


def test_partitions_shape():
    r = client.get("/api/partitions")
    assert r.status_code == 200
    d = r.json()
    assert d["disk"]["dev"] == "mmcblk0"
    assert d["mounts_readable"] is True
    rows = {row["dev"]: row for row in d["rows"]}
    assert rows["mmcblk0p7"]["role"] == "system"
    assert rows["mmcblk0p6"]["role"] == "logs"
    assert rows["mmcblk0p5"]["role"] == "swap"
    assert "mmcblk0boot0" in rows


def test_put_roles_flow():
    r = client.put("/api/partitions/roles", json={"mmcblk0p6": "data"})
    assert r.status_code == 200
    rows = {row["dev"]: row for row in r.json()["rows"]}
    assert rows["mmcblk0p6"]["role"] == "data"
    assert rows["mmcblk0p6"]["role_source"] == "override"
    # 非法角色
    assert client.put("/api/partitions/roles",
                      json={"mmcblk0p6": "hacker"}).status_code == 422
    # auto 恢复
    r = client.put("/api/partitions/roles", json={"mmcblk0p6": "auto"})
    assert r.json()["rows"][-1] is not None
    rows = {row["dev"]: row for row in r.json()["rows"]}
    assert rows["mmcblk0p6"]["role_source"] == "mounts"


def test_calendar_default_90():
    r = client.get("/api/calendar")
    assert r.status_code == 200
    assert len(r.json()["days"]) == 90
    assert client.get("/api/calendar?days=365").status_code == 200


def test_events():
    r = client.get("/api/events?limit=10")
    assert r.status_code == 200
    assert isinstance(r.json()["events"], list)


def test_settings_roundtrip():
    r = client.get("/api/settings")
    assert r.status_code == 200
    s = r.json()
    assert s["live_interval_s"] == 10
    s2 = dict(s)
    s2["live_interval_s"] = 15
    assert client.put("/api/settings", json=s2).status_code == 200
    assert client.get("/api/settings").json()["live_interval_s"] == 15


def test_settings_validation():
    s = client.get("/api/settings").json()
    bad = dict(s)
    bad["live_interval_s"] = 3
    assert client.put("/api/settings", json=bad).status_code == 422
    bad = dict(s)
    bad["scenario_current"] = {"pe": 7777, "waf": 3}
    assert client.put("/api/settings", json=bad).status_code == 422
    bad = dict(s)
    bad["roles_override"] = {"mmcblk0p6": "hacker"}
    assert client.put("/api/settings", json=bad).status_code == 422
    bad = dict(s)
    bad["unknown_field"] = 1
    assert client.put("/api/settings", json=bad).status_code == 422


def test_wallpaper_upload_and_reset():
    # 1×1 PNG（最小合法 PNG 头）
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d494844520000000100000001080600000"
        "01f15c4890000000d4944415478da6364f80f000301010018dd8db000"
        "00000049454e44ae426082")
    r = client.post("/api/wallpaper", files={"file": ("w.png", io.BytesIO(png), "image/png")})
    assert r.status_code == 200
    assert client.get("/bg/user.jpg").status_code == 200
    # 类型拒绝
    r = client.post("/api/wallpaper",
                    files={"file": ("w.txt", io.BytesIO(b"x"), "text/plain")})
    assert r.status_code == 415
    # 体积拒绝
    big = io.BytesIO(b"\x00" * (5 * 1024 * 1024 + 1))
    r = client.post("/api/wallpaper", files={"file": ("w.png", big, "image/png")})
    assert r.status_code == 413
    # 恢复内置
    assert client.delete("/api/wallpaper").status_code == 200
    assert client.get("/bg/user.jpg").status_code == 404
    assert client.get("/api/settings").json()["wallpaper"] == "builtin"


def test_clear_history():
    from app import store
    conn = __import__("app.api", fromlist=["ctx"]).ctx["conn"]
    store.insert_minute(conn, int(time.time()), "aaa", 100, 10, {})
    store.add_event(conn, int(time.time()), "boot", "开机 · 第 1 次")
    r = client.delete("/api/history")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert store.minute_series(conn, 0) == []
    assert store.list_events(conn, 10) == []
    # 设置不受影响
    assert client.get("/api/settings").json()["live_interval_s"] == 15


def test_export():
    r = client.get("/api/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    d = json.loads(r.text)
    for key in ("overview", "partitions", "calendar", "events", "settings"):
        assert key in d


def test_share_mode_blocks_export_and_clear(monkeypatch):
    """分享模式：六个写接口全 404（导出/清历史/改设置/标角色/传删壁纸），overview 带 share_mode 标记。"""
    monkeypatch.setattr(config, "SHARE_MODE", True)
    assert client.get("/api/export").status_code == 404
    assert client.delete("/api/history").status_code == 404
    s = client.get("/api/settings").json()
    assert client.put("/api/settings", json=s).status_code == 404
    assert client.put("/api/partitions/roles", json={"mmcblk0p6": "logs"}).status_code == 404
    assert client.post("/api/wallpaper", files={"file": ("x.png", b"\x89PNG\r\n\x1a\n", "image/png")}).status_code == 404
    assert client.delete("/api/wallpaper").status_code == 404
    assert client.get("/api/overview").json()["share_mode"] is True
    monkeypatch.setattr(config, "SHARE_MODE", False)
    assert client.get("/api/overview").json()["share_mode"] is False
