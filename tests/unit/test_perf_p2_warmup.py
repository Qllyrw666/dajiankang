"""P2 单测：启动预热（默认关闭、后台线程、失败不影响问答）。

覆盖点（对应用户确认的约束）：
- 预热顺序：缓存探测 → 图谱建连 → 文献（BGE-M3 → Milvus → BM25，由 search 内部保证）；
- 任一阶段失败（依赖不可用 / 抛异常）都只记录，**不阻断启动、不影响问答**；
- 预热不发起 LLM 生成调用（默认不烧 token）；
- 默认关闭，且 ``APP_ENV=test`` 时强制不预热（守住「存活探针零外部依赖」契约，
  否则走 lifespan 的测试会真的去加载模型）；
- 后台预热线程是守护线程且可完成、可回调报告。

纯单元测试：全部使用替身，不连 Neo4j / Milvus / 模型 / LLM。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config.settings import Settings
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.warmup import WarmupReport, warm_in_background, warm_service

pytestmark = pytest.mark.unit


def _fake_service(*, documents_ping: bool = True, boom_on: str | None = None) -> SimpleNamespace:
    """构造只含 ``dependencies`` 的替身服务；记录调用顺序。"""
    order: list[str] = []

    def _record(name: str, result):
        def _fn(*_a, **_kw):
            order.append(name)
            if boom_on == name:
                raise RuntimeError("boom")
            return result
        return MagicMock(side_effect=_fn)

    deps = SimpleNamespace(
        cache=SimpleNamespace(ping=_record("cache", True)),
        kg=SimpleNamespace(ping=_record("graph", True)),
        documents=SimpleNamespace(
            ping=_record("documents_ping", documents_ping),
            search=_record("documents_search", []),
        ),
        llm=SimpleNamespace(ping=_record("llm", True)),
    )
    service = SimpleNamespace(dependencies=deps)
    return SimpleNamespace(service=service, order=order, deps=deps)


def test_warm_service_runs_cache_graph_documents_in_order():
    fake = _fake_service()
    report = warm_service(fake.service)

    assert [s.name for s in report.steps] == ["cache", "graph", "documents"]
    assert fake.order == ["cache", "graph", "documents_ping", "documents_search"]
    assert report.ok is True
    assert report.failed == []
    assert report.total_seconds >= 0


def test_warm_service_marks_unavailable_documents_without_raising():
    fake = _fake_service(documents_ping=False)
    report = warm_service(fake.service, document_retry_delay_seconds=0.0)

    assert report.ok is False
    assert report.failed == ["documents"]
    assert "documents_search" not in fake.order, "文献库不可用时不得继续检索"


def test_warm_service_retries_documents_once_after_transient_failure():
    """重启窗口内 Milvus 锁未释放：首次 ping 失败要重试，不能留到首个请求（504）。"""
    attempts: list[int] = []

    def _flaky_ping() -> bool:
        attempts.append(1)
        return len(attempts) >= 2  # 第一次不可用，第二次恢复

    searched: list[str] = []
    service = SimpleNamespace(
        dependencies=SimpleNamespace(
            cache=SimpleNamespace(ping=lambda: True),
            kg=SimpleNamespace(ping=lambda: True),
            documents=SimpleNamespace(
                ping=_flaky_ping,
                search=lambda query, top_k=1: searched.append(query) or [],
            ),
            llm=SimpleNamespace(ping=lambda: True),
        )
    )
    report = warm_service(service, document_retry_delay_seconds=0.0)

    step = next(s for s in report.steps if s.name == "documents")
    assert step.ok is True, "一次重试后应恢复"
    assert len(attempts) == 2
    assert searched, "恢复后必须真的触发一次检索（模型/Milvus/BM25 才会加载）"


def test_warm_service_documents_fail_after_retries_exhausted():
    service = SimpleNamespace(
        dependencies=SimpleNamespace(
            cache=SimpleNamespace(ping=lambda: True),
            kg=SimpleNamespace(ping=lambda: True),
            documents=SimpleNamespace(ping=lambda: False, search=lambda *a, **k: []),
            llm=SimpleNamespace(ping=lambda: True),
        )
    )
    report = warm_service(service, document_retry_delay_seconds=0.0, document_retry_attempts=3)
    assert report.failed == ["documents"]
    assert report.ok is False


def test_warm_service_swallows_port_exceptions():
    fake = _fake_service(boom_on="graph")
    report = warm_service(fake.service)  # 不得抛

    step = next(s for s in report.steps if s.name == "graph")
    assert step.ok is False
    # L-4：失败详情保留异常类型 + 文本（截断 200 字），便于定位静默降级
    assert step.detail.startswith("RuntimeError")
    assert "boom" in step.detail
    assert "documents" in [s.name for s in report.steps], "单点失败不影响后续阶段"


def test_warm_service_can_skip_documents_and_llm():
    fake = _fake_service()
    report = warm_service(fake.service, include_documents=False, include_graph=False)

    assert [s.name for s in report.steps] == ["cache"]
    assert fake.order == ["cache"]


def test_warm_service_does_not_call_llm_by_default():
    fake = _fake_service()
    warm_service(fake.service)
    assert "llm" not in fake.order, "预热默认不得消耗 LLM token"


def test_warm_service_handles_object_without_dependencies():
    report = warm_service(object())
    assert report.steps == [] and report.total_seconds >= 0


def test_warm_in_background_runs_and_reports():
    fake = _fake_service()
    captured: list[WarmupReport] = []
    thread = warm_in_background(lambda: fake.service, on_report=captured.append)
    thread.join(timeout=10)

    assert not thread.is_alive()
    assert thread.daemon is True
    assert len(captured) == 1 and captured[0].ok is True


def test_warmup_disabled_by_default():
    app = create_app(enable_rate_limit=False)
    assert app.state.warmup_on_startup is False
    assert app.state.qa_service is None, "默认路径仍保持懒装配"


def test_warmup_forced_off_in_test_env():
    """conftest 设置了 APP_ENV=test：即使显式要求也必须关闭。"""
    app = create_app(enable_rate_limit=False, warmup_on_startup=True)
    assert app.state.warmup_on_startup is False


def test_warmup_enabled_on_settings_in_non_test_env():
    cfg = Settings(_env_file=None, APP_ENV="dev", WARMUP_ON_STARTUP=True)
    app = create_app(settings=cfg, service=MagicMock(), enable_rate_limit=False)
    assert app.state.warmup_on_startup is True


def test_warmup_default_is_documented_as_off():
    assert Settings(_env_file=None).warmup_on_startup is False
