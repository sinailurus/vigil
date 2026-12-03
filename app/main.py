# -*- coding: utf-8 -*-
"""FastAPI 入口：装配 store / sampler / 路由 / 静态文件。

中间件职责：
- /api/* 每次被调用都刷新「最近请求时间」，采样线程据此判断空闲降频；
- /api/* 响应禁缓存；
- 未捕获异常统一转 JSON 500 并落 error.log，不允许裸文本 500。
"""
import os
import time
import traceback

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import APP_VERSION, api, config, store
from .sampler import Sampler

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

app = FastAPI(title="Vigil", version=APP_VERSION, docs_url=None, redoc_url=None)

_conn = store.open_db()
_sampler = Sampler(_conn, settings_provider=config.load_settings)
api.ctx["conn"] = _conn
api.ctx["sampler"] = _sampler
app.include_router(api.router)


@app.middleware("http")
async def _touch_and_no_store(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api"):
        _sampler.last_request_ts = time.time()
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    return await call_next(request)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(os.path.join(config.DATA_DIR, "error.log"), "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {request.url.path}\n"
                    f"{traceback.format_exc()}\n")
    except OSError:
        pass
    return JSONResponse(status_code=500, content={"error": "服务器内部错误，详见 error.log"})


@app.exception_handler(RequestValidationError)
async def _validation(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"error": "参数不合法", "detail": exc.errors()})


@app.get("/")
async def index():
    index_html = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_html):
        return FileResponse(index_html, headers={"Cache-Control": "no-store"})
    return HTMLResponse(f"<title>Vigil</title><h1>Vigil {APP_VERSION}</h1>"
                        f"<p>前端尚未部署，接口在 /api/health</p>")


@app.get("/bg/user.jpg")
async def user_wallpaper():
    path = os.path.join(config.DATA_DIR, "wallpaper.jpg")
    if os.path.exists(path):
        return FileResponse(path)
    return JSONResponse(status_code=404, content={"error": "尚未上传自定义壁纸"})


app.mount("/bg", StaticFiles(directory=os.path.join(STATIC_DIR, "bg")), name="bg")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_sampler.start()
