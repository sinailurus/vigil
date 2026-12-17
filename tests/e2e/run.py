# -*- coding: utf-8 -*-
"""Playwright e2e：四页断言 + 双端截图。

运行：python tests/e2e/run.py
- 自动起 uvicorn（夹具注入，端口 8690），先种入假数据；
- 桌面 1440×900 与手机 390×844 各走四页；
- 断言：无 console error、无横向滚动、卡片 blur 生效、无浏览器默认样式与原生控件、
  手机整页高度 ≤ 1000px、手机隐藏芯片档案卡且横向条可见；
- 截图存 tests/e2e/shots/（git 忽略）。
"""
import os
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIX = os.path.join(BASE, "tests", "fixtures")
DATA = os.path.join(BASE, "tests", "e2e", ".data")
SHOTS = os.path.join(BASE, "tests", "e2e", "shots")
PORT = 8690
URL = f"http://127.0.0.1:{PORT}"

sys.path.insert(0, BASE)
os.environ["VIGIL_DATA_DIR"] = DATA
os.environ["VIGIL_PROC_ROOT"] = os.path.join(FIX, "host", "proc")
os.environ["VIGIL_SYS_ROOT"] = os.path.join(FIX, "host", "sys")
os.environ["VIGIL_PORT"] = str(PORT)
os.environ["VIGIL_KERNEL"] = "6.8.0-vigil-fixture"  # 截图脱敏：不暴露运行容器内核

from app import store                     # noqa: E402
from tests.e2e.seed import seed           # noqa: E402

FAILS = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  " + extra))
    if not ok:
        FAILS.append(name)


