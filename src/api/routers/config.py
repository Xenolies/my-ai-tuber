"""/config 路由：读写 LLM、人设、弹幕、直播会话与 ASR 配置。

写入后必须 **重启服务** 才能生效（PM 启动期一次性装配）。
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..deps import (
    get_asr_config,
    get_danmaku_config,
    get_live_section,
    get_llm_config,
    get_memory_config,
    get_monologue_config,
    get_motion_config,
    get_persona_config,
    reload,
    save_asr_config,
    save_danmaku_config,
    save_live_section,
    save_llm_config,
    save_memory_config,
    save_monologue_config,
    save_motion_config,
    save_persona_config,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/config", tags=["配置管理"])


# ---------- 热重载 ----------

@router.post("/reload")
async def reload_config():
    """热重载：重读 config.yaml + persona.yaml，重建 PM 和 LiveSession。

    正在排队的输入会丢失；重载完成后 live session 需手动重新 start。
    """
    import asyncio
    logger.info("POST /config/reload")
    result = await asyncio.to_thread(reload)
    return {"ok": True, **result}


class LLMConfigModel(BaseModel):
    api_base: str = "https://api.deepseek.com"
    api_key: str = ""
    model: str = "deepseek-v4-pro"


class PersonaIdentity(BaseModel):
    name: str = ""
    age: int = 17
    occupation: str = ""
    background: str = ""
    personality_type: str = ""


class PersonaConfigModel(BaseModel):
    identity: PersonaIdentity = PersonaIdentity()
    language_style: dict[str, Any] = {}
    output_format: dict[str, Any] = {}
    behavior_patterns: dict[str, Any] = {}
    knowledge_domains: dict[str, Any] = {}


class DanmakuConfigModel(BaseModel):
    """B 站直播弹幕配置。

    - room_id 必填，sessdata 可空（游客模式）
    - admin_uids：管理员 UID 列表，弹幕里这些 UID 发的消息会被标为 admin 角色，
      享有插队 + 命令权限。可在前端用逗号分隔输入；为空表示不显式指定。
    """
    room_id: int = 0
    sessdata: str = ""
    admin_uids: list[int] = []


class LiveConfigModel(BaseModel):
    """LiveSession 顶层段。audio_output_device 留空走系统默认扬声器。"""
    audio_output_device: str | int | None = None


class MonologueConfigModel(BaseModel):
    """自言自语顶层段。enabled 控制 LiveSession 是否启动空闲触发器。"""
    enabled: bool = False
    idle_seconds: float = 30.0
    jitter_seconds: float = 10.0
    history_size: int = Field(default=3, ge=0)


class MemoryConfigModel(BaseModel):
    """长期记忆顶层段（Memory）。

    - enabled：总开关；切到 MilvusMemory 后改 true 才生效
    - history_turns：短期窗口轮次（一轮=user+assistant 两条）
    - recall_*：召回参数（top_k / threshold / 最大拼入字符）
    - recall_refresh_on_turn：每轮对话末尾是否异步刷新召回缓存
    - auto_pick_enabled：写入策略 3（LLM 后处理判断），开销大默认关
    - data_dir：L2 JSONL 存储目录（相对仓库根）
    - l2_compress_after_turns：积攒 N 条 turn 后触发后台压缩
    - l2_promotion_min_age_days：L2→L3 晋升的最小年龄（天）
    """
    enabled: bool = False
    history_turns: int = Field(default=6, ge=0)
    recall_top_k: int = Field(default=5, ge=1)
    recall_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    recall_max_chars: int = Field(default=600, ge=0)
    recall_refresh_on_turn: bool = True
    auto_pick_enabled: bool = False
    data_dir: str = "data/memory"
    l2_compress_after_turns: int = Field(default=20, ge=5)
    l2_promotion_min_age_days: float = Field(default=1.0, ge=0.0)


class MotionConfigModel(BaseModel):
    """MotionGenerator 独立 LLM 配置。

    与对话 LLM 分离，可指向不同模型/API。api_key 留空则自动从 LLM 插件提取。
    """
    api_base: str = "https://api.deepseek.com"
    api_key: str = ""
    model: str = "deepseek-v4-pro"
    timeout: float = Field(default=10.0, ge=1.0)
    motion_refresh_seconds: float = Field(default=3.0, ge=0.5)


class WhisperParams(BaseModel):
    """faster-whisper + webrtcvad 参数。"""
    model_size: str = "base"
    device: Literal["cuda", "cpu"] = "cuda"
    compute_type: str = "float16"
    language: str = "zh"
    input_device: str | int | None = None
    vad_aggressiveness: int = Field(default=2, ge=0, le=3)
    silence_ms: int = 600
    min_speech_ms: int = 300
    model_repo: str = "XXXXRT/faster-whisper"
    model_path: str | None = None
    cache_dir: str | None = None


class ASRConfigModel(BaseModel):
    """ASR 段：``impl=mock|whisper`` 决定 class，params 仅 whisper 用。"""
    impl: Literal["mock", "whisper"] = "mock"
    params: WhisperParams | None = None


# 内部映射：impl 标识 → 完整 class 路径
_ASR_IMPL_TO_CLASS = {
    "mock": "src.plugins.asr.mock_asr.MockASR",
    "whisper": "src.plugins.asr.whisper_asr.WhisperASR",
}
_ASR_CLASS_TO_IMPL = {v: k for k, v in _ASR_IMPL_TO_CLASS.items()}


# ---------- LLM ----------

@router.get("/llm", response_model=LLMConfigModel)
async def get_llm():
    logger.debug("GET /config/llm")
    return get_llm_config()


@router.put("/llm", response_model=LLMConfigModel)
async def update_llm(cfg: LLMConfigModel):
    data = cfg.model_dump()
    save_llm_config(data)
    return data


# ---------- Persona ----------

@router.get("/persona")
async def get_persona():
    logger.debug("GET /config/persona")
    return get_persona_config()


@router.put("/persona")
async def update_persona(cfg: dict):
    save_persona_config(cfg)
    return cfg


# ---------- Danmaku ----------

@router.get("/danmaku", response_model=DanmakuConfigModel)
async def get_danmaku():
    logger.debug("GET /config/danmaku")
    return get_danmaku_config()


@router.put("/danmaku", response_model=DanmakuConfigModel)
async def update_danmaku(cfg: DanmakuConfigModel):
    data = cfg.model_dump()
    save_danmaku_config(data)
    return data


# ---------- LiveSession ----------

@router.get("/live", response_model=LiveConfigModel)
async def get_live():
    logger.debug("GET /config/live")
    return get_live_section()


@router.put("/live", response_model=LiveConfigModel)
async def update_live(cfg: LiveConfigModel):
    data = cfg.model_dump()
    save_live_section(data)
    return data


# ---------- Monologue ----------

@router.get("/monologue", response_model=MonologueConfigModel)
async def get_monologue():
    logger.debug("GET /config/monologue")
    return get_monologue_config()


@router.put("/monologue", response_model=MonologueConfigModel)
async def update_monologue(cfg: MonologueConfigModel):
    data = cfg.model_dump()
    save_monologue_config(data)
    return data


# ---------- Memory ----------

@router.get("/memory", response_model=MemoryConfigModel)
async def get_memory():
    logger.debug("GET /config/memory")
    return get_memory_config()


@router.put("/memory", response_model=MemoryConfigModel)
async def update_memory(cfg: MemoryConfigModel):
    data = cfg.model_dump()
    save_memory_config(data)
    return data


# ---------- Motion ----------

@router.get("/motion", response_model=MotionConfigModel)
async def get_motion():
    """返回 MotionGenerator 独立 LLM 配置。"""
    logger.debug("GET /config/motion")
    return get_motion_config()


@router.put("/motion", response_model=MotionConfigModel)
async def update_motion(cfg: MotionConfigModel):
    """更新 MotionGenerator 独立 LLM 配置。热重载后生效。"""
    data = cfg.model_dump()
    save_motion_config(data)
    return data


# ---------- ASR ----------

@router.get("/asr", response_model=ASRConfigModel)
async def get_asr():
    logger.debug("GET /config/asr")
    """返回当前 ASR 段，按 class 反查 impl 标识。"""
    raw = get_asr_config()
    cls = raw.get("class", "")
    impl = _ASR_CLASS_TO_IMPL.get(cls, "mock")
    params_raw = raw.get("params") or {}
    if impl == "whisper":
        params = WhisperParams(**params_raw)
    else:
        params = None
    return ASRConfigModel(impl=impl, params=params)


@router.put("/asr", response_model=ASRConfigModel)
async def update_asr(cfg: ASRConfigModel):
    """按 impl 切换 class；mock 段不写 params 保持简洁。"""
    impl = cfg.impl
    cls = _ASR_IMPL_TO_CLASS[impl]
    data: dict[str, Any] = {"class": cls}
    if impl == "whisper":
        params = cfg.params or WhisperParams()
        data["params"] = params.model_dump()
    save_asr_config(data)
    return cfg
