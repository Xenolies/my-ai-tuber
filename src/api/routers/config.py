from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from ..deps import get_llm_config, get_persona_config, save_llm_config, save_persona_config

router = APIRouter(prefix="/config", tags=["配置管理"])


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


@router.get("/llm", response_model=LLMConfigModel)
async def get_llm():
    return get_llm_config()


@router.put("/llm", response_model=LLMConfigModel)
async def update_llm(cfg: LLMConfigModel):
    data = cfg.model_dump()
    save_llm_config(data)
    return data


@router.get("/persona", response_model=PersonaConfigModel)
async def get_persona():
    return get_persona_config()


@router.put("/persona", response_model=PersonaConfigModel)
async def update_persona(cfg: PersonaConfigModel):
    data = cfg.model_dump()
    save_persona_config(data)
    return data
