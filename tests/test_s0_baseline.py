"""S0 基线验收：依赖、配置、日志脱敏、目录结构、最小 API。

全部为纯单元测试，不依赖 Neo4j / Milvus / 模型 / LLM。
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config.logging_config import SecretRedactingFilter, redact, setup_logging
from config.settings import PROJECT_ROOT, Settings, get_settings

EXPECTED_MODULES = [
    "fastapi",
    "uvicorn",
    "pydantic",
    "pydantic_settings",
    "langchain_core",
    "langchain_openai",
    "langchain_huggingface",
    "langchain_milvus",
    "langchain_text_splitters",
    "langgraph",
    "openai",
    "neo4j",
    "pymilvus",
    "sentence_transformers",
    "torch",
    "pypdf",
    "pymupdf",
    "rank_bm25",
    "jieba",
    "modelscope",
    "httpx",
]

LAYERS = ["domain", "application", "infrastructure", "interfaces", "fallback", "docs"]


@pytest.mark.unit
@pytest.mark.parametrize("module", EXPECTED_MODULES)
def test_dependency_importable(module: str) -> None:
    assert importlib.import_module(module) is not None


@pytest.mark.unit
def test_milvus_lite_available() -> None:
    assert importlib.util.find_spec("milvus_lite") is not None


@pytest.mark.unit
def test_project_layout() -> None:
    ctx = PROJECT_ROOT / "contexts" / "medical_qa"
    for layer in LAYERS:
        assert (ctx / layer).is_dir(), f"缺少分层目录: {layer}"
    for layer in LAYERS[:-1]:  # docs 是文档目录，不强制作为包
        assert (ctx / layer / "__init__.py").is_file(), f"缺少包初始化: {layer}"
    for d in ("data", "models", "dict", "eval", "tests", "config", "docs"):
        assert (PROJECT_ROOT / d).is_dir(), f"缺少目录: {d}"


@pytest.mark.unit
def test_context_dir_is_unique() -> None:
    """目录命名重构守护：contexts/ 下只有一个医疗问答物理目录，且无目录联接别名。"""
    contexts_root = PROJECT_ROOT / "contexts"
    dirs = [p for p in contexts_root.iterdir() if p.is_dir()]
    medical = sorted(p.name for p in dirs if p.name.startswith("medical_"))
    assert medical == ["medical_qa"], (
        f"限界上下文目录必须唯一且为 medical_qa，实际: {medical}"
    )
    for p in dirs:
        assert not p.is_junction(), f"不应存在目录联接别名: {p.name}"


@pytest.mark.unit
def test_env_file_and_gitignore() -> None:
    assert (PROJECT_ROOT / ".env").is_file(), "缺少 .env（可从 .env.example 复制）"
    assert (PROJECT_ROOT / ".env.example").is_file()
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore, ".env 必须被 git 忽略"
    assert (PROJECT_ROOT / "requirements.txt").is_file()
    assert (PROJECT_ROOT / "pytest.ini").is_file()


@pytest.mark.unit
def test_settings_load_secret_without_leaking() -> None:
    settings = Settings()
    key = settings.llm_api_key.get_secret_value()
    assert key.startswith("sk-") and len(key) > 20, "DeepSeek 密钥未正确加载"
    # 任何可打印形式都不得出现明文
    assert key not in repr(settings)
    assert key not in str(settings)
    assert key not in str(settings.model_dump())
    assert key not in str(settings.model_dump(mode="json"))
    assert key not in str(settings.masked_dump())
    assert settings.neo4j_database == "ai0923"
    # 必须是 IPv4 回环字面量：localhost 在 Windows 上优先解析 ::1，首次建连慢 4s
    assert settings.neo4j_uri == "neo4j://127.0.0.1:7687"
    assert settings.neo4j_password.get_secret_value(), "Neo4j 口令未配置"
    assert settings.llm_model == "deepseek-flash"


@pytest.mark.unit
def test_settings_env_override_and_defaults() -> None:
    # pydantic-settings 允许用「环境变量名（别名）」直接初始化，但静态类型签名
    # 只暴露字段名；这里用 dict 传参并定向忽略 call-arg，运行期行为不变。
    overrides = {
        "_env_file": None,
        "LLM_API_KEY": "sk-unit-test-1234567890",
        "NEO4J_PASSWORD": "neo4j-unit-test-pwd",
        "RETRIEVAL_TOP_K": 7,
        "APP_ENV": "test",
    }
    settings = Settings(**overrides)  # type: ignore[call-arg]
    assert settings.llm_api_key.get_secret_value() == "sk-unit-test-1234567890"
    assert settings.neo4j_password.get_secret_value() == "neo4j-unit-test-pwd"
    assert settings.retrieval_top_k == 7
    assert settings.cache_ttl_seconds == 300
    assert settings.max_question_length == 200
    assert settings.health_disclaimer  # 业务边界提示必须存在
    assert len(settings.secret_values) == 2


@pytest.mark.unit
def test_get_settings_is_singleton() -> None:
    get_settings.cache_clear()
    assert get_settings() is get_settings()
    get_settings.cache_clear()


@pytest.mark.unit
def test_secret_redaction() -> None:
    secret = "sk-unit-test-1234567890"
    assert redact(f"Authorization: {secret}", [secret]) == "Authorization: ***REDACTED***"

    record = logging.LogRecord(
        name="s0", level=logging.INFO, pathname=__file__, lineno=1,
        msg="token=%s", args=(secret,), exc_info=None,
    )
    f = SecretRedactingFilter([secret])
    assert f.filter(record) is True
    assert secret not in record.getMessage()
    assert "***REDACTED***" in record.getMessage()


@pytest.mark.unit
def test_setup_logging_installs_filter() -> None:
    log_settings = Settings(_env_file=None, LLM_API_KEY="sk-log-secret-123456")  # type: ignore[call-arg]
    setup_logging("INFO", log_settings)
    root = logging.getLogger()
    assert root.handlers

    filters = [
        f
        for handler in root.handlers
        for f in handler.filters
        if isinstance(f, SecretRedactingFilter)
    ]
    assert filters, "root handler 必须挂载脱敏过滤器"

    # 断言行为而非类型存在：已安装的过滤器必须知道**当前**配置里的密钥
    secret = "sk-log-secret-123456"
    record = logging.LogRecord(
        name="s0", level=logging.INFO, pathname=__file__, lineno=1,
        msg="key=%s", args=(secret,), exc_info=None,
    )
    for f in filters:
        f.filter(record)
    assert secret not in record.getMessage()
    assert "***REDACTED***" in record.getMessage()


@pytest.mark.unit
def test_formatter_redacts_traceback_text() -> None:
    """M-2：异常堆栈（exc_text）也必须脱敏——旧过滤器只处理 record.msg。"""
    from config.logging_config import RedactingFormatter, add_secrets

    secret = "sk-traceback-secret-999"
    add_secrets([secret])

    try:
        raise RuntimeError(f"connect failed: password={secret}")
    except RuntimeError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="s0", level=logging.ERROR, pathname=__file__, lineno=1,
        msg="boom", args=(), exc_info=exc_info,
    )
    text = RedactingFormatter("%(message)s").format(record)
    assert secret not in text
    assert "***REDACTED***" in text
    assert "Traceback" in text  # 堆栈本身仍然保留，便于排障


@pytest.mark.unit
def test_minimal_app_health() -> None:
    from main import create_app

    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert "大健康" in body["service"]
    # 响应中不得出现任何密钥
    assert "sk-" not in response.text
