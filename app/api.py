# -*- coding: utf-8 -*-
"""全部 /api 路由。

数据组装只依赖 Sampler 的缓存和 store 查询，函数不带请求状态，
便于导出复用与测试。字段名与《任务书 00 第 6 节》契约一致。
"""
import json
import os
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Body, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import APP_VERSION, config, scenarios, store
from .readers import ROLE_LABELS, blockio, emmc, host, procio

router = APIRouter(prefix="/api")
ctx = {}  # main.py 注入 {"conn":…, "sampler":…}

MAX_WALLPAPER = 5 * 1024 * 1024


def _now():
    return int(time.time())


def _gb(sectors):
    return round(sectors * 512 / config.GB, 2)


def _label(ts, with_time=True):
    d = datetime.fromtimestamp(ts)
    return d.strftime("%m-%d %H:%M" if with_time else "%m-%d")


def _status_from(level, eol):
    if (level is not None and level >= 11) or (eol is not None and eol >= 3):
        return "warn"
    if (level is not None and level >= 10) or (eol is not None and eol == 2):
        return "watch"
    return "normal"


def _roles_of(snap, settings):
    return host.resolve_roles(snap["parts"], snap["mounts"], snap["swaps"],
                              settings.get("roles_override") or {})


def _mounts_by_dev(snap):
    out = {}
    for m in snap["mounts"]:
        dev = m["source"].rsplit("/", 1)[-1]
        out.setdefault(dev, []).append(m)
    return out


def _swap_block(snap):
    swaps = snap["swaps"]
    emmc_swap = [s for s in swaps if "mmcblk" in s["dev"]]
    zram_swaps = [s for s in swaps if "zram" in s["dev"]]
    zram_total = sum(z["size_bytes"] for z in snap["zram"])
    vm = snap.get("vmstat") or {}
    page = 4096
    dirty = snap.get("dirty") or {}
    return {
        "emmc_enabled": bool(emmc_swap),
        "dev": emmc_swap[0]["dev"] if emmc_swap else None,
        "total_mb": round(emmc_swap[0]["total_kb"] / 1024) if emmc_swap else 0,
        "used_mb": round(emmc_swap[0]["used_kb"] / 1024) if emmc_swap else 0,
        "zram_total_mb": round(zram_total / config.MB),
        "zram_used_mb": round(sum(s["used_kb"] for s in zram_swaps) / 1024),
        "pswpin_mb": round(vm.get("pswpin", 0) * page / config.MB, 1),
        "pswpout_mb": round(vm.get("pswpout", 0) * page / config.MB, 1),
        "dirty_writeback_cs": dirty.get("dirty_writeback_centisecs"),
        "dirty_expire_cs": dirty.get("dirty_expire_centisecs"),
        "dirty_ratio": dirty.get("dirty_ratio"),
        "dirty_background_ratio": dirty.get("dirty_background_ratio"),
    }


def _daily_from_samples(conn, days):
    rows = store.daily_series(conn, days)
    return rows


