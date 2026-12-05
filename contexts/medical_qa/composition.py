"""S5 组合根（Composition Root）：把真实适配器注入应用状态图。

放在 ``contexts/medical_qa/`` 根层（不属于 application / domain / fallback 目录），
因此 ``application`` / ``fallback`` 仍保持「只依赖领域端口、不 import 基础设施实现」。

- 生产缓存：真实 redis-py（``RedisCacheAdapter``）；本机无服务时自动降级（12.4）。
- 测试可通过 ``build_service(..., overrides=...)`` 注入任意端口替身。
- 不发起外部连接：所有适配器构造均为懒连接；首次调用才真正连 Neo4j / Milvus / LLM。
"""

from __future__ import annotations

from typing import Any

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from contexts.medical_qa.application.answer_generator import ANSWER_SYSTEM
from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.application.versioning import (
    GUARD_VERSION,
    RETRIEVAL_VERSION,
    pipeline_version,
)
from contexts.medical_qa.domain.ports import (
    CachePort,
    DocumentRetrievalPort,
    IntentRecognizerPort,
    KnowledgeGraphPort,
    LlmPort,
    ReliabilityCheckerPort,
)
from contexts.medical_qa.fallback.chain import FallbackChain
from contexts.medical_qa.infrastructure.conversation_memory import SqliteConversationMemory
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
from contexts.medical_qa.infrastructure.errors import ConfigurationError
from contexts.medical_qa.infrastructure.kb_manifest import DEFAULT_MANIFEST_PATH, load_manifest
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter
from contexts.medical_qa.infrastructure.llm_intent import LLM_INTENT_SYSTEM, LlmIntentRecognizer
from contexts.medical_qa.infrastructure.local_cache import LayeredCacheAdapter
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient
from contexts.medical_qa.infrastructure.redis_cache import RedisCacheAdapter
from contexts.medical_qa.infrastructure.reliability_checker import EvidenceCoverageReliabilityChecker

logger = get_logger(__name__)

__all__ = ["build_service", "build_dependencies", "kb_version_provider", "PIPELINE_VERSION"]

#: 管线版本 = 回答 prompt + 意图 prompt + 检索版本 + 守卫版本。
#: 任一段变化都会让旧缓存失效；只在组合根计算（它是唯一可同时读两侧常量的位置）。
PIPELINE_VERSION = pipeline_version(
    ANSWER_SYSTEM, LLM_INTENT_SYSTEM, RETRIEVAL_VERSION, GUARD_VERSION
)


def kb_version_provider(manifest_path: Any | None = None) -> str:
    """读 S3 ``config/manifest.json`` 的知识库版本；失败返回空串（不抛）。"""
    try:
        path = manifest_path or DEFAULT_MANIFEST_PATH
        return str(load_manifest(path).get("kb_version") or "")
    except Exception as exc:
        logger.debug("读取知识库版本失败: %s", type(exc).__name__)
        return ""


