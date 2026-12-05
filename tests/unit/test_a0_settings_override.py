"""A0 配置加载层单测：``load_settings()`` 覆盖层语义与 ``get_settings()`` 单例不变。

锁定：
- ``get_settings()`` 一字未改：仍是 ``lru_cache`` 进程内单例，且**不读**覆盖层；
- ``load_settings()`` 每次返回**新对象**，只合并白名单 5 个 key；
- 覆盖层优先级高于 ``.env``（同名环境变量），仅重启生效（进程内不热更新）；
- 覆盖层缺失 / 损坏 / 非对象 / 白名单外 key 一律忽略，绝不导致启动失败；
- ``create_app()`` 改用 ``load_settings()``；
- A0 新增字段默认值：documents_root / ops_db_path / ingest_lock_path /
  config_override_path / cookie_secure / maintenance_retry_after_seconds。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from config import settings as settings_module
from config.settings import (
    CONFIG_OVERRIDE_WHITELIST,
    PROJECT_ROOT,
    Settings,
    get_settings,
    load_settings,
)

pytestmark = pytest.mark.unit


def _write_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: object) -> Path:
    path = tmp_path / "config_override.json"
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("CONFIG_OVERRIDE_PATH", str(path))
    return path


def test_get_settings_is_still_a_singleton_and_ignores_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_override(tmp_path, monkeypatch, {"retrieval_top_k": 99})
    assert get_settings() is get_settings()
    assert get_settings().retrieval_top_k != 99


def test_load_settings_returns_new_object_each_call():
    first = load_settings()
    second = load_settings()
    assert first is not second
    assert first is not get_settings()


def test_load_settings_without_override_matches_plain_settings():
    assert load_settings().model_dump() == Settings().model_dump()


def test_whitelist_is_exactly_five_keys():
    assert CONFIG_OVERRIDE_WHITELIST == (
        "retrieval_top_k",
        "retrieval_budget_seconds",
        "enable_subgraph",
        "enable_doc_multi_query",
        "warmup_on_startup",
    )
    for forbidden in ("answer_max_chars", "llm_max_tokens", "evidence_char_budget"):
        assert forbidden not in CONFIG_OVERRIDE_WHITELIST


def test_override_applies_whitelisted_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_override(
        tmp_path,
        monkeypatch,
        {
            "retrieval_top_k": 9,
            "retrieval_budget_seconds": 1.5,
            "enable_subgraph": False,
            "enable_doc_multi_query": True,
            "warmup_on_startup": True,
        },
    )
    cfg = load_settings()
    assert cfg.retrieval_top_k == 9
    assert cfg.retrieval_budget_seconds == 1.5
    assert cfg.enable_subgraph is False
    assert cfg.enable_doc_multi_query is True
    assert cfg.warmup_on_startup is True


def test_override_ignores_non_whitelisted_and_unknown_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    baseline = Settings()
    _write_override(
        tmp_path,
        monkeypatch,
        {
            "answer_max_chars": 9999,
            "llm_max_tokens": 9999,
            "evidence_char_budget": 9999,
            "totally_unknown_key": "x",
            "retrieval_top_k": 7,
        },
    )
    cfg = load_settings()
    assert cfg.retrieval_top_k == 7
    assert cfg.answer_max_chars == baseline.answer_max_chars
    assert cfg.llm_max_tokens == baseline.llm_max_tokens
    assert cfg.evidence_char_budget == baseline.evidence_char_budget
    assert not hasattr(cfg, "totally_unknown_key")


def test_override_wins_over_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RETRIEVAL_TOP_K", "3")
    _write_override(tmp_path, monkeypatch, {"retrieval_top_k": 11})
    assert load_settings().retrieval_top_k == 11


def test_broken_or_missing_override_never_breaks_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_override(tmp_path, monkeypatch, "{not-json")
    assert load_settings().retrieval_top_k == Settings().retrieval_top_k

    _write_override(tmp_path, monkeypatch, ["not", "an", "object"])
    assert load_settings().retrieval_top_k == Settings().retrieval_top_k

    monkeypatch.setenv("CONFIG_OVERRIDE_PATH", str(tmp_path / "missing.json"))
    assert load_settings().retrieval_top_k == Settings().retrieval_top_k


def test_new_a0_fields_have_frozen_defaults():
    cfg = Settings()
    assert cfg.documents_root == PROJECT_ROOT / "runtime" / "documents"
    assert cfg.ops_db_path == PROJECT_ROOT / "runtime" / "ops.db"
    assert cfg.ingest_lock_path == PROJECT_ROOT / "runtime" / "ingest.lock"
    assert cfg.config_override_path == PROJECT_ROOT / "runtime" / "config_override.json"
    assert cfg.cookie_secure is False
    assert cfg.maintenance_retry_after_seconds == 60


def test_create_app_uses_load_settings(monkeypatch: pytest.MonkeyPatch):
    from contexts.medical_qa.interfaces import app as app_module

    marker = Settings().model_copy(update={"app_name": "覆盖层生效标记"})
    monkeypatch.setattr(app_module, "load_settings", lambda: marker)
    app = app_module.create_app(enable_rate_limit=False)
    assert app.title == "覆盖层生效标记"


def test_settings_module_exposes_both_entrypoints():
    assert callable(settings_module.get_settings)
    assert callable(settings_module.load_settings)