# ---------- overview ----------
def build_overview():
    conn, sampler = ctx["conn"], ctx["sampler"]
    snap = sampler.snapshot()
    settings = config.load_settings()
    ident, life, info = snap["identity"], snap["life"], snap["host"]
    now = _now()
    uptime = blockio.read_uptime()
    boot = store.boot_row(conn, snap["boot_id"]) or {
        "boot_id": None, "first_ts": None, "last_ts": None, "sectors_w": 0, "sectors_r": 0}
    boot_count = store.boot_count(conn)

    gb_w, gb_r = _gb(boot["sectors_w"]), _gb(boot["sectors_r"])
    days = uptime / 86400.0
    gb_per_day = round(gb_w / days, 2) if uptime >= 60 else None
    read_gb_per_day = round(gb_r / days, 2) if uptime >= 60 else None
    hours = round(uptime / 3600, 1)

    ring = snap["ring"]
    live = {"interval_s": snap["interval"] or settings["live_interval_s"],
            "points": [{"t": p["t"], "mb_day_w": p["mb_day_w"], "mb_day_r": p["mb_day_r"]}
                       for p in ring]}
    # 近 60 分钟逐分钟写入（总览面积图用）
    buckets = {}
    for p in ring:
        k = p["t"] // 60 * 60
        b = buckets.setdefault(k, [0, 0])
        b[0] += p["w"]; b[1] += p["r"]
    recent_min = [{"t": k, "gb_w": round(v[0] * 512 / config.GB, 4)}
                  for k, v in sorted(buckets.items())]

    roles = _roles_of(snap, settings)
    mounts_by = _mounts_by_dev(snap)
    boot_sums = store.part_boot_sums(conn, snap["boot_id"]) if snap["boot_id"] else {}
    boot_sectors = boot["sectors_w"]
    # 占比按「面板在线期间的分区写入合计」分摊：开机总量里有部署前的历史，
    # 分区明细只覆盖面板在线期，两个口径混着算比例会失真。
    part_w_total = sum(boot_sums.get(p["dev"], {}).get("w", 0)
                       for p in snap["parts"] if p["kind"] == "part")
    part_rows = []
    for p in snap["parts"]:
        if p["kind"] != "part":
            continue
        dev = p["dev"]
        w = boot_sums.get(dev, {}).get("w", 0)
        role = roles.get(dev, {"role": "unknown", "role_source": "unknown"})
        ml = mounts_by.get(dev) or []
        part_rows.append({
            "dev": dev, "role": role["role"],
            "role_label": ROLE_LABELS[role["role"]],
            "mount": ml[0]["mount"] if ml else None,
            "size_bytes": p["size_bytes"],
            "gb_w": _gb(w),
            "pct": round(w / part_w_total * 100, 1) if part_w_total else 0.0,
        })
    part_rows.sort(key=lambda r: -r["pct"])

    cumulative = store.cumulative(conn)
    sys_size = next((p["size_bytes"] for p in snap["parts"]
                     if roles.get(p["dev"], {}).get("role") == "system"), None)
    sys_rewrite = round(cumulative["gb"] * 1e9 / sys_size) if sys_size else None

    daily = _daily_from_samples(conn, 30)
    vals = [r["gb"] for r in daily if r["gb"] > 0]
    avg = round(sum(vals) / len(vals), 2) if vals else None

    scenario = scenarios.build(ident.get("capacity_bytes") or 0, gb_per_day or 0,
                               settings["scenario_pe"], settings["scenario_waf"],
                               settings["scenario_current"])

    interval = snap["interval"] or settings["live_interval_s"]
    stale = snap["last_sample_ts"] is None or now - snap["last_sample_ts"] > 3 * interval

    return {
        "version": APP_VERSION,
        "share_mode": config.SHARE_MODE,
        "now": now,
        "device": {"model": info.get("model") or "", "os": info.get("os") or "",
                   "kernel": info.get("kernel") or "", "uptime_s": int(uptime),
                   "boot_id": snap["boot_id"], "boot_count": boot_count,
                   "temp_c": info.get("temp_c")},
        "emmc": {"present": ident.get("present", False), "dev": ident.get("dev"),
                 "name": ident.get("name"), "manfid": ident.get("manfid"),
                 "date": ident.get("date"),
                 "serial_masked": emmc.mask_serial(ident.get("serial")),
                 "fwrev": ident.get("fwrev"),
                 "capacity_bytes": ident.get("capacity_bytes"),
                 "life_a": life.get("life_a"), "life_b": life.get("life_b"),
                 "life_label": life.get("life_label"), "life_source": life.get("life_source"),
                 "pre_eol": life.get("pre_eol"), "pre_eol_label": life.get("pre_eol_label"),
                 "status": _status_from(life.get("level"), life.get("pre_eol")),
                 "boot_parts": ident.get("boot_parts", 0),
                 "rpmb_bytes": ident.get("rpmb_bytes")},
        "boot": {"sectors_w": boot["sectors_w"], "sectors_r": boot["sectors_r"],
                 "gb_w": gb_w, "gb_r": gb_r, "hours": hours,
                 "gb_per_day": gb_per_day, "read_gb_per_day": read_gb_per_day},
        "live": live,
        "recent_min": recent_min,
        "partitions": part_rows,
        "swap": _swap_block(snap),
        "daily": {"days": daily, "avg_gb": avg, "period_days": 30},
        "cumulative": {"gb": cumulative["gb"], "since": cumulative["since"],
                       "sys_rewrite": sys_rewrite},
        "scenarios": scenario,
        "events": store.list_events(conn, 5),
        "freshness": {"last_sample_ts": snap["last_sample_ts"], "stale": stale},
    }


