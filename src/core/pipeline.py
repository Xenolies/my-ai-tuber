"""可配置流水线执行器。

替代硬编码的 LLM → Filter → TTS 顺序，允许通过 YAML/JSON 配置来定义
流水线步骤和执行顺序。支持条件路由和上下文变量传递。
"""
from __future__ import annotations

import logging
from typing import Any

from .message import Message
from .plugin_manager import PluginManager

logger = logging.getLogger(__name__)


class PipelineStep:
    """流水线中的单一步骤。

    Attributes:
        kind: 目标插件 kind（如 "llm" / "filter" / "tts"）
        msg_type: 发送的消息类型（如 "llm.chat" / "filter.process"）
        input_from: 从上下文变量中取输入数据。``"$input"`` 表示初始输入，
            ``"$step_name"`` 表示某步骤的输出，``"$step_name.field"`` 取嵌套字段。
        output_as: 输出存入上下文变量的名字（后续步骤可通过 input_from 引用）。
        condition: 可选的条件表达式。``"$var"`` 真值检查，``"!$var"`` 假值检查。
        kwargs_from: 从上下文取额外 kwargs 注入到消息 meta 中。
    """

    def __init__(
        self,
        kind: str,
        msg_type: str,
        input_from: str = "$input",
        output_as: str | None = None,
        condition: str | None = None,
        kwargs_from: dict[str, str] | None = None,
    ):
        self.kind = kind
        self.msg_type = msg_type
        self.input_from = input_from
        self.output_as = output_as
        self.condition = condition
        self.kwargs_from = kwargs_from or {}

    def __repr__(self) -> str:
        return f"PipelineStep(kind={self.kind}, msg_type={self.msg_type})"


