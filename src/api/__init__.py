"""FastAPI 应用入口。

模块依赖方向：``api → core ← plugins``。本文件只负责：
  - 通过 lifespan 装配 PluginManager + LiveSession（启动）/ 关闭直播（退出）
  - CORS / 路由注册 / /admin 静态资源挂载

历史背景：曾经还有 /live2d 对话页和 web/ 静态资源，已废弃，因此
不再挂载 /static 与 /live2d-assets，也不暴露 /live2d 路由。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..core.logging_setup import setup_logging
from .deps import init_plugin_manager, shutdown
from .routers import chat, config, devices, live, memory, monologue, pipeline, plugins, vts, ws

logger = logging.getLogger(__name__)

setup_logging()

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WEB_DIR = BASE_DIR / "web"
ADMIN_DIR = WEB_DIR / "admin"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时装配插件 + LiveSession；退出时停掉直播。"""
    logger.info("应用启动，装配插件...")
    init_plugin_manager()
    try:
        yield
    finally:
        logger.info("应用关闭，释放资源...")
        shutdown()


app = FastAPI(title="LLM 语音对话系统", lifespan=lifespan)

# CORS：开发期全开放；expose X-Emotions 让前端能读到 percent-encoded 情绪头
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Emotions"],
)

app.include_router(chat.router)
app.include_router(config.router)
app.include_router(devices.router)
app.include_router(live.router)
app.include_router(memory.router)
app.include_router(monologue.router)
app.include_router(pipeline.router)
app.include_router(plugins.router)
app.include_router(vts.router)
app.include_router(ws.router)

# 仅保留 /admin 静态资源；/live2d 对话页和 Live2D 资源已废弃
if ADMIN_DIR.exists():
    app.mount("/admin-static", StaticFiles(directory=str(ADMIN_DIR)), name="admin-static")


@app.get("/", include_in_schema=False)
async def admin_page():
    """管理后台入口页。"""
    index = ADMIN_DIR / "index.html"
    if not index.exists():
        return {"detail": "web/admin/index.html 不存在"}
    return FileResponse(index)
