# -*- coding: utf-8 -*-
"""写入来源：procio 读取器、差分聚合、store 存取、API（含分享模式 404）。"""
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import config, store
from app.main import app
from app.readers import procio
from app.sampler import proc_io_diff

client = TestClient(app)


def _mk_proc(root, pid, write_bytes, comm=None):
    d = os.path.join(root, str(pid))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "io"), "w") as f:
        f.write(f"rchar: 0\nwrite_bytes: {write_bytes}\n")
    if comm is not None:
        with open(os.path.join(d, "comm"), "w") as f:
            f.write(comm + "\n")


def test_proc_io_diff_aggregates_by_comm():
    prev = {10: 1000, 20: 5000, 30: 100}
    cur = {10: 3000, 20: 5000, 30: 100, 40: 99999}
    comms = {10: "python3", 30: "nginx", 40: "newproc"}
    out = proc_io_diff(prev, cur, comms)
    # pid 10 写了 2000B；20 没动；40 是新进程（无基线）跳过；30 没动
    assert out == {"python3": 2000}


def test_proc_io_diff_empty_prev():
    assert proc_io_diff(None, {1: 5}, {1: "x"}) == {}


def test_read_proc_io_fixture_counts(monkeypatch):
    """夹具环境（无真实 io 权限）：读不到时 readable<total，不炸。"""
    monkeypatch.setattr(config, "PROC_ROOT", "/proc-nonexist")
    d = procio.read_proc_io()
    assert d["total"] == 0 and d["readable"] == 0 and d["snap"] == {}


def test_read_proc_io_real(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROC_ROOT", str(tmp_path))
    _mk_proc(tmp_path, 7, 2048, "smbd")
    _mk_proc(tmp_path, 9, 0)
    d = procio.read_proc_io()
    assert d["snap"] == {7: 2048, 9: 0}
    assert d["comms"][7] == "smbd"
    assert d["readable"] == 2 and d["total"] == 2
    monkeypatch.setattr(config, "PROC_ROOT", str(tmp_path))
    assert procio.capable() is False  # 没有 1/io


def test_capable_true_when_init_readable(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROC_ROOT", str(tmp_path))
    _mk_proc(tmp_path, 1, 4096, "systemd")
    assert procio.capable() is True


def test_has_sys_ptrace_bit(monkeypatch):
    """CapEff bit19 自证：docker 默认能力集无 SYS_PTRACE → False，含 0x80000 → True。"""
    monkeypatch.setattr(config, "PROC_ROOT", str("/proc-nonexist"))
    assert procio.has_sys_ptrace() is False
    root = "/tmp/vigil-procio-self"
    os.makedirs(os.path.join(root, "self"), exist_ok=True)
    with open(os.path.join(root, "self", "status"), "w") as f:
        f.write("Name:\tpython3\nCapEff:\t00000000a80425fb\n")   # docker 默认集，无 bit19
    monkeypatch.setattr(config, "PROC_ROOT", root)
    assert procio.has_sys_ptrace() is False
    with open(os.path.join(root, "self", "status"), "w") as f:
        f.write("Name:\tpython3\nCapEff:\t000001ffffffffff\n")   # 全能力集，含 bit19
    assert procio.has_sys_ptrace() is True


def test_store_proc_roundtrip(tmp_path):
    conn = store.open_db(os.path.join(tmp_path, "vigil.db"))
    now = int(time.time())
    store.insert_proc_minute(conn, now - 3600, {"smbd": 3 * 1048576, "python3": 1 * 1048576})
    store.insert_proc_minute(conn, now - 60, {"smbd": 2 * 1048576})
    store.insert_proc_minute(conn, now - 30, {})          # 空轮占位
    top = store.proc_top(conn, now - 7200)
    assert top[0] == {"comm": "smbd", "kb": 5 * 1024}
    assert [r["comm"] for r in top] == ["smbd", "python3"]
    assert store.proc_window_total_kb(conn, now - 7200) == 6 * 1024
    store.purge_proc(conn, keep_days=0)
    assert store.proc_top(conn, 0) == []
    conn.close()


def test_api_procio(monkeypatch):
    monkeypatch.setattr(config, "SHARE_MODE", False)
    r = client.get("/api/procio")
    assert r.status_code == 200
    d = r.json()
    for key in ("capable", "readable", "total", "latest", "top_24h", "total_mb_24h", "now"):
        assert key in d
    # 夹具无 1/io → capable False，页面应显示引导
    assert d["capable"] is False


def test_api_procio_share_mode_404(monkeypatch):
    """分享模式：写入来源是宿主进程情报面，接口与页面一并禁用。"""
    monkeypatch.setattr(config, "SHARE_MODE", True)
    assert client.get("/api/procio").status_code == 404
    monkeypatch.setattr(config, "SHARE_MODE", False)
