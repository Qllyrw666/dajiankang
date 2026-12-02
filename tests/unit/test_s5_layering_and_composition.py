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

import re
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

pytestmark = pytest.mark.unit

_ROOT = PROJECT_ROOT / "contexts" / "medical_qa"

# 只检测 **import 语句**（避免把文档字符串、健康检查字典键等误判为依赖）
_INFRA_IMPORT = re.compile(
    r"^\s*(?:from\s+contexts\.medical_qa\.infrastructure\b"
    r"|from\s+(?:redis|neo4j|pymilvus|fakeredis|langchain_openai)\b"
    r"|import\s+(?:redis|neo4j|pymilvus|fakeredis)\b)",
    re.M,
)
_EXTERNAL_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(?:redis|fakeredis|langgraph|langchain|neo4j|pymilvus|fastapi|scripts)\b",
    re.M,
)


def _layer_sources(dirs: tuple[str, ...]) -> list[tuple[Path, str]]:
    out = []
    for d in dirs:
        for path in sorted((_ROOT / d).glob("*.py")):
            out.append((path, path.read_text(encoding="utf-8")))
    return out


def test_application_and_fallback_do_not_import_infrastructure_implementations():
    for path, source in _layer_sources(("application", "fallback")):
        match = _INFRA_IMPORT.search(source)
        assert match is None, (
            f"{path.relative_to(PROJECT_ROOT)} 不应 import 基础设施实现: {match.group(0).strip()}"
        )


def test_application_and_domain_never_import_scripts():
    pattern = re.compile(r"^\s*(from\s+scripts\b|import\s+scripts\b)", re.M)
    for path, source in _layer_sources(("application", "domain")):
        assert not pattern.search(source), f"{path.name} 出现对 scripts 的反向依赖"


def test_domain_layer_has_no_external_framework_dependencies():
    for path, source in _layer_sources(("domain",)):
        match = _EXTERNAL_IMPORT.search(source)
        assert match is None, f"{path.name} 出现外部依赖: {match.group(0).strip()}"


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
