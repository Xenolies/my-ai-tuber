"""本地向量化模型封装。

不做独立插件——embedder 仅供 ``MilvusMemory`` 使用，函数式接口直接调用比
走 Message dispatch 更直接。模型加载耗时（首次几秒），故由
``MilvusMemory.on_register`` 持有实例，生命周期与之绑定。

默认推荐 BGE-small-zh-v1.5（~100MB / 512 维），平衡体积与效果。

模型来源优先级：
  1) ``model_path`` 显式指定的本地目录（绝对或相对仓库根，含 config.json 即可）；
  2) 否则用 ``model_repo`` 从 ModelScope 下载到 ``cache_dir``。
HuggingFace Hub ID 不再作为默认 fallback——国内访问 HF 会卡死，必须走
ModelScope 镜像或本地目录。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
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
        model_path: str | None = None,
        model_repo: str | None = None,
        cache_dir: str | None = None,
        device: str = "cpu",
        normalize: bool = True,
    ) -> None:
        self._model_path = model_path
        self._model_repo = model_repo
        self._cache_dir = cache_dir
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
            load_path = self._resolve_path()
            logger.info("[memory] 加载 embedder path=%s device=%s",
                        load_path, self._device)
            self._model = SentenceTransformer(load_path, device=self._device)
            # 通过一次 dummy 推理拿到维度——sentence-transformers 没直接暴露 dim
            sample = self._model.encode(["test"], normalize_embeddings=self._normalize)
            self._dim = int(sample.shape[1])
            logger.info("[memory] embedder 就绪 dim=%d", self._dim)

    def _resolve_path(self) -> str:
        """定位本地目录或触发 ModelScope 下载，返回可直接传给 SentenceTransformer 的路径。"""
        repo_root = Path(__file__).resolve().parents[3]

        if self._model_path:
            p = Path(self._model_path)
            if not p.is_absolute():
                p = repo_root / p
            if p.exists():
                return str(p)
            logger.warning("[memory] embedder model_path 不存在，回退到 ModelScope 下载: %s", p)

        if not self._model_repo:
            raise RuntimeError(
                "embedder 未提供 model_path 或 model_repo；请在 config.yaml 的 "
                "Plugin.memory.params 中配置 embed_model_repo（ModelScope ID）"
            )

        try:
            from modelscope import snapshot_download
        except ImportError as e:
            raise RuntimeError(
                "modelscope 未安装且 embed_model_path 不可用；"
                "请 pip install modelscope 或提供本地模型路径"
            ) from e

        cache_dir = Path(self._cache_dir) if self._cache_dir else (repo_root / "models" / "embedder")
        if not cache_dir.is_absolute():
            cache_dir = repo_root / cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

        logger.info("[memory] ModelScope 下载 embedder repo=%s cache=%s",
                    self._model_repo, cache_dir)
        return snapshot_download(self._model_repo, cache_dir=str(cache_dir))

    def encode(self, texts: list[str]) -> "np.ndarray":
        """编码一批文本为向量；自动 L2 归一化以便与 IP 距离配合做 cosine。"""
        if self._model is None:
            self.load()
        return self._model.encode(texts, normalize_embeddings=self._normalize)


class RemoteEmbedder:
    """远程 OpenAI 兼容 Embedding API 封装（DeepSeek / OpenAI / 等）。

    与 ``LocalEmbedder`` 接口一致（``dim``、``load()``、``encode()``），
    方便 ``MilvusMemory`` 在两种后端之间无感切换。
    """

    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str = "deepseek-chat",
        timeout: float = 30.0,
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._dim: int | None = None
        self._ready = False

    @property
    def dim(self) -> int | None:
        return self._dim

    def load(self) -> None:
        """调用一次 API 获取向量维度并验证连通性。"""
        if self._ready:
            return
        import numpy as np
        vec = self.encode(["test"])
        self._dim = int(vec.shape[1])
        self._ready = True
        logger.info("[memory] RemoteEmbedder 就绪 model=%s dim=%d api=%s",
                    self._model, self._dim, self._api_base)

    def encode(self, texts: list[str]) -> "np.ndarray":
        import numpy as np
        try:
            import requests
        except ImportError:
            raise RuntimeError("requests 未安装；RemoteEmbedder 需要 requests 库")
        url = f"{self._api_base}/v1/embeddings"
        resp = requests.post(
            url,
            json={"model": self._model, "input": texts},
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            timeout=self._timeout,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Embedding API {url} 返回 {resp.status_code}: {resp.text[:300]}"
            )
        data = resp.json()
        items = sorted(data["data"], key=lambda x: x["index"])
        vecs = np.array([it["embedding"] for it in items], dtype=np.float32)
        # L2 归一化（与 LocalEmbedder 保持一致，IP 距离等价 cosine）
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        return vecs / norms


class PymilvusEmbedder:
    """pymilvus 内置轻量 Embedding 模型（DefaultEmbeddingFunction）。

    对应教程 ``pymilvus.model.DefaultEmbeddingFunction()``，768 维，
    无需额外下载模型，``pip install pymilvus[model]`` 即可使用。
    接口与 ``LocalEmbedder`` 一致。
    """

    def __init__(self) -> None:
        self._model = None
        self._dim: int | None = None

    @property
    def dim(self) -> int | None:
        return self._dim

    def load(self) -> None:
        if self._model is not None:
            return
        try:
            from pymilvus import model as milvus_model
        except ImportError:
            raise RuntimeError(
                "pymilvus[model] 未安装；请 pip install pymilvus[model]"
            )
        self._model = milvus_model.DefaultEmbeddingFunction()
        # DefaultEmbeddingFunction 固定 768 维
        self._dim = 768
        logger.info("[memory] PymilvusEmbedder 就绪 dim=%d", self._dim)

    def encode(self, texts: list[str]) -> "np.ndarray":
        import numpy as np
        if self._model is None:
            self.load()
        vecs = np.array(self._model.encode_documents(texts), dtype=np.float32)
        # L2 归一化
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        return vecs / norms