# ---------- trends ----------
def _trend_points(conn, sampler, rng, now):
    """统一返回 (points, bucket_seconds)。点内数值为区间增量 GB。"""
    if rng == "10m":
        buckets = {}
        for p in sampler.snapshot()["ring"]:
            k = p["t"] // 60 * 60
            b = buckets.setdefault(k, [0, 0])
            b[0] += p["w"]; b[1] += p["r"]
        pts = [(k, v[0], v[1], {}) for k, v in sorted(buckets.items())]
        return pts, 60
    if rng == "24h":
        rows = store.minute_series(conn, now - 86400)
        buckets = {}
        for r in rows:
            k = r["ts"] // 3600 * 3600
            b = buckets.setdefault(k, [0, 0, {}])
            b[0] += r["sectors_w"]; b[1] += r["sectors_r"]
            for dev, d in r["per_part"].items():
                b[2].setdefault(dev, 0)
                b[2][dev] += int(d.get("w", 0) or 0)
        pts = [(k, v[0], v[1], v[2]) for k, v in sorted(buckets.items())]
        return pts, 3600
    days = 30 if rng == "30d" else 365
    start_date = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    rows = conn.execute("SELECT date,ts_to,sectors_w,sectors_r FROM samples_1d "
                        "WHERE date>=? ORDER BY date", (start_date,)).fetchall()
    pts = [(r[1], r[2], r[3], {}) for r in rows]
    return pts, 86400


def build_trends(rng):
    conn, sampler = ctx["conn"], ctx["sampler"]
    now = _now()
    raw, bucket = _trend_points(conn, sampler, rng, now)
    points, parts_gb = [], []
    for t, w, r, parts in raw:
        points.append({"t": t, "gb_w": _gb(w), "gb_r": _gb(r),
                       "parts": {d: _gb(v) for d, v in parts.items()}})
        parts_gb.append((t, w, r))

    # 累计曲线：从「当前累计」往前回减
    total_sectors = conn.execute("SELECT COALESCE(SUM(sectors_w),0) FROM boots").fetchone()[0]
    cum = []
    run = total_sectors
    for t, w, _r in reversed(parts_gb):
        cum.append({"t": t, "gb": _gb(run)})
        run -= w
    cum.reverse()

    total = sum(p["gb_w"] for p in points)
    peak_p = max(points, key=lambda p: p["gb_w"]) if points else None
    with_time = rng in ("10m", "24h")
    peak = None
    if peak_p and peak_p["gb_w"] > 0:
        peak = {"t": peak_p["t"], "gb": peak_p["gb_w"], "label": _label(peak_p["t"], with_time)}
    avg = round(total / max(len(points), 1), 2) if rng in ("30d", "365d") else None
    return {"range": rng, "interval_s": bucket, "points": points,
            "cumulative": cum, "peak": peak, "total_gb": round(total, 2),
            "avg_per_day": avg}


# ---------- partitions ----------
def build_partitions():
    conn, sampler = ctx["conn"], ctx["sampler"]
    snap = sampler.snapshot()
    settings = config.load_settings()
    roles = _roles_of(snap, settings)
    mounts_by = _mounts_by_dev(snap)
    boot_sums = store.part_boot_sums(conn, snap["boot_id"]) if snap["boot_id"] else {}
    month_sums = store.part_sums_since(conn, _now() - 30 * 86400)
    boot = store.boot_row(conn, snap["boot_id"]) if snap["boot_id"] else None
    boot_sectors = boot["sectors_w"] if boot else 0
    part_w_total = sum(boot_sums.get(p["dev"], {}).get("w", 0)
                       for p in snap["parts"] if p["kind"] == "part")

    rows = []
    for p in snap["parts"]:
        dev = p["dev"]
        role = roles.get(dev, {"role": "unknown", "role_source": "unknown"})
        ml = mounts_by.get(dev) or []
        w_boot = boot_sums.get(dev, {}).get("w", 0)
        rows.append({
            "dev": dev, "index": p["index"], "kind": p["kind"],
            "start_sector": p["start_sector"], "size_bytes": p["size_bytes"],
            "mounts": [{"target": m["mount"], "fstype": m["fstype"],
                        "options": m["options"]} for m in ml],
            "mount": ml[0]["mount"] if ml else None,
            "fs": (ml[0]["fstype"] if ml else ("swap" if role["role"] == "swap" else None)),
            "role": role["role"], "role_label": ROLE_LABELS[role["role"]],
            "role_source": role["role_source"],
            "gb_w_boot": _gb(w_boot),
            "gb_w_30d": _gb(month_sums.get(dev, {}).get("w", 0)),
            "pct": round(w_boot / part_w_total * 100, 1) if part_w_total else 0.0,
        })
    return {"disk": {"dev": snap["identity"].get("dev"),
                     "size_bytes": snap["identity"].get("capacity_bytes"),
                     "gb_w": _gb(boot_sectors)},
            "rows": rows,
            "mounts_readable": snap["mounts_readable"],
            "roles_override": settings.get("roles_override") or {}}


