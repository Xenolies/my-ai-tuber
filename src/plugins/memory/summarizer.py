"""本地小 LLM 摘要 / 价值判断封装。

非插件。仅供 ``MilvusMemory`` 使用：
  - ``summarize_turn``：把"用户 + 回复"一对长句压成一句长期可读的事实
  - ``judge_and_summarize``：再加一道"值得记吗"的过滤，返回 None 表示丢弃

默认走 HuggingFace transformers 加载（Qwen2.5-0.5B-Instruct 或同尺寸的 chat LM）。
CPU 推理 0.5B 模型一句 1-3s，故所有调用都从后台线程触发，不阻塞主路径。

模型 lazy load（首次 summarize 时加载），避免阻塞 uvicorn 启动。

模型来源优先级：``model_path`` 本地目录 > ``model_repo`` ModelScope 下载到 ``cache_dir``。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class LocalSummarizer:
    """本地小 LLM 摘要器。

    出错策略：模型加载或推理失败时不抛——返回空字符串或 None 让 store
    自己决定 fallback（通常是"直接存原文"），保证记忆写入不会把主对话流打挂。
    """

    def __init__(
        self,
        model_path: str | None = None,
        model_repo: str | None = None,
        cache_dir: str | None = None,
        device: str = "cpu",
        max_new_tokens: int = 80,
    ) -> None:
        self._model_path = model_path
        self._model_repo = model_repo
        self._cache_dir = cache_dir
        self._device = device
        self._max_new_tokens = max_new_tokens
        self._tokenizer = None
        self._model = None
        self._lock = threading.Lock()
        self._broken = False  # 加载失败后置位，避免反复重试

    def _resolve_path(self) -> str | None:
        """定位本地目录或触发 ModelScope 下载，失败返回 None（调用方走 broken 分支）。"""
        repo_root = Path(__file__).resolve().parents[3]

        if self._model_path:
            p = Path(self._model_path)
            if not p.is_absolute():
                p = repo_root / p
            if p.exists():
                return str(p)
            logger.warning("[memory] summarizer model_path 不存在，回退到 ModelScope: %s", p)

        if not self._model_repo:
            logger.warning("[memory] summarizer 未提供 model_path 或 model_repo，禁用")
            return None

        try:
            from modelscope import snapshot_download
        except ImportError as e:
            logger.warning("[memory] modelscope 未安装且 summarizer_model_path 不可用: %s", e)
            return None

        cache_dir = Path(self._cache_dir) if self._cache_dir else (repo_root / "models" / "summarizer")
        if not cache_dir.is_absolute():
            cache_dir = repo_root / cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

        try:
            logger.info("[memory] ModelScope 下载 summarizer repo=%s cache=%s",
                        self._model_repo, cache_dir)
            return snapshot_download(self._model_repo, cache_dir=str(cache_dir))
        except Exception as e:
            logger.warning("[memory] summarizer ModelScope 下载失败: %s", e)
            return None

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
            load_path = self._resolve_path()
            if load_path is None:
                self._broken = True
                return False
            try:
                logger.info("[memory] 加载 summarizer path=%s device=%s",
                            load_path, self._device)
                tok = AutoTokenizer.from_pretrained(load_path, trust_remote_code=True)
                dtype = torch.float16 if self._device != "cpu" else torch.float32
                model = AutoModelForCausalLM.from_pretrained(
                    load_path,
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
            "请把下面这轮对话浓缩成一句中文陈述，严格保留以下信息：\n"
            "1. 所有具体数值、数字、百分比、等级、倍率、公式——原样保留，不可省略或概括\n"
            "2. 所有名词：人名、地名、游戏名、角色名、技能名、道具名——原样保留\n"
            "3. 用户明确要求记住的内容——原样保留\n"
            "4. 用户的偏好、身份、关键事件\n"
            "如果用户说\"记住 X\"，输出\"用户要求记住: X\"。\n"
            "如果涉及数值（如伤害、攻击力、暴击率等），必须把数字写进总结。\n"
            "不要引号，不要换行，不要解释，不要遗漏数字。\n"
            f"用户：{user}\n回复：{assistant}\n输出："
        )
        return self._generate(prompt)

    def judge_and_summarize(self, user: str, assistant: str) -> str | None:
        """判断 + 总结一体化：返回 None = 不值得记；否则返回一句摘要。"""
        prompt = (
            "判断以下对话是否包含值得长期记忆的信息。"
            "以下任一情形都应视为值得记住，不可跳过：\n"
            "A. 用户明确要求记住某件事（包含「记住」「记下」「别忘了」「帮我记」等词）\n"
            "B. 用户透露了偏好、个人事实、身份信息\n"
            "C. 对话中出现了重要的约定、数字、日期或决定\n"
            "D. 涉及游戏数值、属性、装备、配置等具体数据信息\n"
            "E. 涉及技术参数、设置、配置项等需要精确记忆的内容\n"
            "如确实不值得（纯闲聊、打招呼、无实质内容），仅输出 SKIP。\n"
            "否则用一句中文陈述总结，必须保留所有数字和专有名词，不要引号，不要换行。\n"
            f"用户：{user}\n回复：{assistant}\n输出："
        )
        out = self._generate(prompt)
        if not out:
            return None
        first = out.split()[0] if out.split() else ""
        if first.upper().startswith("SKIP"):
            return None
        return out.splitlines()[0].strip() or None
