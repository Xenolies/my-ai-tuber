from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .deps import init_plugin_manager
from .routers import chat, config, pipeline, plugins

BASE_DIR = Path(__file__).resolve().parent.parent.parent
WEB_DIR = BASE_DIR / "web"
LIVE2D_DIR = BASE_DIR / "Live2d"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_plugin_manager()
    yield


app = FastAPI(title="LLM 语音对话系统", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Emotions"],
)

app.include_router(chat.router)
app.include_router(config.router)
app.include_router(pipeline.router)
app.include_router(plugins.router)

# 静态资源：前端代码 + Live2D 模型文件
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
if LIVE2D_DIR.exists():
    app.mount("/live2d-assets", StaticFiles(directory=str(LIVE2D_DIR)), name="live2d-assets")


@app.get("/live2d", include_in_schema=False)
async def live2d_page():
    index = WEB_DIR / "index.html"
    if not index.exists():
        return {"detail": "web/index.html 不存在"}
    return FileResponse(index)