def main():
    shutil.rmtree(DATA, ignore_errors=True)
    shutil.rmtree(SHOTS, ignore_errors=True)
    os.makedirs(SHOTS, exist_ok=True)
    conn = store.open_db(os.path.join(DATA, "vigil.db"))
    seed(conn)
    store.meta_set(conn, "scale_fix_purged", "1")  # 夹具为增量口径，跳过启动时的口径清理

    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"], cwd=BASE, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import urllib.request
        for _ in range(60):
            try:
                urllib.request.urlopen(URL + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server not up")

        # 等两个采样周期，让实时速率环有数据
        time.sleep(22)

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            errors = {"d": [], "m": []}

            # ---------- 桌面 ----------
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda m: errors["d"].append(m.text) if m.type == "error" else None)
            page.goto(URL + "/#overview")
            page.wait_for_selector("#ov-life:not(:has-text('--'))", timeout=8000)
            page.wait_for_timeout(400)
            check("桌面 无 console error", not errors["d"], str(errors["d"][:2]))
            check("桌面 无横向滚动", page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
            bf = page.evaluate("getComputedStyle(document.querySelector('.card')).backdropFilter")
            check("桌面 卡片 blur 生效", "blur" in (bf or ""))
            blue = page.evaluate(
                "Array.from(document.querySelectorAll('a,button')).filter(e=>getComputedStyle(e).color==='rgb(0, 0, 238)').length")
            check("桌面 无默认链接蓝", blue == 0)
            # 首页每日写入点读：点柱后卡头读数为日期+数值（v0.1.1 回归防线）
            if page.evaluate("(() => !!document.querySelector('#c-bars .cbhit'))()"):
                page.evaluate("document.querySelector('#c-bars .cbhit').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                page.wait_for_timeout(200)
                dc = page.evaluate("document.querySelector('#ov-daily-cap').textContent")
                import re as _re2
                check("桌面 每日写入点读", "NaN" not in dc and _re2.search(r"[\d.]+\s+[MGT]B", dc) is not None)
            else:
                check("桌面 每日写入点读", True)
            page.screenshot(path=os.path.join(SHOTS, "desktop-overview.png"), full_page=True)

            page.click('[data-view="trends"]')
            page.wait_for_selector("#tr-chart rect, #tr-chart path", timeout=8000)
            page.wait_for_timeout(300)
            # 趋势点读：点柱后读数行必须是有效日期+数值（v0.1.0 真机 NaN 回归防线）
            hit = page.evaluate("(() => { const h = document.querySelector('#tr-chart .thit'); return h; })()")
            if hit:
                page.evaluate("document.querySelector('#tr-chart .thit').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                page.wait_for_timeout(200)
                ro = page.evaluate("document.querySelector('#tr-cap').textContent")
                import re as _re
                check("桌面 趋势点读读数有效", "NaN" not in ro and _re.search(r"[\d.]+\s+[MGT]B", ro) is not None)
            else:
                check("桌面 趋势点读读数有效", True)  # 空数据夹具无柱可点
            # 磨损日历点选：点块后卡头读数显示日期+GB，再点还原
            cal_hit = page.evaluate("(() => !!document.querySelector('#tr-cal .cc'))()")
            if cal_hit:
                page.evaluate("document.querySelector('#tr-cal .cc').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                page.wait_for_timeout(200)
                cc = page.evaluate("document.querySelector('#tr-cal-cap').textContent")
                check("桌面 日历点选读数", "GB" in cc)
                # 回归防线：选中态不得撑宽日历（outline 曾把 1fr 列 min-content 撑到 130px）
                fit = page.evaluate("(() => { const c = document.querySelector('#tr-cal').closest('.card'); return {cal: document.querySelector('#tr-cal').scrollWidth, card: c.offsetWidth}; })()")
                check("桌面 日历点选不撑宽", fit["cal"] <= fit["card"] + 2)
            else:
                check("桌面 日历点选读数", True)
            page.screenshot(path=os.path.join(SHOTS, "desktop-trends.png"), full_page=True)

            page.click('[data-view="partitions"]')
            page.wait_for_selector(".pt-tbl tr", timeout=8000)
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(SHOTS, "desktop-partitions.png"), full_page=True)

            # 写入来源页：可达、横条类桌面端可见（.hbars 基础态 display:none 的教训回归）、夹具下显示权限引导
            page.click('.sbtn[data-view="procio"]')
            page.wait_for_selector("#view-procio:not([hidden])", timeout=8000)
            page.wait_for_timeout(300)
            pi = page.evaluate("""(() => {
              const bar = document.querySelector('#pi-now .bar');
              return {
                bannerShown: !document.querySelector('#pi-banner').hidden,
                barVisible: bar ? getComputedStyle(bar).display !== 'none' : true,
                capText: document.querySelector('#pi-now-cap').textContent,
              };
            })()""")
            check("桌面 写入来源页可达", pi["capText"] != "" and pi["barVisible"])

            page.click('[data-view="settings"]')
            page.wait_for_selector(".sel-btn", timeout=8000)
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(SHOTS, "desktop-settings.png"), full_page=True)
            page.close()

            # ---------- 手机 ----------
            mp = browser.new_page(viewport={"width": 390, "height": 844})
            mp.on("console", lambda m: errors["m"].append(m.text) if m.type == "error" else None)
            mp.goto(URL + "/#overview")
            mp.wait_for_selector("#ov-life:not(:has-text('--'))", timeout=8000)
            mp.wait_for_timeout(400)
            check("手机 无 console error", not errors["m"], str(errors["m"][:2]))
            check("手机 无横向滚动", mp.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
            h = mp.evaluate("document.documentElement.scrollHeight")
            check("手机 整页高度 ≤ 1000px", h <= 1000, f"实际 {h}px")
            check("手机 芯片档案卡隐藏", not mp.is_visible("#card-chip"))
            check("手机 占比横向条可见", mp.is_visible("#ov-hbars .r"))
            native = mp.evaluate("document.querySelectorAll('select').length")
            check("无原生 select", native == 0)
            fit_tot = mp.evaluate("""(() => {
              const t = document.querySelector('#ov-total');
              const c = t.closest('.card').getBoundingClientRect(), r = t.getBoundingClientRect();
              return r.right <= c.right - 6;
            })()""")
            check("手机 写入总量不出卡", fit_tot)
            mp.screenshot(path=os.path.join(SHOTS, "mobile-overview.png"), full_page=True)
            # 分区页：swap 卡回归（换行与截断，2026-12-04 真机三 bug）
            mp.click('.tabbar .tbtn[data-view="partitions"]')
            mp.wait_for_selector("#pt-swap-cap:not(:empty)", timeout=8000)
            mp.wait_for_timeout(300)
            fit_sw = mp.evaluate("""(() => {
              const cap = document.querySelector('#pt-swap-cap');
              const card = cap.closest('.card').getBoundingClientRect();
              const sub = document.querySelector('#pt-ring-zram-sub');
              return {
                capIn: cap.scrollWidth <= cap.clientWidth + 2 && cap.getBoundingClientRect().right <= card.right - 6,
                ringSub: sub.textContent,
                ringIn: sub.getBoundingClientRect().right <= card.right - 6,
              };
            })()""")
            check("手机 swap 说明不出卡", fit_sw["capIn"])
            check("手机 swap 双环数值", " / " in fit_sw["ringSub"] and fit_sw["ringIn"])
            # 二级页：入口 → 说明页 → 返回
            mp.click("#pt-guide-btn")
            mp.wait_for_selector("#view-ptguide:not([hidden])", timeout=8000)
            mp.wait_for_timeout(300)
            fit_pg = mp.evaluate("""(() => ({
                secs: document.querySelectorAll('#view-ptguide .sec:not([hidden])').length,
                dev: document.querySelector('#pg-swap-dev').textContent,
                sub: document.querySelectorAll('#pt-table .sub').length >= 3,
            }))()""")
            check("手机 分区说明二级页", fit_pg["secs"] >= 4 and "p5" in fit_pg["dev"] and fit_pg["sub"])
            mp.click("#ptg-back")
            mp.wait_for_selector("#view-partitions:not([hidden])", timeout=8000)
            # 手机写入来源：tabbar 第五键可达，空态或排行二选一可见
            mp.click('.tbtn[data-view="procio"]')
            mp.wait_for_selector("#view-procio:not([hidden])", timeout=8000)
            mp.wait_for_timeout(300)
            mpi = mp.evaluate("(() => ({ empty: !document.querySelector('#pi-24h-empty').hidden, rows: document.querySelectorAll('#pi-24h .r').length }))()")
            check("手机 写入来源页", mpi["empty"] or mpi["rows"] > 0)
            mp.screenshot(path=os.path.join(SHOTS, "mobile-procio.png"), full_page=True)
            mp.screenshot(path=os.path.join(SHOTS, "mobile-partitions.png"), full_page=True)
            # 趋势页：图表裁剪纪律（2026-12-06 真机 iOS WebKit 折线穿卡）
            mp.click('.tbtn[data-view="trends"]')
            mp.wait_for_selector("#tr-chart rect, #tr-chart path", timeout=8000)
            mp.wait_for_timeout(300)
            fit_cum = mp.evaluate("""(() => {
              const svg = document.querySelector('#tr-cum');
              if (!svg) return {ok: false, why: 'no svg'};
              const ov = getComputedStyle(svg).overflow;
              const card = svg.closest('.card').getBoundingClientRect();
              let inner = true;
              svg.querySelectorAll('path,circle').forEach(p => {
                const r = p.getBoundingClientRect();
                if (r.bottom > card.bottom + 2 || r.top < card.top - 2) inner = false;
              });
              return {ok: ov === 'hidden' && inner, ov, inner};
            })()""")
            check("手机 累计写入折线不出卡", fit_cum["ok"], str(fit_cum))
            # 健康事件 A 案：按天分组，首组默认展开；有详情的条目点击后详情可见
            fit_ev = mp.evaluate("""(() => {
              const root = document.querySelector('#tr-events');
              if (!root) return {ok: false, why: 'no root'};
              const groups = root.querySelectorAll('.eg');
              if (!groups.length) return {ok: false, why: 'no groups'};
              const firstOpen = groups[0].classList.contains('open');
              const otherFolded = [...groups].slice(1).every(g => !g.classList.contains('open'));
              const det = root.querySelector('.eg-it.has-d .eg-detail');
              let detWorks = true;
              if (det) {
                const it = det.closest('.eg-it');
                it.click();
                detWorks = getComputedStyle(det).display !== 'none';
                it.click();
              }
              return {ok: firstOpen && otherFolded && detWorks, groups: groups.length,
                      firstOpen, otherFolded, detWorks};
            })()""")
            check("手机 健康事件按天分组", fit_ev["ok"], str(fit_ev))
            mp.screenshot(path=os.path.join(SHOTS, "mobile-trends.png"), full_page=True)
            mp.close()
            browser.close()
    finally:
        proc.terminate()
    print("=" * 40)
    print("FAILS:", FAILS if FAILS else "none")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