class PipelineExecutor:
    """可配置流水线执行器。

    根据步骤定义列表顺序执行，每步：
      1. 检查条件（如有），不满足则跳过
      2. 从上下文中解析输入数据
      3. 构造 Message 并通过 PluginManager 分发
      4. 将结果存入上下文

    API 层调用 ``async_run``（异步），LiveSession 线程调用 ``run``（同步）。
    """

    def __init__(self, pm: PluginManager):
        self._pm = pm

    # ------------------------------------------------------------------
    # 公开接口
    # ------------------------------------------------------------------

    def run(
        self,
        steps: list[PipelineStep],
        input_data: Any = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """同步执行流水线（供 LiveSession 线程使用）。

        每步走 ``pm.dispatch()``（同步），内置错误隔离——单步失败不中断后续。
        """
        ctx = dict(context or {})
        ctx["$input"] = input_data
        logger.info("流水线执行开始 steps=%d", len(steps))
        for step in steps:
            self._execute_step(step, ctx, async_mode=False)
        return ctx

    async def async_run(
        self,
        steps: list[PipelineStep],
        input_data: Any = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """异步执行流水线（供 FastAPI 路由使用）。

        每步走 ``await pm.async_dispatch()``（异步），内置错误隔离。
        """
        ctx = dict(context or {})
        ctx["$input"] = input_data
        logger.info("异步流水线执行开始 steps=%d", len(steps))
        for step in steps:
            await self._execute_step_async(step, ctx)
        return ctx

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _execute_step(
        self,
        step: PipelineStep,
        ctx: dict[str, Any],
        async_mode: bool = False,
    ) -> None:
        """执行单步（同步路径）。"""
        if step.condition and not self._check_condition(step.condition, ctx):
            logger.debug("流水线步骤 %s 条件不满足，跳过", step.kind)
            return
        try:
            input_data = self._resolve_input(step.input_from, ctx)
            msg = self._build_message(step, input_data)
            result = self._pm.dispatch(msg)
            if step.output_as:
                ctx[step.output_as] = result.payload
            ctx[f"${step.output_as or step.kind}"] = result
        except Exception as e:
            logger.error("流水线步骤 %s 失败: %s", step.kind, e)
            if step.output_as:
                ctx[step.output_as] = None
            ctx[f"${step.output_as or step.kind}_error"] = str(e)

    async def _execute_step_async(self, step: PipelineStep, ctx: dict[str, Any]) -> None:
        """执行单步（异步路径）。"""
        if step.condition and not self._check_condition(step.condition, ctx):
            logger.debug("流水线步骤 %s 条件不满足，跳过", step.kind)
            return
        try:
            input_data = self._resolve_input(step.input_from, ctx)
            msg = self._build_message(step, input_data)
            result = await self._pm.async_dispatch(msg)
            if step.output_as:
                ctx[step.output_as] = result.payload
            ctx[f"${step.output_as or step.kind}"] = result
        except Exception as e:
            logger.error("流水线步骤 %s 失败: %s", step.kind, e)
            if step.output_as:
                ctx[step.output_as] = None
            ctx[f"${step.output_as or step.kind}_error"] = str(e)

    @staticmethod
    def _resolve_input(input_from: str, ctx: dict[str, Any]) -> Any:
        """解析 input_from 表达式。

        支持：
          - ``"$input"``: 返回初始输入
          - ``"$step_name"``: 返回某步骤的 payload
          - ``"$step_name.field"``: 返回 payload 的嵌套字段
        """
        if not input_from.startswith("$"):
            return input_from
        parts = input_from[1:].split(".", 1)
        var_name = parts[0]
        field_path = parts[1] if len(parts) > 1 else None
        value = ctx.get(var_name) if var_name != "input" else ctx.get("$input")
        if field_path and isinstance(value, dict):
            return value.get(field_path)
        return value

    @staticmethod
    def _check_condition(condition: str, ctx: dict[str, Any]) -> bool:
        """简单条件求值。

        支持：
          - ``"$var"``: 变量为真值时通过
          - ``"!$var"``: 变量为假值时通过
        """
        negate = condition.startswith("!")
        var_ref = condition[1:] if negate else condition
        if var_ref.startswith("$"):
            value = ctx.get(var_ref[1:])
        else:
            value = var_ref
        result = bool(value)
        return not result if negate else result

    def _build_message(self, step: PipelineStep, input_data: Any) -> Message:
        target = self._pm.first_of_kind(step.kind, required=True)
        meta: dict[str, Any] = {}
        if step.kwargs_from:
            # kwargs_from 引用上下文中的变量值
            pass  # 暂不实现；当前流水线不需要
        return Message(
            type=step.msg_type,
            payload=input_data,
            source="pipeline",
            target=target,
            meta=meta,
        )

    # ------------------------------------------------------------------
    # 预设流水线（常用场景）
    # ------------------------------------------------------------------

    @classmethod
    def chat_pipeline(cls) -> list[PipelineStep]:
        """标准对话流水线：LLM → Filter。"""
        return [
            PipelineStep(
                kind="llm", msg_type="llm.chat",
                input_from="$input", output_as="reply",
            ),
            PipelineStep(
                kind="filter", msg_type="filter.process",
                input_from="$reply", output_as="filtered",
                condition="$filter",
            ),
        ]

    @classmethod
    def tts_pipeline(cls) -> list[PipelineStep]:
        """TTS 合成流水线：Filter → TTS。"""
        return [
            PipelineStep(
                kind="filter", msg_type="filter.process",
                input_from="$input", output_as="filtered",
                condition="$apply_filter",
            ),
            PipelineStep(
                kind="tts", msg_type="tts.synthesize",
                input_from="$filtered.clean_text", output_as="audio",
            ),
        ]

    @classmethod
    def asr_llm_filter_tts_pipeline(cls) -> list[PipelineStep]:
        """端到端流水线：ASR → LLM → Filter → TTS。"""
        return [
            PipelineStep(
                kind="asr", msg_type="asr.transcribe",
                input_from="$input", output_as="transcript",
            ),
            PipelineStep(
                kind="llm", msg_type="llm.chat",
                input_from="$transcript", output_as="reply",
            ),
            PipelineStep(
                kind="filter", msg_type="filter.process",
                input_from="$reply", output_as="filtered",
                condition="$filter",
            ),
            PipelineStep(
                kind="tts", msg_type="tts.synthesize",
                input_from="$filtered.clean_text", output_as="audio",
            ),
        ]
