"""S2-3 集成测试：本地 BGE-M3 向量化适配器。

真实模型加载约 20s，用 module 级 fixture 只加载一次；另用 Mock 精确验证懒加载
与构造参数，避免重复加载。首次加载耗时与内存占用另在 S2 报告中记录。
"""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.embedding import (
    EMBEDDING_DIMENSION,
    BgeM3Embeddings,
)
from contexts.medical_qa.infrastructure.errors import (
    ConfigurationError,
    ServiceUnavailableError,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


@pytest.fixture(scope="module")
def embeddings():
    instance = BgeM3Embeddings()
    if not instance.ping():
        pytest.skip("BGE-M3 本地模型不可用（离线环境跳过 S2-3 集成测试）")
    return instance


def test_ping_true_for_existing_model():
    assert BgeM3Embeddings().ping() is True


def test_dimension_is_1024_and_normalized(embeddings):
    vector = embeddings.embed_query("高血压患者宜吃哪些食物")
    assert len(vector) == EMBEDDING_DIMENSION == 1024
    assert abs(math.sqrt(sum(x * x for x in vector)) - 1.0) < 1e-4


def test_chinese_semantic_similarity(embeddings):
    query = embeddings.embed_query("高血压患者宜吃哪些食物")
    near, far = embeddings.embed_documents(
        ["高血压适合吃什么食品", "今天天气不错适合散步"]
    )
    sim_near = _cosine(query, near)
    sim_far = _cosine(query, far)
    assert sim_near > sim_far + 0.2, f"语义区分不明显: near={sim_near:.4f} far={sim_far:.4f}"


def test_batch_matches_single(embeddings):
    text = "糖尿病患者需要做什么检查"
    single = embeddings.embed_query(text)
    batch = embeddings.embed_documents([text])[0]
    assert len(single) == len(batch) == 1024
    assert max(abs(a - b) for a, b in zip(single, batch)) < 1e-5


def test_empty_batch_returns_empty(embeddings):
    assert embeddings.embed_documents([]) == []


def test_load_stats_are_recorded(embeddings):
    assert embeddings.is_loaded is True
    assert embeddings.load_seconds is not None
    assert embeddings.load_seconds > 0


def test_lazy_loading_and_constructor_args(tmp_path, monkeypatch):
    """Mock：构造不加载；首次使用才加载且只加载一次；参数全部来自 config。"""
    created: list[dict] = []

    class FakeEmbeddings:
        def __init__(self, **kwargs):
            created.append(kwargs)

        def embed_documents(self, texts):
            return [[0.0] * EMBEDDING_DIMENSION for _ in texts]

        def embed_query(self, text):
            return [0.0] * EMBEDDING_DIMENSION

    # 函数内 `from langchain_huggingface import ...` 会拿到这里的假实现
    import langchain_huggingface

    monkeypatch.setattr(langchain_huggingface, "HuggingFaceEmbeddings", FakeEmbeddings)

    settings = get_settings()
    instance = BgeM3Embeddings()
    assert instance.is_loaded is False
    assert instance.load_seconds is None
    instance.embed_query("一")
    instance.embed_documents(["二", "三"])

    assert len(created) == 1, "模型应只加载一次（懒加载生效）"
    kwargs = created[0]
    assert kwargs["model_name"] == str(settings.embedding_model_path)
    assert kwargs["model_kwargs"]["device"] == settings.embedding_device
    assert kwargs["encode_kwargs"]["normalize_embeddings"] is True
    assert kwargs["encode_kwargs"]["batch_size"] == settings.embedding_batch_size
    assert kwargs["show_progress"] is False
    assert instance.load_seconds is not None


def test_ping_false_for_missing_model_path(tmp_path):
    assert BgeM3Embeddings(model_path=tmp_path / "does_not_exist").ping() is False


def test_missing_model_raises_configuration_error(tmp_path):
    with pytest.raises(ConfigurationError) as excinfo:
        BgeM3Embeddings(model_path=tmp_path / "does_not_exist").embed_query("测试")
    assert "Traceback" not in str(excinfo.value)


def test_encode_failure_wrapped_without_internal_details(embeddings, monkeypatch):
    fake = MagicMock()
    fake.embed_query.side_effect = RuntimeError("internal /secret/model/path")
    monkeypatch.setattr(embeddings, "_model", fake)
    with pytest.raises(ServiceUnavailableError) as excinfo:
        embeddings.embed_query("测试")
    assert "/secret/" not in str(excinfo.value)
    assert "Traceback" not in str(excinfo.value)
