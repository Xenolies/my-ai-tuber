"""本地小 LLM 摘要 / 价值判断封装。

非插件。仅供 ``MilvusMemory`` 使用：
  - ``summarize_turn``：把"用户 + 回复"一对长句压成一句长期可读的事实
  - ``judge_and_summarize``：再加一道"值得记吗"的过滤，返回 None 表示丢弃

默认走 HuggingFace transformers 加载（Qwen2.5-0.5B-Instruct 或同尺寸的 chat LM）。
CPU 推理 0.5B 模型一句 1-3s，故所有调用都从后台线程触发，不阻塞主路径。

模型 lazy load（首次 summarize 时加载），避免阻塞 uvicorn 启动。
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


class LocalSummarizer:
    """本地小 LLM 摘要器。

    出错策略：模型加载或推理失败时不抛——返回空字符串或 None 让 store
    自己决定 fallback（通常是"直接存原文"），保证记忆写入不会把主对话流打挂。
    """

    def __init__(
        self,
        model_path: str,
        device: str = "cpu",
        max_new_tokens: int = 80,
    ) -> None:
        self._model_path = model_path
        self._device = device
        self._max_new_tokens = max_new_tokens
        self._tokenizer = None
        self._model = None
        self._lock = threading.Lock()
        self._broken = False  # 加载失败后置位，避免反复重试

    def _ensure_loaded(self) -> bool:
        if self._broken:
            return False
        if self._model is not None:
            return True
        with self._lock:
            if self._model is not None:
                return True
            try:
                from transformers import AutoModelForCausalLM, AutoTokenizer
                import torch
            except ImportError as e:
                logger.warning("[memory] transformers/torch 未安装，summarizer 关闭: %s", e)
                self._broken = True
                return False
            try:
                logger.info("[memory] 加载 summarizer model=%s device=%s",
                            self._model_path, self._device)
                tok = AutoTokenizer.from_pretrained(self._model_path, trust_remote_code=True)
                dtype = torch.float16 if self._device != "cpu" else torch.float32
                model = AutoModelForCausalLM.from_pretrained(
                    self._model_path,
                    torch_dtype=dtype,
                    trust_remote_code=True,
                )
                model.to(self._device)
                model.eval()
                self._tokenizer = tok
                self._model = model
                logger.info("[memory] summarizer 就绪")
                return True
            except Exception as e:
                logger.warning("[memory] summarizer 加载失败，禁用: %s", e)
                self._broken = True
                return False

    def _generate(self, prompt: str) -> str:
        if not self._ensure_loaded():
            return ""
        try:
            import torch
            # Qwen 系列用 chat template；其他模型用普通 prompt 也能跑
            messages = [{"role": "user", "content": prompt}]
            try:
                text = self._tokenizer.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True,
                )
            except Exception:
                text = prompt
            inputs = self._tokenizer(text, return_tensors="pt").to(self._device)
            with torch.no_grad():
                out = self._model.generate(
                    **inputs,
                    max_new_tokens=self._max_new_tokens,
                    do_sample=False,
                    pad_token_id=self._tokenizer.eos_token_id,
                )
            new_tokens = out[0][inputs["input_ids"].shape[1]:]
            return self._tokenizer.decode(new_tokens, skip_special_tokens=True).strip()
        except Exception as e:
            logger.warning("[memory] summarizer 推理失败: %s", e)
            return ""

    def summarize_turn(self, user: str, assistant: str) -> str:
        """把一轮对话浓缩为一句长期事实；返回空串则调用方应 fallback。"""
        prompt = (
            "请把下面这轮对话浓缩成一句中文陈述，保留用户的偏好、身份或关键事件，"
            "不要引号，不要换行，不要解释。\n"
            f"用户：{user}\n回复：{assistant}\n输出："
        )
        return self._generate(prompt)

    def judge_and_summarize(self, user: str, assistant: str) -> str | None:
        """判断 + 总结一体化：返回 None = 不值得记；否则返回一句摘要。"""
        prompt = (
            "判断以下对话是否包含值得长期记住的信息（用户偏好、个人事实、重要事件）。"
            "如不值得，仅输出 SKIP；否则用一句中文陈述总结，不要引号，不要换行。\n"
            f"用户：{user}\n回复：{assistant}\n输出："
        )
        out = self._generate(prompt)
        if not out:
            return None
        first = out.split()[0] if out.split() else ""
        if first.upper().startswith("SKIP"):
            return None
        return out.splitlines()[0].strip() or None
