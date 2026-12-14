"""Dense 检索后端：轻量 ONNX embedding + 按文本哈希的磁盘缓存。

选择 ``sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`` 的理由：

- 多语言：中文问题可以直接匹配英文原文，不依赖运行时翻译；
- 384 维、量化 ONNX 约 0.22 GB，2 vCPU / 8 GB 环境可跑；
- fastembed 自带 tokenizer 与 ONNX Runtime 推理，不引入 torch。

Dense 只索引英文原文；BM25 继续使用「英文原文 + 建库期中文译文」的双语索引。
两者是互补信号，由 Retriever 做 RRF 融合。

模型权重缓存在 ``models/fastembed``（不进 git）；向量按 chunk 文本 SHA1 缓存在
``data/papers/.cache/embeddings``（不进 git）。首次下载可用
``HF_ENDPOINT=https://hf-mirror.com``。
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path
from typing import Dict, Optional, Sequence

import numpy as np

from ..config import ROOT, settings


class EmbeddingUnavailable(RuntimeError):
    """模型/依赖/下载不可用时的清晰错误。"""


def _resolve(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def _normalize_rows(matrix: np.ndarray) -> np.ndarray:
    if matrix.size == 0:
        return matrix.astype(np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32)


class Embedder:
    """fastembed TextEmbedding 的薄封装，线程安全、懒加载。"""

    def __init__(self, model_name: Optional[str] = None, cache_dir: Optional[str] = None) -> None:
        self.model_name = model_name or settings.dense_model
        self.cache_dir = _resolve(cache_dir or settings.dense_model_cache)
        self._model = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> "Embedder":
        """显式加载模型；供建库/预检脚本在批处理前 fail-fast。"""
        self._ensure()
        return self

    def _ensure(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                from fastembed import TextEmbedding
            except Exception as exc:  # 依赖未安装不应让整个检索路径崩溃
                raise EmbeddingUnavailable(
                    "fastembed 未安装或导入失败；请 pip install fastembed，或设置 RETRIEVAL_MODE=bm25"
                ) from exc
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                self._model = TextEmbedding(
                    model_name=self.model_name,
                    cache_dir=str(self.cache_dir),
                )
            except Exception as exc:
                raise EmbeddingUnavailable(
                    f"无法加载 embedding 模型 {self.model_name}：{exc}"
                ) from exc
        return self._model

    def embed_passages(self, texts: Sequence[str], batch_size: int = 16) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        model = self._ensure()
        vectors = model.embed(list(texts), batch_size=max(1, int(batch_size)))
        return _normalize_rows(np.asarray(list(vectors), dtype=np.float32))

    def embed_query(self, text: str) -> np.ndarray:
        model = self._ensure()
        try:
            vectors = model.query_embed([text])
        except AttributeError:  # 老版本 fastembed 只有 embed()
            vectors = model.embed([text])
        matrix = _normalize_rows(np.asarray(list(vectors), dtype=np.float32))
        if matrix.shape[0] == 0:
            raise EmbeddingUnavailable("embedding 模型没有返回查询向量")
        return matrix[0]


_EMBEDDER: Optional[Embedder] = None
_EMBEDDER_LOCK = threading.Lock()


def get_embedder() -> Embedder:
    global _EMBEDDER
    with _EMBEDDER_LOCK:
        if _EMBEDDER is None or _EMBEDDER.model_name != settings.dense_model:
            _EMBEDDER = Embedder(settings.dense_model, settings.dense_model_cache)
    return _EMBEDDER


class EmbeddingCache:
    """文本哈希 → 向量 的进程内 + 磁盘缓存。"""

    def __init__(self, path: Path, embedder: Embedder) -> None:
        self.path = path
        self.embedder = embedder
        self._vectors: Dict[str, np.ndarray] = {}
        self._dirty = False
        self._lock = threading.RLock()
        self._load()

    @staticmethod
    def key(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with np.load(self.path, allow_pickle=False) as data:
                for name in data.files:
                    key = name[2:] if name.startswith("v_") else name
                    self._vectors[key] = np.asarray(data[name], dtype=np.float32)
        except Exception:
            # 损坏的缓存不阻塞启动；重新计算后覆盖即可。
            self._vectors = {}

    def vectors_for(self, texts: Sequence[str], batch_size: int = 16) -> np.ndarray:
        keys = [self.key(text) for text in texts]
        with self._lock:
            missing: Dict[str, str] = {}
            for text, key in zip(texts, keys):
                if key not in self._vectors and key not in missing:
                    missing[key] = text
            if missing:
                matrix = self.embedder.embed_passages(list(missing.values()), batch_size=batch_size)
                for key, vector in zip(missing.keys(), matrix):
                    self._vectors[key] = vector
                self._dirty = True
                self.save()
            if not keys:
                return np.zeros((0, 0), dtype=np.float32)
            return np.stack([self._vectors[key] for key in keys]).astype(np.float32)

    def save(self) -> None:
        if not self._dirty:
            return
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp = self.path.with_suffix(self.path.suffix + ".tmp")
                with open(temp, "wb") as handle:
                    np.savez_compressed(
                        handle,
                        **{f"v_{key}": value for key, value in self._vectors.items()},
                    )
                temp.replace(self.path)
                self._dirty = False
            except OSError:
                # 只读文件系统（镜像层/托管平台）不阻塞检索，下次再试。
                pass


_CACHES: Dict[Path, EmbeddingCache] = {}
_CACHE_LOCK = threading.Lock()


def _cache_path(model_name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", model_name)
    digest = hashlib.sha1(model_name.encode("utf-8")).hexdigest()[:8]
    return _resolve(settings.dense_vector_cache) / f"{safe}_{digest}.npz"


def get_vector_cache(embedder: Optional[Embedder] = None) -> EmbeddingCache:
    embedder = embedder or get_embedder()
    path = _cache_path(embedder.model_name)
    with _CACHE_LOCK:
        cache = _CACHES.get(path)
        if cache is None or cache.embedder.model_name != embedder.model_name:
            cache = EmbeddingCache(path, embedder)
            _CACHES[path] = cache
        return cache
