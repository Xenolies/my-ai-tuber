"""LLM 驱动的 Live2D 动作参数生成器。

参考 MoeChat 的 ExpressionGeneratorV2 设计，适配 llm_test311 的插件架构：
  - 参数别名系统：用短别名（ax/elo/mf 等）替代完整参数 ID，节省约 75% token
  - LLM 动态生成：根据对话文本 + 上下文实时生成 Live2D 参数值
  - 参数安全裁剪：过滤幻觉参数、范围裁剪、嘴部可选排除
  - 动作连贯性：通过 ``_last_params`` 追踪前一帧参数，传给 LLM 保持自然过渡

非插件——供 LiveSession / chat 路由直接使用，类比 summarizer.py。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

from ...core.message import Message
from ...core.plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# ============================================================
# 参数别名系统（对齐 MoeChat V2）
# ============================================================

# 别名 → 完整参数 ID
ALIAS_TO_PARAM: dict[str, str] = {
    # 眼睛
    "elo": "ParamEyeLOpen",
    "ero": "ParamEyeROpen",
    "els": "ParamEyeLSmile",
    "ers": "ParamEyeRSmile",
    "ebx": "ParamEyeBallX",
    "eby": "ParamEyeBallY",
    # 眉毛
    "bly": "ParamBrowLY",
    "bry": "ParamBrowRY",
    "bls": "ParamBrowLForm",
    "brs": "ParamBrowRForm",
    # 嘴巴
    "mf":  "ParamMouthForm",
    "mo":  "ParamMouthOpenY",
    # 脸颊
    "chk": "ParamCheek",
    # 头部角度
    "ax":  "ParamAngleX",
    "ay":  "ParamAngleY",
    "az":  "ParamAngleZ",
    # 身体角度
    "bx":  "ParamBodyAngleX",
    "by":  "ParamBodyAngleY",
    "bz":  "ParamBodyAngleZ",
}

# 反向映射
PARAM_TO_ALIAS: dict[str, str] = {v: k for k, v in ALIAS_TO_PARAM.items()}

# 参数的默认范围（用于裁剪未在模型文件中声明的参数）
_DEFAULT_RANGES: dict[str, tuple[float, float, float]] = {
    "ParamEyeLOpen":      (0.0, 1.0, 1.0),
    "ParamEyeROpen":      (0.0, 1.0, 1.0),
    "ParamEyeLSmile":     (0.0, 1.0, 0.0),
    "ParamEyeRSmile":     (0.0, 1.0, 0.0),
    "ParamEyeBallX":      (-1.0, 1.0, 0.0),
    "ParamEyeBallY":      (-1.0, 1.0, 0.0),
    "ParamBrowLY":        (-1.0, 1.0, 0.0),
    "ParamBrowRY":        (-1.0, 1.0, 0.0),
    "ParamBrowLForm":     (-1.0, 1.0, 0.0),
    "ParamBrowRForm":     (-1.0, 1.0, 0.0),
    "ParamMouthForm":     (-1.0, 1.0, 0.0),
    "ParamMouthOpenY":    (0.0, 1.0, 0.0),
    "ParamCheek":         (0.0, 1.0, 0.0),
    "ParamAngleX":        (-30.0, 30.0, 0.0),
    "ParamAngleY":        (-30.0, 30.0, 0.0),
    "ParamAngleZ":        (-30.0, 30.0, 0.0),
    "ParamBodyAngleX":    (-30.0, 30.0, 0.0),
    "ParamBodyAngleY":    (-30.0, 30.0, 0.0),
    "ParamBodyAngleZ":    (-30.0, 30.0, 0.0),
}

# 嘴部参数 ID（TTS 口型同步场景需排除，避免与麦克风口型冲突）
_MOUTH_PARAM_IDS = {"ParamMouthForm", "ParamMouthOpenY"}

# 供 LLM 使用的参数描述文本
PARAM_DESCRIPTIONS = """可用参数（使用别名输出）：
- elo/ero: 左/右眼开度 [0,1]，1=全开，0=全闭
- els/ers: 左/右眼微笑 [0,1]，1=微笑，0=正常
- ebx/eby: 眼球方向 [-1,1]，正=右/上，负=左/下
- bly/bry: 眉毛高度 [-1,1]，正=上扬，负=下压
- bls/brs: 眉毛形态 [-1,1]，正=开心眉，负=生气眉
- mf: 嘴型 [-1,1]，正=微笑，负=悲伤
- mo: 嘴巴张开 [0,1]，1=全开
- chk: 脸颊红晕 [0,1]，1=最红（害羞/激动）
- ax/ay/az: 头部角度 [-30,30]，正=右转/上仰/右倾
- bx/by/bz: 身体角度 [-30,30]，正=右转/上仰/右倾"""


def _get_alias(param_id: str) -> str:
    return PARAM_TO_ALIAS.get(param_id, param_id)


def _resolve_alias(alias: str) -> str | None:
    return ALIAS_TO_PARAM.get(alias)


def _convert_aliases(aliases_dict: dict[str, float]) -> dict[str, float]:
    """将别名字典转换为完整参数 ID 字典；无效别名忽略。"""
    result: dict[str, float] = {}
    for alias, value in aliases_dict.items():
        param_id = _resolve_alias(alias)
        if param_id:
            try:
                result[param_id] = float(value)
            except (TypeError, ValueError):
                continue
    return result


# ============================================================
# 数据结构
# ============================================================


@dataclass
class MotionFrame:
    """单个动作帧。

    Attributes:
        duration: 帧持续时间（毫秒）
        parameters: 完整参数字典 {ParamId: value}
        expression: 可选的表情名称列表
    """
    duration: float = 1000.0
    parameters: dict[str, float] = field(default_factory=dict)
    expression: list[str] = field(default_factory=list)


# ============================================================
# MotionGenerator
# ============================================================


class MotionGenerator:
    """LLM 驱动的 Live2D 动作参数生成器。

    使用方式::

        gen = MotionGenerator(pm)
        frames = await gen.generate(text="你好呀~", context="用户: 你好", duration_ms=2000)
        gen.inject_to_vts(frames)

    或一步完成::

        await gen.generate_and_inject(text="你好呀~", context="用户: 你好")
    """

    def __init__(
        self,
        pm: PluginManager,
        exclude_mouth: bool = True,
        motion_boost: float = 1.25,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._pm = pm
        # TTS 场景默认排除嘴部参数，让 VTS 麦克风口型同步独立驱动嘴巴
        self._exclude_mouth = exclude_mouth
        # 关节类参数放大倍率（让动作更明显）
        self._motion_boost = max(1.0, float(motion_boost))
        self._timeout = timeout_seconds

        # 动作连贯性状态
        self._last_params: dict[str, float] = {}
        self._lock = threading.Lock()

    # ---- 公开接口 ----

    def generate_and_inject(
        self,
        text: str,
        context: str = "",
        duration_ms: float = 3000.0,
        previous_params: dict[str, float] | None = None,
    ) -> list[MotionFrame]:
        """同步入口：生成动作参数并立即注入 VTS。

        在 LiveSession worker 线程中调用，因此设计为同步方法。
        """
        frames = self.generate(text, context, duration_ms, previous_params)
        if frames:
            self.inject_to_vts(frames)
        return frames

    def generate(
        self,
        text: str,
        context: str = "",
        duration_ms: float = 3000.0,
        previous_params: dict[str, float] | None = None,
    ) -> list[MotionFrame]:
        """根据文本生成动作帧序列（同步，在调用线程内执行 LLM dispatch）。

        Args:
            text: 当前要生成动作的文本（如 TTS 句子或助手回复片段）
            context: 对话场景背景（如 "用户: xxx\n回复: yyy"）
            duration_ms: 动作总时长（毫秒），用于 LLM 规划动作节奏
            previous_params: 前一个动作的参数（None 则用内部追踪的上一帧）
        """
        if not text or not text.strip():
            return []

        llm_name = self._pm.first_of_kind("llm")
        if llm_name is None:
            logger.warning("[motion] 无 LLM 插件，跳过动作生成")
            return []

        effective_previous = previous_params
        if effective_previous is None:
            with self._lock:
                effective_previous = dict(self._last_params)

        messages = self._build_messages(text, duration_ms, context, effective_previous)

        logger.info("[motion] 调用 LLM 生成动作 text=%s duration=%dms",
                    text[:40], duration_ms)

        try:
            out = self._pm.dispatch(Message(
                type="llm.chat",
                payload=text,
                source="motion_generator",
                target=llm_name,
                meta={"kwargs": {"messages": messages}},
            ))
        except Exception as e:
            logger.warning("[motion] LLM 调用失败: %s", e)
            return []

        raw = (out.payload or "").strip()
        if not raw:
            return []

        result = self._parse_llm_response(raw)
        frames = self._parse_frames(result, duration_ms)

        if frames:
            with self._lock:
                self._last_params = dict(frames[-1].parameters)

        logger.info("[motion] 生成 %d 个动作帧", len(frames))
        return frames

    def inject_to_vts(self, frames: list[MotionFrame]) -> bool:
        """将动作帧注入 VTS（取第一帧参数）。

        VTS 的 InjectParameterDataRequest 接受参数列表并做平滑过渡；
        我们取首帧参数一次性注入，VTS 会自动插值。
        """
        if not frames:
            return False
        vts_name = self._pm.first_of_kind("vts")
        if vts_name is None:
            return False

        params = self._prepare_vts_params(frames[0].parameters)
        if not params:
            return False

        try:
            self._pm.dispatch(Message(
                type="vts.inject_params",
                payload={"params": params, "mode": "add", "face_found": True},
                source="motion_generator",
                target=vts_name,
            ))
            return True
        except Exception as e:
            logger.warning("[motion] VTS 参数注入失败: %s", e)
            return False

    def reset_state(self) -> None:
        """重置连贯性状态（角色切换时调用）。"""
        with self._lock:
            self._last_params.clear()
        logger.info("[motion] 状态已重置")

    # ---- 提示词构建 ----

    def _build_system_prompt(self) -> str:
        """构建系统提示词（固定部分，利于 LLM 缓存命中）。"""
        return f"""你是一个 Live2D 虚拟形象的动作控制器。根据输入文本和对话场景生成动作参数。

