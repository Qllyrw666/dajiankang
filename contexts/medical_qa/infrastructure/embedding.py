"""本地 BGE-M3 向量化适配器（S2-3）。

- 基于 ``langchain-huggingface.HuggingFaceEmbeddings``（LangChain 全家桶）；
- 模型完全本地加载，懒加载且只加载一次；``device=cpu``、输出归一化；
- dense 维度 1024（BGE-M3 CLS pooling，实测校验）；
- ``ping()`` 只做文件可用性检查，不触发 20s 级模型加载；
- 依赖缺失 / 加载失败统一包装为 InfrastructureError 子类（12.1）。

S2 只验证模型加载与编码能力；入库与混合检索属于 S3。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from .errors import ConfigurationError, ServiceUnavailableError

logger = get_logger(__name__)

EMBEDDING_DIMENSION = 1024

_REQUIRED_FILES: tuple[str, ...] = (
    "config.json",
    "modules.json",
    "tokenizer.json",
    "pytorch_model.bin",
    "1_Pooling/config.json",
)


class BgeM3Embeddings:
    """BGE-M3 dense embedding；线程不安全地共享单个实例即可（内部 SentenceTransformer 可并发读）。"""

    def __init__(
        self,
        model_path: Path | str | None = None,
        *,
        device: str | None = None,
        batch_size: int | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._model_path = Path(model_path) if model_path is not None else Path(self._settings.embedding_model_path)
        self._device = device or self._settings.embedding_device
        self._batch_size = int(batch_size or self._settings.embedding_batch_size)
        self._model: Any | None = None
        self._load_seconds: float | None = None
        # 加载约 14s / 2.1GB：启动预热线程与首个真实请求可能并发触发，
        # 没有这把锁会加载两份模型（内存翻倍），因此采用双检锁只加载一次。
        self._load_lock = threading.Lock()

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIMENSION

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def load_seconds(self) -> float | None:
        """首次加载耗时（秒）；未加载时为 None。"""
        return self._load_seconds

    def ping(self) -> bool:
        """模型文件齐备即可用；路径缺失返回 False，不抛异常（12.1）。"""
        if not self._model_path.is_dir():
            return False
        return all((self._model_path / rel).is_file() for rel in _REQUIRED_FILES)

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:  # 双检：并发线程只加载一次
                return self._model
            return self._load_locked()

    def _load_locked(self) -> Any:
        """真正的加载逻辑；调用方必须已持有 ``_load_lock``。"""
        if not self.ping():
            raise ConfigurationError("本地向量模型不可用，服务暂时不可用。")
        # 本地模型不联网校验；避免离线环境因 HF Hub 探测而卡顿或报错。
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        try:
            from langchain_huggingface import HuggingFaceEmbeddings
        except Exception as exc:
            logger.warning("langchain-huggingface 不可用: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

        started = time.perf_counter()
        try:
            self._model = HuggingFaceEmbeddings(
                model_name=str(self._model_path),
                model_kwargs={"device": self._device},
                encode_kwargs={
                    "normalize_embeddings": True,
                    "batch_size": self._batch_size,
                },
                show_progress=False,
            )
        except Exception as exc:
            logger.warning("BGE-M3 加载失败: %s", type(exc).__name__)
            self._model = None
            raise ServiceUnavailableError() from None
        self._load_seconds = time.perf_counter() - started
        logger.info("BGE-M3 加载完成，耗时 %.2fs", self._load_seconds)
        return self._model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """批量编码；结果归一化，维度 1024。"""
        if not texts:
            return []
        model = self._load()
        try:
            vectors = model.embed_documents([str(t) for t in texts])
        except Exception as exc:
            logger.warning("BGE-M3 批量编码失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        return [list(map(float, v)) for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        """单条查询编码；结果与 embed_documents 一致（同一 encode_kwargs）。"""
        model = self._load()
        try:
            vector = model.embed_query(str(text))
        except Exception as exc:
            logger.warning("BGE-M3 查询编码失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        return list(map(float, vector))


__all__ = ["BgeM3Embeddings", "EMBEDDING_DIMENSION"]