# ---------- calendar ----------
def build_calendar(days):
    conn = ctx["conn"]
    days = max(7, min(365, int(days)))
    start_date = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    daily = dict(conn.execute("SELECT date,sectors_w FROM samples_1d WHERE date>=?",
                              (start_date,)).fetchall())
    tier_events = conn.execute("SELECT ts,detail FROM events WHERE kind='tier' "
                               "ORDER BY ts").fetchall()
    parsed = []
    for ts, detail in tier_events:
        try:
            parsed.append((ts, json.loads(detail or "{}").get("life_a")))
        except ValueError:
            continue
    life_first = int(store.meta_get(conn, "life_first") or 0)

    out = []
    for i in range(days):
        d = (datetime.now() - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        end = int(datetime.strptime(d, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59).timestamp())
        level = life_first
        for ts, a in parsed:
            if ts <= end and a is not None:
                level = a
        out.append({"date": d, "gb": _gb(daily.get(d, 0)),
                    "tier": level, "tier_label": emmc.LIFE_LABELS.get(level, "未定义")})
    return {"days": out}


# ---------- 路由 ----------
@router.get("/health")
def health():
    return {"ok": True, "version": APP_VERSION}


@router.get("/overview")
def overview():
    return build_overview()


@router.get("/procio")
def procio_view():
    """写入来源：实时排行 + 24 小时聚合。分享模式整页禁用（进程名属隐私面）。"""
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    snap = ctx["sampler"].snapshot()
    p = snap.get("procio") or {}
    now = _now()
    top = store.proc_top(ctx["conn"], now - 86400, 15)
    return {
        "capable": p.get("capable", False),
        "cap_sys_ptrace": procio.has_sys_ptrace(),
        "readable": p.get("readable", 0),
        "total": p.get("total", 0),
        "latest": p.get("latest"),
        "proc_reader_ts": ctx["sampler"].proc_reader_ts,
        "proc_rounds": ctx["sampler"]._proc_rounds,
        "tick_count": ctx["sampler"].tick_count,
        "last_sample_ts": ctx["sampler"].last_sample_ts,
        "top_24h": [{"comm": r["comm"], "mb": round(r["kb"] * 1024 / config.MB, 2)} for r in top],
        "total_mb_24h": round(store.proc_window_total_kb(ctx["conn"], now - 86400) * 1024 / config.MB, 2),
        "now": now,
    }


@router.get("/trends")
def trends(rng: str = Query("24h", alias="range")):
    if rng not in ("10m", "24h", "30d", "365d"):
        raise HTTPException(status_code=422, detail="range 取 10m / 24h / 30d / 365d")
    return build_trends(rng)


@router.get("/partitions")
def partitions():
    return build_partitions()


@router.put("/partitions/roles")
def put_roles(body: dict = Body(...)):
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    if not isinstance(body, dict) or not body:
        raise HTTPException(status_code=422, detail="body 需为 {分区名: 角色}")
    s = config.load_settings()
    ov = s.setdefault("roles_override", {})
    for dev, role in body.items():
        if role in ("", None) or role == "auto":
            ov.pop(dev, None)
        elif role in ROLE_LABELS and role != "unknown":
            ov[dev] = role
        else:
            raise HTTPException(status_code=422, detail=f"角色 {role} 不在可选项里")
    config.save_settings(s)
    return build_partitions()


@router.get("/calendar")
def calendar(days: int = Query(90)):
    return build_calendar(days)


@router.get("/events")
def events(limit: int = Query(50)):
    return {"events": store.list_events(ctx["conn"], max(1, min(500, limit)))}


@router.get("/settings")
def get_settings():
    return config.load_settings()


class ScenarioCurrent(BaseModel):
    pe: int = Field(ge=100, le=100000)
    waf: int = Field(ge=1, le=50)


class SettingsIn(BaseModel):
    model_config = {"extra": "forbid"}

    live_interval_s: int = Field(ge=5, le=60)
    persist_interval_s: int = Field(ge=20, le=300)
    idle_interval_s: int = Field(ge=30, le=600)
    idle_after_s: int = Field(ge=30, le=3600)
    daily_gb_warn: float = Field(ge=0.5, le=200)
    hour_gb_warn: float = Field(ge=0.1, le=20)
    retention_1m_days: int = Field(ge=0, le=90)  # 0=永久保留
    scenario_pe: list[int] = Field(min_length=1, max_length=5)
    scenario_waf: list[int] = Field(min_length=1, max_length=5)
    scenario_current: ScenarioCurrent
    wallpaper: str = Field(pattern="^(builtin|user)$")
    roles_override: dict[str, str]


@router.put("/settings")
def put_settings(body: SettingsIn):
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    for v in body.scenario_pe:
        if not (100 <= v <= 100000):
            raise HTTPException(status_code=422, detail="P/E 取值 100 到 100000")
    for v in body.scenario_waf:
        if not (1 <= v <= 50):
            raise HTTPException(status_code=422, detail="写放大取值 1 到 50")
    if body.scenario_current.pe not in body.scenario_pe or \
            body.scenario_current.waf not in body.scenario_waf:
        raise HTTPException(status_code=422, detail="当前情景必须在列表里")
    for role in body.roles_override.values():
        if role not in ROLE_LABELS and role != "":
            raise HTTPException(status_code=422, detail=f"角色 {role} 不在可选项里")
    s = body.model_dump()
    if s["wallpaper"] == "user" and not os.path.exists(
            os.path.join(config.DATA_DIR, "wallpaper.jpg")):
        s["wallpaper"] = "builtin"
    config.save_settings(s)
    sampler = ctx.get("sampler")
    if sampler:
        sampler.apply_settings()
    return config.load_settings()


@router.post("/wallpaper")
async def upload_wallpaper(file: UploadFile):
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    if file.content_type not in ("image/jpeg", "image/png"):
        raise HTTPException(status_code=415, detail="壁纸只支持 jpg 或 png")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    if len(data) > MAX_WALLPAPER:
        raise HTTPException(status_code=413, detail="图片不能超过 5 MB")
    os.makedirs(config.DATA_DIR, exist_ok=True)
    with open(os.path.join(config.DATA_DIR, "wallpaper.jpg"), "wb") as f:
        f.write(data)
    s = config.load_settings()
    s["wallpaper"] = "user"
    config.save_settings(s)
    return {"ok": True}


@router.delete("/wallpaper")
def reset_wallpaper():
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    path = os.path.join(config.DATA_DIR, "wallpaper.jpg")
    if os.path.exists(path):
        os.remove(path)
    s = config.load_settings()
    s["wallpaper"] = "builtin"
    config.save_settings(s)
    return {"ok": True}


@router.delete("/history")
def clear_history():
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    store.clear_history(ctx["conn"])
    return {"ok": True}


@router.get("/export")
def export():
    if config.SHARE_MODE:
        raise HTTPException(status_code=404, detail="Not Found")
    payload = {
        "app": "vigil", "version": APP_VERSION, "exported_at": _now(),
        "overview": build_overview(),
        "partitions": build_partitions(),
        "calendar": build_calendar(365),
        "events": store.list_events(ctx["conn"], 1000),
        "settings": {k: v for k, v in config.load_settings().items() if k != "wallpaper"},
    }
    name = "vigil-export-" + datetime.now().strftime("%Y%m%d") + ".json"
    return JSONResponse(content=payload, headers={
        "Content-Disposition": f'attachment; filename="{name}"'})