def build_dependencies(
    settings: Settings | None = None,
    *,
    overrides: dict[str, Any] | None = None,
) -> QADependencies:
    """组装全部端口；``overrides`` 可按端口名注入替身（测试用）。"""
    cfg = settings or get_settings()
    ov = dict(overrides or {})

    # 真实构造的适配器登记到依赖集合，由 ``QAService.close()`` 统一释放；
    # 注入的替身（overrides）所有权归调用方，组合根不代为关闭。
    owned: list[Any] = []

    def pick(name: str, factory) -> Any:
        if name in ov:
            return ov[name]
        adapter = factory()
        if callable(getattr(adapter, "close", None)):
            owned.append(adapter)
        return adapter

    llm: LlmPort = pick("llm", lambda: OpenAILlmAdapter(settings=cfg))

    # 图谱适配器与实体解析器**共用一个只读客户端**：一套驱动 / 一条连接池 /
    # 一次路由表拉取；也让 ``settings``（URI / 口令）对实体解析真正生效
    # （``GraphEntityResolver`` 自身不接受 settings，过去只能读全局配置）。
    # 所有权：归组合根持有并登记释放，两个使用方都不得 close——
    # kg 因注入 ``client`` 而 ``_owns_client=False``，GraphEntityResolver 无 close 路径。
    shared_kg_client: Neo4jReadOnlyClient | None = None
    if "kg" not in ov or "entity_hints" not in ov:
        shared_kg_client = Neo4jReadOnlyClient(settings=cfg)
        owned.append(shared_kg_client)

    kg_adapter = pick(
        "kg", lambda: Neo4jKnowledgeGraphAdapter(client=shared_kg_client, settings=cfg)
    )
    # 子图能力 = 端口是否注入（不设布尔开关，避免"配置开了但组合根漏透传"）。
    # 同一个适配器对象同时实现 KnowledgeGraphPort 与 SubgraphKnowledgePort。
    # 评测侧可通过 overrides 注入替身（离线跑多症状/面向用例；W1 的必需能力）。
    kg_subgraph = None
    if "kg_subgraph" in ov:
        kg_subgraph = ov["kg_subgraph"]
    elif cfg.enable_subgraph and "kg" not in ov:
        kg_subgraph = kg_adapter

    # P0 会话记忆：能力 = 端口是否注入。
    # 未启用（默认）且未注入替身 → None：recall/rewrite/remember 全部空转，
    # 缓存键、响应体、单轮耗时都与改动前逐字节一致。
    memory = None
    if "memory" in ov:
        memory = ov["memory"]  # 替身所有权归调用方，组合根不代为关闭
    elif cfg.enable_conversation_memory:
        memory = SqliteConversationMemory(
            cfg.memory_db_path,
            max_turns=cfg.memory_max_turns,
            max_sessions=cfg.memory_max_sessions,
            ttl_seconds=cfg.memory_ttl_seconds,
        )
        owned.append(memory)

    deps = QADependencies(
        kg=kg_adapter,
        documents=pick("documents", lambda: DocumentStore(settings=cfg)),
        llm=llm,
        # 分层缓存：L1 进程内（零网络往返，Redis 不可用时重复问题仍能命中）
        # + L2 Redis（多 worker / 跨进程共享）。故障均由适配器自身吞掉（12.4）。
        cache=pick(
            "cache",
            lambda: LayeredCacheAdapter(
                RedisCacheAdapter(settings=cfg),
                max_entries=cfg.local_cache_max_entries,
                ttl_seconds=cfg.cache_ttl_seconds,
                enabled=cfg.local_cache_enabled,
            ),
        ),
        reliability=pick("reliability", EvidenceCoverageReliabilityChecker),
        intent_fallback=pick("intent_fallback", lambda: LlmIntentRecognizer(llm)),
        entity_hints=pick(
            "entity_hints",
            lambda: (
                GraphEntityResolver()
                if shared_kg_client is None
                else GraphEntityResolver(client=shared_kg_client)
            ),
        ),
        kb_version_provider=ov.get("kb_version_provider", kb_version_provider),
        cache_key_prefix=ov.get("cache_key_prefix", cfg.redis_key_prefix),
        health_disclaimer=cfg.health_disclaimer,
        insufficient_notice=cfg.insufficient_evidence_notice,
        llm_confidence_threshold=ov.get("llm_confidence_threshold", 0.7),
        kg_limit=ov.get("kg_limit", cfg.kg_limit),
        document_top_k=cfg.retrieval_top_k,
        health_ping_timeout_seconds=cfg.health_ping_timeout_seconds,
        kg_subgraph=kg_subgraph,
        # 多查询变体文献检索：同样按端口注入表达能力（默认 None = 关闭）
        documents_multi=ov.get("documents_multi"),
        answer_pipeline_version=ov.get("answer_pipeline_version", PIPELINE_VERSION),
        retrieval_budget_seconds=cfg.retrieval_budget_seconds,
        subgraph_limit=cfg.subgraph_limit,
        document_multi_top_k=cfg.retrieval_top_k,
        memory=memory,
        memory_prompt_turns=cfg.memory_prompt_turns,
        memory_prompt_char_budget=cfg.memory_prompt_char_budget,
        # S8a 组合链：默认开启，但只在"共现问法 + 主体类型匹配"时触发
        chain_enabled=cfg.enable_chain_query,
        chain_top_n=cfg.chain_top_n,
        chain_hop1_limit=cfg.chain_hop1_limit,
        chain_per_mid=cfg.chain_per_mid,
        chain_evidence_max=cfg.chain_evidence_max,
        # P0-2：回答字数 / 证据预算从配置注入，应用层不读 settings
        answer_max_chars=cfg.answer_max_chars,
        evidence_char_budget=cfg.evidence_char_budget,
        evidence_max_item_chars=cfg.evidence_max_item_chars,
        evidence_max_items=cfg.evidence_max_items,
        resources=owned,
    )
    # 生产环境漏注入增强能力属于配置事故，启动即失败（而不是静默降级）
    if cfg.app_env == "prod" and cfg.enable_subgraph and deps.kg_subgraph is None:
        raise ConfigurationError("生产环境要求启用子图召回，但组合根未注入 SubgraphKnowledgePort")
    return deps


def build_service(
    settings: Settings | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    fallback: FallbackChain | None = None,
) -> QAService:
    """构建可直接使用的问答服务（S6 接口层将复用本函数）。"""
    deps = build_dependencies(settings, overrides=overrides)
    return QAService(deps, fallback=fallback)
