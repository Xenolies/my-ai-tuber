"""本地向量化模型封装。

不做独立插件——embedder 仅供 ``MilvusMemory`` 使用，函数式接口直接调用比
走 Message dispatch 更直接。模型加载耗时（首次几秒），故由
``MilvusMemory.on_register`` 持有实例，生命周期与之绑定。

默认推荐 BGE-small-zh-v1.5（~100MB / 512 维），平衡体积与效果。
"""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)


class LocalEmbedder:
    """本地 sentence-transformers 模型封装。

    线程安全：sentence-transformers 内部对单实例并发 encode 是安全的（PyTorch
    无状态推理），但保留一个 lock 给"加载阶段"独占——避免多线程同时 lazy load。
    """

    def __init__(
        self,
        model_path: str,
        device: str = "cpu",
        normalize: bool = True,
    ) -> None:
        self._model_path = model_path
        self._device = device
        self._normalize = normalize
        self._model = None
        self._lock = threading.Lock()
        self._dim: int | None = None

    @property
    def dim(self) -> int | None:
        return self._dim

    def load(self) -> None:
        """显式加载模型；首次调用即可，重复调用是 no-op。"""
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as e:
                raise RuntimeError(
                    "sentence-transformers 未安装；记忆插件需要本地向量化模型。"
                    "请 pip install -r requirements.txt"
                ) from e
            logger.info("[memory] 加载 embedder model=%s device=%s",
                        self._model_path, self._device)
            self._model = SentenceTransformer(self._model_path, device=self._device)
            # 通过一次 dummy 推理拿到维度——sentence-transformers 没直接暴露 dim
            sample = self._model.encode(["test"], normalize_embeddings=self._normalize)
            self._dim = int(sample.shape[1])
            logger.info("[memory] embedder 就绪 dim=%d", self._dim)

    def encode(self, texts: list[str]) -> "np.ndarray":
        """编码一批文本为向量；自动 L2 归一化以便与 IP 距离配合做 cosine。"""
        if self._model is None:
            self.load()
        return self._model.encode(texts, normalize_embeddings=self._normalize)
