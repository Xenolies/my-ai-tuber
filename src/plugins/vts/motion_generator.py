"""LLM 驱动的 Live2D 动作参数生成器。

参考 MoeChat 的 ExpressionGeneratorV2 设计，适配 llm_test311 的插件架构：
  - 参数别名系统：用短别名（ax/elo/mf 等）节省 LLM 输出的 token
  - 动态参数发现：从 VTS 拉取当前模型的真实 Live2D 参数（含 min/max/default），
    替代硬编码的范围常量，LLM 拿到完整的模型能力清单
  - 参数安全裁剪：过滤幻觉参数、范围裁剪、眼睛二值化、关节放大
  - 动作连贯性：通过 ``_last_params`` 追踪前一帧参数，传给 LLM 保持自然过渡
  - 模型专属提示词：支持 custom_prompt，适配不同 Live2D 模型的特色参数
  - **独立 LLM 客户端**：拥有自己的 httpx.Client 直接调用 OpenAI 兼容 API，
    与对话 LLM 插件分离，可配置不同的模型/API/超时参数。

非插件——供 LiveSession / chat 路由直接使用，类比 summarizer.py。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

import httpx

from ...core.message import Message
from ...core.plugin_manager import PluginManager

logger = logging.getLogger(__name__)

# ============================================================
# 参数别名系统（fallback；VTS 在线时从 Live2DParameterListRequest 动态获取）
# ============================================================

# 别名 → 完整参数 ID（用于 LLM 输出层，减少 token 消耗）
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
    # 头部角度（Face Rotation）
    "ax":  "ParamAngleX",       # Face Left/Right Rotation
    "ay":  "ParamAngleY",       # Face Up/Down Rotation
    "az":  "ParamAngleZ",       # Face Lean Rotation
    # 身体角度（Body Rotation）
    "bx":  "ParamBodyAngleX",   # Body Rotation X (左右倾)
    "by":  "ParamBodyAngleY",   # Body Rotation Y (前后倾)
    "bz":  "ParamBodyAngleZ",   # Body Rotation Z (扭转)
}

# 反向映射
PARAM_TO_ALIAS: dict[str, str] = {v: k for k, v in ALIAS_TO_PARAM.items()}

# 别名 → 可读中文说明（用于 LLM 提示词）
ALIAS_DESCRIPTIONS: dict[str, str] = {
    "elo":  "左眼开度 [0,1]",
    "ero":  "右眼开度 [0,1]",
    "els":  "左眼微笑 [0,1]",
    "ers":  "右眼微笑 [0,1]",
    "ebx":  "眼球水平 [-1,1] 负=看左,正=看右",
    "eby":  "眼球垂直 [-1,1] 负=看下,正=看上",
    "bly":  "左眉高度 [-1,1] 负=皱眉,正=挑眉",
    "bry":  "右眉高度 [-1,1] 负=皱眉,正=挑眉",
    "bls":  "左眉形态 [-1,1] 负=八字眉,正=倒八字",
    "brs":  "右眉形态 [-1,1] 负=八字眉,正=倒八字",
    "mf":   "嘴型 [-1,1] 负=嘟嘴,正=微笑",
    "mo":   "嘴巴张开 [0,1]",
    "chk":  "脸颊红晕 [0,1] 害羞/开心时增大",
    "ax":   "头部左右旋转 [-30,30] 负=向右转,正=向左转",
    "ay":   "头部上下旋转 [-30,30] 负=低头,正=抬头",
    "az":   "头部倾斜旋转 [-30,30] 负=右倾,正=左倾(歪头)",
    "bx":   "身体左右倾 [-10,10] 负=右倾,正=左倾",
    "by":   "身体前后倾 [-10,10] 负=后仰,正=前倾",
    "bz":   "身体扭转 [-10,10] 负=右转,正=左转",
}

# 默认范围（VTS 不在线时的 fallback）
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
    "ParamBodyAngleX":    (-10.0, 10.0, 0.0),
    "ParamBodyAngleY":    (-10.0, 10.0, 0.0),
    "ParamBodyAngleZ":    (-10.0, 10.0, 0.0),
}

# 嘴部参数 ID（TTS 口型同步场景需排除）
_MOUTH_PARAM_IDS = {"ParamMouthForm", "ParamMouthOpenY"}

# 面部核心参数——VTS 参数清单里命中这些关键字时列入"必须输出"列表
_CORE_PARAM_WORDS = (
    "eye", "brow", "mouth", "cheek", "angle", "body",
)


def _is_mouth_param(param_id: str) -> bool:
    """判断参数是否属于嘴部相关。"""
    return (param_id or "").lower().find("mouth") >= 0


def _is_eye_open_param(param_id: str) -> bool:
    """判断是否为眼睛开闭类参数（对二值化策略敏感）。"""
    pid = (param_id or "").lower().replace("_", "")
    return "eye" in pid and "open" in pid


def _is_joint_like(param_id: str) -> bool:
    """判断是否属于关节/姿态参数（可放大）。"""
    pid = (param_id or "").lower()
    if "mouth" in pid:
        return False
    if "eye" in pid and "open" in pid:
        return False
    hints = ("angle", "body")
    return any(h in pid for h in hints)


def _is_core_param(param_id: str) -> bool:
    """判断是否属于面部核心参数（应列入"必须输出"清单）。"""
    pid = (param_id or "").lower()
    return any(w in pid for w in _CORE_PARAM_WORDS)


def _resolve_alias(alias: str) -> str | None:
    return ALIAS_TO_PARAM.get(alias)


def _get_alias(param_id: str) -> str:
    return PARAM_TO_ALIAS.get(param_id, param_id)


def _auto_alias(param_id: str) -> str:
    """为不在预定义别名表中的参数 ID 自动生成短别名。"""
    name = param_id
    if name.startswith("Param"):
        name = name[5:]
    if not name:
        return param_id.lower()
    if name.isdigit():
        return f"p{name}"
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z][a-z]*|\d+", name)
    alias = "".join(w[0].lower() for w in words if w)
    if len(alias) < 2:
        alias = name[:3].lower()
    return alias


def load_vtube_parameters(vtube_json_path: str) -> dict:
    """从 VTube Studio 模型配置文件加载 ParameterSettings。

    返回:
        {
            "ranges": {param_id: (min, max, default)},
            "aliases": {alias: param_id},
            "descriptions": {alias: "名称 [min,max]"},
            "live2d_to_input": {OutputLive2D: Input},  # 注入时需要用 Input 名称
        }
    """
    with open(vtube_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    param_settings = data.get("ParameterSettings", [])
    ranges: dict[str, tuple[float, float, float]] = {}
    aliases: dict[str, str] = {}
    descriptions: dict[str, str] = {}
    live2d_to_input: dict[str, str] = {}  # OutputLive2D → Input（VTS inject 用）

    for p in param_settings:
        pid = p.get("OutputLive2D", "")
        if not pid:
            continue
        input_name = p.get("Input", "")
        name = p.get("Name", "")
        # 用 InputRange（VTS inject 接受的追踪源值域），而非 OutputRange（Live2D 参数值域）
        lo = float(p.get("InputRangeLower", -30))
        hi = float(p.get("InputRangeUpper", 30))
        if lo > hi:
            lo, hi = hi, lo
        default = round((lo + hi) / 2.0, 4)

        alias = PARAM_TO_ALIAS.get(pid) or _auto_alias(pid)

        ranges[pid] = (lo, hi, default)
        aliases[alias] = pid
        label = f"{name} [{lo:.1f},{hi:.1f}]" if name else f"[{lo:.1f},{hi:.1f}]"
        descriptions[alias] = label
        if input_name:
            live2d_to_input[pid] = input_name

    logger.info(
        "[motion] 从 %s 加载了 %d 个模型参数 (预定义%d + 自动生成%d, input映射%d)",
        vtube_json_path, len(ranges),
        sum(1 for pid in ranges if pid in PARAM_TO_ALIAS),
        sum(1 for pid in ranges if pid not in PARAM_TO_ALIAS),
        len(live2d_to_input),
    )
    return {"ranges": ranges, "aliases": aliases, "descriptions": descriptions, "live2d_to_input": live2d_to_input}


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

        gen.generate_and_inject(text="你好呀~", context="用户: 你好")
    """

    def __init__(
        self,
        pm: PluginManager,
        motion_api_base: str = "https://api.deepseek.com",
        motion_api_key: str = "",
        motion_model: str = "deepseek-v4-pro",
        motion_timeout: float = 10.0,
        exclude_mouth: bool = True,
        motion_boost: float = 1.25,
        eye_open_binary: bool = False,
        custom_prompt: str = "",
        vtube_config_path: str = "",
    ) -> None:
        self._pm = pm
        self._exclude_mouth = exclude_mouth
        self._motion_boost = max(1.0, float(motion_boost))
        self._eye_open_binary = eye_open_binary
        self._custom_prompt = custom_prompt.strip()

        # ---- 独立 LLM 客户端配置 ----
        self._motion_api_base = motion_api_base.rstrip("/")
        self._motion_api_key = motion_api_key
        self._motion_model = motion_model
        self._motion_timeout = motion_timeout
        self._llm_client: httpx.Client | None = None
        self._llm_client_lock = threading.Lock()

        # 从 vtube.json 加载模型专属参数表
        if vtube_config_path:
            vtube_cfg = load_vtube_parameters(vtube_config_path)
            self._vtube_ranges: dict[str, tuple[float, float, float]] = vtube_cfg["ranges"]
            self._vtube_aliases: dict[str, str] = vtube_cfg["aliases"]
            self._vtube_descriptions: dict[str, str] = vtube_cfg["descriptions"]
            # OutputLive2D → Input 映射（注入 VTS 时需要用 Input 名称，不是 Live2D 参数名）
            self._live2d_to_input: dict[str, str] = vtube_cfg["live2d_to_input"]
        else:
            self._vtube_ranges = {}
            self._vtube_aliases = {}
            self._vtube_descriptions = {}
            self._live2d_to_input = {}

        logger.info(
            "[motion] MotionGenerator 初始化: exclude_mouth=%s, motion_boost=%.2f, "
            "eye_open_binary=%s, custom_prompt=%s, vtube_params=%d, "
            "llm=%s model=%s timeout=%.1fs",
            self._exclude_mouth, self._motion_boost, self._eye_open_binary,
            bool(self._custom_prompt), len(self._vtube_ranges),
            self._motion_api_base, self._motion_model, self._motion_timeout,
        )

        # 动作连贯性状态
        self._last_params: dict[str, float] = {}
        self._lock = threading.Lock()

        # 持续注入循环状态
        self._inject_stop: threading.Event | None = None
        self._inject_thread: threading.Thread | None = None
        self._inject_params: list[dict] = []
        self._inject_vts_name: str = ""

        # 动态 VTS 参数缓存（从 Live2DParameterListRequest 拉取）
        # key = param_id, value = {"min", "max", "default"}
        self._vts_params: dict[str, dict] | None = None
        self._vts_params_lock = threading.Lock()
        self._vts_fetch_attempted = False

    # ---- 独立 LLM 客户端 ----

    def _get_llm_client(self) -> httpx.Client | None:
        """懒初始化 Motion 专用 LLM 客户端。

        API key 优先用 Motion 配置段；若为空则尝试从 PluginManager 的 LLM
        插件中提取（兼容旧配置迁移场景）。
        """
        with self._llm_client_lock:
            if self._llm_client is not None:
                return self._llm_client

            api_key = self._motion_api_key
            if not api_key:
                llm_name = self._pm.first_of_kind("llm")
                if llm_name:
                    llm_plugin = self._pm.get(llm_name)
                    api_key = getattr(llm_plugin, "api_key", "") or ""

            if not api_key:
                logger.warning("[motion] 未配置 Motion API key，动作生成将不可用")
                return None

            self._llm_client = httpx.Client(
                base_url=self._motion_api_base,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self._motion_timeout,
            )
            logger.info(
                "[motion] LLM 客户端已创建: %s model=%s timeout=%.1fs",
                self._motion_api_base, self._motion_model, self._motion_timeout,
            )
            return self._llm_client

    def _close_llm_client(self) -> None:
        """关闭 LLM 客户端（热重载 / 卸载时调用）。"""
        with self._llm_client_lock:
            if self._llm_client is not None:
                self._llm_client.close()
                self._llm_client = None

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
        """根据文本生成动作帧序列（同步，在调用线程内直接调用 LLM API）。

        Args:
            text: 当前要生成动作的文本（如 TTS 句子或助手回复片段）
            context: 对话场景背景（如 "用户: xxx\\n回复: yyy"）
            duration_ms: 动作总时长（毫秒），用于 LLM 规划动作节奏
            previous_params: 前一个动作的参数（None 则用内部追踪的上一帧）
        """
        if not text or not text.strip():
            return []

        client = self._get_llm_client()
        if client is None:
            return []

        effective_previous = previous_params
        if effective_previous is None:
            with self._lock:
                effective_previous = dict(self._last_params)

        messages = self._build_messages(text, duration_ms, context, effective_previous)

        logger.info("[motion] 调用 LLM 生成动作 text=%s duration=%dms",
                    text[:40], duration_ms)

        try:
            body = {
                "model": self._motion_model,
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 512,
                "response_format": {"type": "json_object"},
            }
            # 记录最后一条 user message（即当前动作生成 prompt）
            last_user = messages[-1]["content"] if messages else ""
            logger.info("[motion] LLM 输入 (last user): %s", last_user)
            resp = client.post("/v1/chat/completions", json=body)
            resp.raise_for_status()
            data = resp.json()
            raw = (data["choices"][0]["message"]["content"] or "").strip()
            logger.info("[motion] LLM 原始输出 (len=%d): %s", len(raw), raw)
        except Exception as e:
            logger.warning("[motion] LLM 调用失败: %s", e)
            return []
        if not raw:
            logger.warning("[motion] LLM 返回空内容")
            return []

        result = self._parse_llm_response(raw)
        frames = self._parse_frames(result, duration_ms)

        if frames:
            with self._lock:
                self._last_params = dict(frames[-1].parameters)

        logger.info("[motion] 生成 %d 个动作帧", len(frames))
        return frames

    def inject_to_vts(self, frames: list[MotionFrame]) -> bool:
        """将动作帧注入 VTS，并持续循环推送直到下一次 inject 覆盖。

        VTS InjectParameterDataRequest 是"单帧覆盖"——不持续推就会被面部追踪
        数据在下一帧覆盖回去。faceFound=False 告诉 VTS 本帧没有摄像头数据，
        完全使用注入值，配合持续循环才能让表情保持。
        """
        if not frames:
            return False
        vts_name = self._pm.first_of_kind("vts")
        if vts_name is None:
            return False

        params = self._prepare_vts_params(frames[0].parameters)
        if not params:
            return False

        # 停掉旧的注入循环
        self._stop_inject_loop()

        self._inject_params = params
        self._inject_vts_name = vts_name
        self._inject_stop = threading.Event()

        def _loop(stop: threading.Event, vts: str, p: list) -> None:
            while not stop.is_set():
                try:
                    self._pm.dispatch(Message(
                        type="vts.inject_params",
                        payload={"params": p, "mode": "set", "face_found": False},
                        source="motion_generator",
                        target=vts,
                    ))
                except KeyError:
                    # 插件已被卸载（热重载），静默退出注入循环
                    logger.debug("[motion] VTS 插件 %s 已不存在，注入循环退出", vts)
                    return
                except Exception as e:
                    logger.warning("[motion] VTS 参数注入失败: %s", e)
                stop.wait(0.05)  # 20 fps

        self._inject_thread = threading.Thread(
            target=_loop,
            args=(self._inject_stop, vts_name, params),
            daemon=True,
            name="vts-inject-loop",
        )
        self._inject_thread.start()
        return True

    def stop_inject_loop(self) -> None:
        """停止持续注入循环（角色切换 / 直播停止时调用）。"""
        self._stop_inject_loop()

    def _stop_inject_loop(self) -> None:
        stop = getattr(self, "_inject_stop", None)
        if stop is not None:
            stop.set()
        self._inject_stop = None
        self._inject_thread = None

    def reset_state(self) -> None:
        """重置连贯性状态（角色切换时调用）。"""
        self._stop_inject_loop()
        self._close_llm_client()
        with self._lock:
            self._last_params.clear()
        logger.info("[motion] 状态已重置")

    @property
    def custom_prompt(self) -> str:
        return self._custom_prompt

    @custom_prompt.setter
    def custom_prompt(self, value: str) -> None:
        self._custom_prompt = (value or "").strip()

    # ---- 动态 VTS 参数 ----

    def _fetch_vts_params(self) -> dict[str, dict] | None:
        """从 VTS 拉取当前模型的 Live2D 参数清单（含 min/max/default）。

        只在首次注入成功时触发一次，后续复用缓存。VTS 不在线则返回 None。
        """
        with self._vts_params_lock:
            if self._vts_fetch_attempted:
                return self._vts_params
            self._vts_fetch_attempted = True

        vts_name = self._pm.first_of_kind("vts")
        if vts_name is None:
            return None

        try:
            out = self._pm.dispatch(Message(
                type="vts.params.list",
                payload={},
                source="motion_generator",
                target=vts_name,
            ))
        except Exception as e:
            logger.warning("[motion] 拉取 VTS 参数失败: %s", e)
            return None

        payload = out.payload or {}
        params_list = payload.get("parameters") or []
        if not params_list:
            return None

        parsed: dict[str, dict] = {}
        for p in params_list:
            pid = p.get("id", "")
            if not pid:
                continue
            parsed[pid] = {
                "min": float(p.get("min", -30)),
                "max": float(p.get("max", 30)),
                "default": float(p.get("default", 0)),
            }
        with self._vts_params_lock:
            self._vts_params = parsed
        logger.info("[motion] 从 VTS 拉取到 %d 个 Live2D 参数", len(parsed))
        return parsed

    def _get_param_range(self, param_id: str) -> tuple[float, float, float]:
        """返回 ``(min, max, default)``，优先 VTS 真实范围，其次 vtube.json，再硬编码默认。"""
        vts = self._vts_params
        if vts and param_id in vts:
            info = vts[param_id]
            return info["min"], info["max"], info["default"]
        if param_id in self._vtube_ranges:
            return self._vtube_ranges[param_id]
        if param_id in _DEFAULT_RANGES:
            return _DEFAULT_RANGES[param_id]
        return (-30.0, 30.0, 0.0)

    def _all_known_params(self) -> dict[str, dict]:
        """返回"当前已知的所有可用参数"，优先 VTS，其次 vtube.json，最后硬编码默认。

        返回结构：``{param_id: {min, max, default}}``。
        """
        vts = self._fetch_vts_params()
        if vts:
            return dict(vts)
        result: dict[str, dict] = {}
        if self._vtube_ranges:
            for pid, (min_v, max_v, default_v) in self._vtube_ranges.items():
                result[pid] = {"min": min_v, "max": max_v, "default": default_v}
        else:
            for pid, (min_v, max_v, default_v) in _DEFAULT_RANGES.items():
                result[pid] = {"min": min_v, "max": max_v, "default": default_v}
        return result

    # ---- 提示词构建 ----

    def _build_parameter_descriptions(self) -> str:
        """将可用参数整理为 LLM 提示词文本片段。

        优先使用 VTS 动态参数（含真实范围）；VTS 不在线时降级为别名表。
        """
        params = self._all_known_params()
        if not params:
            return "（参数清单暂不可用）"

        rows: list[str] = []
        for pid, info in sorted(params.items()):
            alias = _get_alias(pid)
            desc = self._vtube_descriptions.get(alias) or ALIAS_DESCRIPTIONS.get(alias, "")
            min_v = info["min"]
            max_v = info["max"]
            label = f"{desc}" if desc else f"范围[{min_v},{max_v}]"
            rows.append(f"  - {alias} ({pid}): {label}")
        return "\n".join(rows)

    def _must_output_aliases(self) -> list[str]:
        """返回 LLM"必须输出"的别名列表。

        固定使用预定义核心别名（18 个），不根据 VTS 动态参数集扩张——
        否则 100+ 参数的 must-list 会撑爆 LLM 的 512 token 输出预算，
        导致 JSON 截断、解析失败。

        动态 VTS 参数仍然在 prompt 的"可用参数"段中完整描述，
        LLM 可以引用但非强制。
        """
        return list(ALIAS_DESCRIPTIONS.keys())

    def _build_system_prompt(self) -> str:
        """构建系统提示词。

        注入动态参数清单 + 别名映射表 + 模型专属规则，
        让 LLM 拿到尽可能完整的模型能力信息。
        """
        param_descriptions = self._build_parameter_descriptions()
        must_aliases = self._must_output_aliases()
        must_list = "、".join(must_aliases)

        eye_rule = (
            "眼睛开闭类参数必须只输出最小值（闭合）或最大值（全开），不要输出中间值。"
            if self._eye_open_binary
            else "眼睛开闭类参数可以输出区间内连续值。"
        )
        joint_rule = (
            "头部/身体等关节参数可适度放大变化，让动作更明显。"
            if self._motion_boost > 1.0
            else ""
        )

        base = f"""你是一个 Live2D 虚拟形象的动作控制器。根据输入文本和对话场景生成动作参数。

每次输出必须包含以下参数的数值（不得遗漏）：
{must_list}

可用参数（括号内为完整 ID 及范围）：
{param_descriptions}

输出格式（单帧 JSON）：
{{"duration": 1500, "params": {{"ax": 15, "ay": -5, "az": 3, "bx": 2, "by": 1, "els": 1, "chk": 0.5}}}}

规则：
1. 使用参数别名输出（如 ax 代替 ParamAngleX），duration 单位为 ms
2. 参数组合要自然且丰富——面部（眼/眉/脸颊）+ 头部（ax/ay/az）+ 身体（bx/by/bz）三层联动，
   避免只动面部不动头身，或只动头不动身体。动作幅度要明显但不夸张。
3. {eye_rule}
4. {joint_rule}
5. 头部控制要点：
   - ax（左右转头）：与视线方向配合，看左时 ax 正偏 + ebx 负偏
   - ay（上下点头）：附和时小幅正偏（抬头），思考时小幅负偏（低头）
   - az（歪头）：撒娇/疑惑时歪头 5~15 度，日常保持 -5~5 随机微动
6. 身体控制要点：
   - bx（左右倾）：跟随头部方向微倾，幅度约为 ax 的 1/3
   - by（前后倾）：兴奋/好奇时前倾 2~5，放松/后退时后仰 -2~-5
   - bz（扭转）：与 ax 同方向但幅度更小，增加自然感
7. 从回复文本推断情绪来组合动作：
   - 开心/惊讶 → 眼睛睁大 + 眉毛上扬 + 微笑 + 抬头(ay正) + 身体微前倾(by正)
   - 害羞/撒娇 → 脸颊红晕 + 头微侧(az偏) + 低头(ay负) + 身体微缩(by负)
   - 悲伤/低落 → 眼睛半闭 + 眉毛下拉 + 低头(ay负) + 身体微后仰
   - 生气/严厉 → 眉毛下压 + 嘴型收紧 + 头微前倾(ay微正) + 身体前倾(by正)
   - 疑惑/思考 → 眼球偏转 + 歪头(az偏) + 头微侧(ax偏)
   - 点头/附和 → ay 在 5~15 间小幅变化 + 身体微前倾
   - 兴奋/激动 → 大幅度表情 + 头部多方向小幅晃动 + 身体前倾
8. 前一个动作参数有助于保持连贯性——新动作不要跟上次差太多，自然过渡
9. 仅输出 JSON，不要解释"""

        if self._custom_prompt:
            base += f"\n\n【模型专属规则】\n{self._custom_prompt}"

        return base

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

    def _convert_aliases(self, aliases_dict: dict[str, float]) -> dict[str, float]:
        """将别名字典转换为完整参数 ID 字典；无效别名忽略。

        同时检查预定义别名表和 vtube.json 扩展别名表。
        """
        result: dict[str, float] = {}
        for alias, value in aliases_dict.items():
            param_id = ALIAS_TO_PARAM.get(alias) or self._vtube_aliases.get(alias)
            if param_id:
                try:
                    result[param_id] = float(value)
                except (TypeError, ValueError):
                    continue
        return result

    @staticmethod
    def _extract_json_balanced(text: str) -> str | None:
        """从文本中提取第一个平衡的 JSON 对象。

        用栈追踪括号深度 + 字符串状态机，比贪婪正则 ``\{[\s\S]*\}`` 可靠得多——
        后者在 LLM 输出多个 JSON 块或正文含 ``{}`` 时会匹配到非 JSON 内容。
        """
        start = text.find("{")
        if start == -1:
            return None

        depth = 0
        in_string = False
        escape = False

        for i in range(start, len(text)):
            c = text[i]
            if escape:
                escape = False
                continue
            if c == "\\" and in_string:
                escape = True
                continue
            if c == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]

        return None

    @staticmethod
    def _parse_llm_response(raw: str) -> dict[str, Any]:
        """从 LLM 原始回复中提取 JSON。"""
        # 1) 尝试直接解析（最理想的情况）
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        # 2) 尝试提取 ```json ... ``` 代码块
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
        # 3) 平衡括号提取（处理 LLM "废话 + JSON + 废话" 的输出）
        extracted = MotionGenerator._extract_json_balanced(raw)
        if extracted:
            try:
                return json.loads(extracted)
            except json.JSONDecodeError:
                pass
        # 4) 全部失败：留完整响应供排查（截断保护）
        snippet = raw[:300].replace("\n", "\\n")
        logger.warning(
            "[motion] 无法解析 LLM 响应 JSON (len=%d): %s%s",
            len(raw), snippet, "..." if len(raw) > 300 else "",
        )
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
        parameters = self._convert_aliases(raw_params)
        parameters = self._clamp_parameters(parameters)

        expression = raw_result.get("expr", [])
        if isinstance(expression, str):
            expression = [expression]

        return [MotionFrame(duration=duration, parameters=parameters, expression=expression)]

    # ---- 参数安全处理 ----

    def _clamp_parameters(self, parameters: dict[str, float]) -> dict[str, float]:
        """校验并裁剪 LLM 输出的参数。

        处理流程：
        1. 丢弃未知参数（优先 VTS 真实参数集，其次 fallback 表）
        2. 可选排除嘴部参数（TTS 口型由麦克风驱动）
        3. 对关节类参数做幅度放大
        4. 可选对眼睛开闭参数做二值化
        5. 按 [min, max] 裁剪
        """
        # 决定已知参数集：优先 VTS，其次 vtube.json / 硬编码 fallback
        known = self._vts_params
        if known is None:
            known = self._all_known_params()

        dropped_unknown: list[str] = []
        dropped_mouth: list[str] = []
        boosted: list[str] = []
        binarized: list[str] = []

        validated: dict[str, float] = {}
        for param_id, value in parameters.items():
            if param_id not in known:
                dropped_unknown.append(param_id)
                continue
            if self._exclude_mouth and _is_mouth_param(param_id):
                dropped_mouth.append(param_id)
                continue

            info = known[param_id]
            min_v = info["min"]
            max_v = info["max"]
            default_v = info["default"]
            if min_v > max_v:
                min_v, max_v = max_v, min_v

            try:
                num = float(value)
            except (TypeError, ValueError):
                continue

            # 关节放大
            if _is_joint_like(param_id):
                before = num
                num = default_v + (num - default_v) * self._motion_boost
                boosted.append(f"{_get_alias(param_id)}:{before:.2f}→{num:.2f}")

            # 眼睛二值化
            if self._eye_open_binary and _is_eye_open_param(param_id):
                before = num
                mid = (min_v + max_v) / 2.0
                num = max_v if num >= mid else min_v
                binarized.append(f"{_get_alias(param_id)}:{before:.2f}→{num:.2f}")

            validated[param_id] = round(max(min_v, min(max_v, num)), 4)

        if dropped_unknown:
            logger.info("[motion] 丢弃未知参数: %s", dropped_unknown)
        if dropped_mouth:
            logger.info("[motion] 排除嘴部参数: %s", dropped_mouth)
        if boosted:
            logger.info("[motion] 关节放大(boost=%.2f): %s", self._motion_boost, boosted)
        if binarized:
            logger.info("[motion] 眼睛二值化: %s", binarized)
        logger.info("[motion] 最终参数: %s",
                     {_get_alias(k): v for k, v in validated.items()})

        return validated

    def _prepare_vts_params(self, parameters: dict[str, float]) -> list[dict]:
        """将 Live2D 参数字典转为 VTS InjectParameterDataRequest 格式。

        VTS inject 用的是 Input 追踪源名称（如 FaceAngleX），不是 Live2D 参数名。
        同一 Input 可能被多个 Live2D 参数共用（如 Brows 驱动眉高和眉形），
        按 Input 去重，取所有共用该 Input 的 Live2D 参数值的均值。
        """
        # input_id → [value, ...]
        buckets: dict[str, list[float]] = {}
        for pid, v in parameters.items():
            input_id = self._live2d_to_input.get(pid, pid)
            buckets.setdefault(input_id, []).append(v)
        return [
            {"id": iid, "value": round(sum(vals) / len(vals), 4)}
            for iid, vals in buckets.items()
        ]
