"""S5 单测：分层守护、组合根、缓存 key 与 kb_version 联动。

验收：
- application / fallback / domain 不得 import infrastructure 具体实现
  （端口经 ``QADependencies`` 注入，组合根是唯一组装点）；
- domain 零外部框架依赖（redis / langgraph / langchain / neo4j / milvus）；
- 组合根可用 overrides 注入替身、真实 ``kb_version_provider`` 读 manifest；
- 缓存 key 含 kb_version，版本变更即失效（决策表第 9 项）；
- S5 不产生任何真实外部连接（构造懒连接）。

不连 Neo4j、不连 Redis、不加载模型、不动正式库与 .env。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from config.settings import PROJECT_ROOT
from contexts.medical_qa.application.graph import make_cache_key
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.composition import build_dependencies, build_service, kb_version_provider
from contexts.medical_qa.domain.enums import ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle
from contexts.medical_qa.infrastructure.kb_manifest import DEFAULT_MANIFEST_PATH
from tests.support.layer_guard import MIN_FILES, scan

pytestmark = pytest.mark.unit


def _assert_layers_clean(layers: tuple[str, ...]) -> None:
    """AST 扫描 + 计数下限断言（扫描为空/目录改名会直接红，不会空转）。"""
    for layer in layers:
        count, violations = scan(layer, PROJECT_ROOT)
        assert count >= MIN_FILES[layer], f"{layer} 只扫描到 {count} 个模块"
        assert not violations, "；".join(str(v) for v in violations)


def test_application_and_fallback_do_not_import_infrastructure_implementations():
    _assert_layers_clean(("application", "fallback"))


def test_application_and_domain_never_import_scripts():
    # scripts 已列入 FORBIDDEN；本用例保留独立语义，便于失败时定位
    _assert_layers_clean(("application", "domain"))


def test_domain_layer_has_no_external_framework_dependencies():
    _assert_layers_clean(("domain",))


def test_composition_root_is_the_only_assembly_point():
    """组合根位于 medical_qa 根层，不在 application/domain/fallback 目录内。"""
    import contexts.medical_qa.composition as comp
    p = Path(comp.__file__)
    assert p.parent.name == "medical_qa"
    assert p.parent.parent.name == "contexts"
    assert "application" not in p.parts and "domain" not in p.parts


def test_kb_version_provider_reads_official_manifest():
    v = kb_version_provider()
    assert isinstance(v, str) and len(v) == 16
    assert DEFAULT_MANIFEST_PATH.is_file()


def test_kb_version_provider_returns_empty_on_missing(tmp_path: Path):
    assert kb_version_provider(tmp_path / "nope.json") == ""


def test_build_dependencies_with_overrides_has_no_network_calls():
    fake = MagicMock()
    deps = build_dependencies(overrides={
        "kg": fake, "documents": fake, "llm": fake, "cache": fake,
        "reliability": fake, "intent_fallback": fake, "entity_hints": fake,
    })
    assert isinstance(deps, QADependencies)
    assert deps.kg is fake and deps.cache is fake
    assert deps.health_disclaimer  # 来自 Settings
    assert fake.ping.call_count == 0  # 构造不触发健康检查


def test_build_service_with_overrides_is_usable():
    b = EvidenceBundle()
    b.add(Evidence("依据内容", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    kg = MagicMock(); kg.query.return_value = list(b.items); kg.ping.return_value = True
    docs = MagicMock(); docs.search.return_value = []
    llm = MagicMock(); llm.chat.return_value = "资料显示依据内容。"; llm.ping.return_value = True
    cache = MagicMock(); cache.get.return_value = None
    rel = MagicMock(); rel.check.return_value = ReliabilityLevel.SUPPORTED
    fb = MagicMock(); fb.recognize.return_value = None
    hints = MagicMock(); hints.resolve.return_value = ()
    svc = build_service(overrides={
        "kg": kg, "documents": docs, "llm": llm, "cache": cache,
        "reliability": rel, "intent_fallback": fb, "entity_hints": hints,
        "kb_version_provider": lambda: "testkb",
    })
    answer = svc.ask("难产有哪些症状")
    assert answer.status.value == "ok"
    assert make_cache_key("难产有哪些症状", "testkb") != make_cache_key("难产有哪些症状", "testkb2")


def test_cache_key_prefix_comes_from_settings_by_default():
    from config.settings import get_settings
    deps = build_dependencies(overrides={
        "kg": MagicMock(), "documents": MagicMock(), "llm": MagicMock(),
        "cache": MagicMock(), "reliability": MagicMock(),
        "intent_fallback": MagicMock(), "entity_hints": MagicMock(),
    })
    assert deps.cache_key_prefix == get_settings().redis_key_prefix


def test_graph_adapter_and_entity_resolver_share_one_neo4j_client():
    """P0b：图谱适配器与实体解析器共用同一个只读客户端。

    目的：一套驱动 / 一条连接池 / 一次路由表拉取，并让注入的 ``settings``
    对实体解析真正生效（``GraphEntityResolver`` 自身不接受 settings）。

    构造不发起连接（懒连接），因此这里可以只断言对象同一性与关闭语义：
    共享客户端由组合根持有，``kg.close()`` 不得把它关掉（否则另一条链路会被打死）。
    """
    deps = build_dependencies(overrides={
        "documents": MagicMock(), "llm": MagicMock(), "cache": MagicMock(),
        "reliability": MagicMock(), "intent_fallback": MagicMock(),
    })
    shared = deps.kg.client
    assert shared is deps.entity_hints.client, "图谱适配器与实体解析器必须共享同一客户端"

    deps.kg.close()  # 注入 client 时 _owns_client=False，不得关闭共享客户端
    assert deps.kg.client is shared
    assert deps.entity_hints.client is shared