{PARAM_DESCRIPTIONS}

输出为 JSON：
{{"duration": 1500, "params": {{"ax": 15, "ay": -5, "els": 1}}}}

规则：
1. 使用参数别名输出（如 ax 代替 ParamAngleX）
2. 参数组合要自然，面部表情要丰富多样
3. 动作幅度要明显，不要太保守
4. 只需输出单帧动作，持续时间由 duration 字段控制
5. 从回复文本中推断最真实的情绪和意图，生成最合适的动作
6. 前一个动作参数可以帮助保持动作的连贯性，避免突兀变化"""

    def _build_context_message(
        self,
        context: str,
        previous_params: dict[str, float] | None,
    ) -> str | None:
        """构建上下文消息（变化频率较低的部分）。"""
        parts: list[str] = []
        if context:
            parts.append(f"【对话场景】\n{context}")
        if previous_params:
            alias_params = {
                _get_alias(pid): round(v, 2)
                for pid, v in previous_params.items()
            }
            parts.append(f"【前一个动作参数】\n{alias_params}（保持动作连贯性）")
        return "\n".join(parts) if parts else None

    def _build_input_message(self, text: str, duration_ms: float) -> str:
        return (
            f"当前回复：{text}\n"
            f"动作时长：{duration_ms}ms\n"
            f"请为这段回复生成合适的单帧动作。"
        )

    def _build_messages(
        self,
        text: str,
        duration_ms: float,
        context: str,
        previous_params: dict[str, float] | None,
    ) -> list[dict]:
        """组装完整的 messages 列表。"""
        messages: list[dict] = [
            {"role": "system", "content": self._build_system_prompt()},
        ]
        ctx_msg = self._build_context_message(context, previous_params)
        if ctx_msg:
            messages.append({"role": "user", "content": ctx_msg})
        messages.append({"role": "user", "content": self._build_input_message(text, duration_ms)})
        return messages

    # ---- 响应解析 ----

    @staticmethod
    def _parse_llm_response(raw: str) -> dict[str, Any]:
        """从 LLM 原始回复中提取 JSON。"""
        # 尝试直接解析
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        # 尝试提取 ```json ... ``` 代码块
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
        # 尝试提取第一个 {...} 对象
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        logger.warning("[motion] 无法解析 LLM 响应 JSON: %.100s...", raw)
        return {}

    def _parse_frames(self, raw_result: dict, fallback_duration: float) -> list[MotionFrame]:
        """解析 LLM 返回的动作帧，同时做参数裁剪。"""
        if not raw_result:
            return []

        duration = raw_result.get("duration", fallback_duration)
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            duration = fallback_duration

        raw_params = raw_result.get("params", {})
        # 别名 → 完整 ID
        parameters = _convert_aliases(raw_params)
        # 安全裁剪
        parameters = self._clamp_parameters(parameters)

        expression = raw_result.get("expr", [])
        if isinstance(expression, str):
            expression = [expression]

        return [MotionFrame(duration=duration, parameters=parameters, expression=expression)]

    # ---- 参数安全处理 ----

    def _clamp_parameters(self, parameters: dict[str, float]) -> dict[str, float]:
        """校验并裁剪 LLM 输出的参数。

        处理流程：
        1. 丢弃未知参数（防止 LLM 幻觉）
        2. 可选排除嘴部参数（TTS 口型由麦克风驱动）
        3. 对关节类参数做幅度放大
        4. 按 [min, max] 裁剪
        """
        validated: dict[str, float] = {}
        for param_id, value in parameters.items():
            if param_id not in _DEFAULT_RANGES:
                continue
            if self._exclude_mouth and param_id in _MOUTH_PARAM_IDS:
                continue

            min_v, max_v, default_v = _DEFAULT_RANGES[param_id]
            try:
                num = float(value)
            except (TypeError, ValueError):
                continue

            # 关节类参数放大
            if self._is_joint_param(param_id):
                num = default_v + (num - default_v) * self._motion_boost

            validated[param_id] = max(min_v, min(max_v, num))
        return validated

    @staticmethod
    def _is_joint_param(param_id: str) -> bool:
        """判断是否为关节/姿态类参数（可放大）。"""
        pid = param_id.lower()
        if "mouth" in pid:
            return False
        if "eye" in pid and "open" in pid:
            return False
        hints = ("angle", "body")
        return any(h in pid for h in hints)

    def _prepare_vts_params(self, parameters: dict[str, float]) -> list[dict]:
        """将参数字典转为 VTS InjectParameterDataRequest 格式。"""
        return [
            {"id": pid, "value": round(v, 4)}
            for pid, v in parameters.items()
        ]
