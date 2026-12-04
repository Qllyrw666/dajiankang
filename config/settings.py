"""应用配置（S0）。

设计约束：
- 所有敏感信息（API Key、数据库口令）只从环境变量 / .env 读取，类型为 SecretStr；
- 配置对象可被 repr / model_dump 打印，但不会泄露明文；
- 业务层只依赖本模块，不直接读 os.environ，便于测试与替换。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """全局配置。字段名与环境变量同名（大写），如 LLM_API_KEY、NEO4J_PASSWORD。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- 应用 ---
    app_name: str = "杏林大健康 AI 问答系统"
    app_env: Literal["dev", "test", "prod"] = "dev"
    app_debug: bool = False
    log_level: str = "INFO"

    # --- 路径 ---
    data_dir: Path = PROJECT_ROOT / "data"
    models_dir: Path = PROJECT_ROOT / "models"
    dict_dir: Path = PROJECT_ROOT / "dict"
    eval_dir: Path = PROJECT_ROOT / "eval"

    # --- LLM（OpenAI 兼容协议）---
    llm_api_base: str = "https://api.deepseek.com"
    llm_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    llm_model: str = "deepseek-flash"
    llm_timeout_seconds: float = 30.0
    llm_temperature: float = 0.1
    # 600 字中文回答约 900~1200 token，1024 会在句中断开
    llm_max_tokens: int = 1536

    # --- Neo4j 知识图谱（只读）---
    # 默认值必须是 IPv4 回环字面量：Windows 上 localhost 优先解析到 ::1，驱动要等
    # IPv6 连接失败才回落 127.0.0.1，实测首次建连 4.1s（IPv4 字面量仅 0.014s），
    # 且每个 Neo4j 驱动各付一次（图谱适配器 + 实体解析器）。
    neo4j_uri: str = "neo4j://127.0.0.1:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr = Field(default=SecretStr(""), repr=False)
    neo4j_database: str = "ai0923"
    neo4j_query_timeout_seconds: float = 10.0

    # --- Milvus Lite ---
    milvus_db_path: Path = PROJECT_ROOT / "milvus_medical.db"
    milvus_collection: str = "medical_documents"

    # --- 向量化模型 ---
    embedding_model_path: Path = PROJECT_ROOT / "models" / "bge-m3"
    embedding_device: str = "cpu"
    embedding_batch_size: int = 16

    # --- 检索 ---
    chunk_size: int = 500
    chunk_overlap: int = 80
    retrieval_top_k: int = 5
    rrf_k: int = 60

    # --- 多路召回增强（v5）---
    # 能力 = 端口是否注入；这两个开关只决定组合根是否构造增强适配器。
    enable_subgraph: bool = True
    enable_doc_multi_query: bool = False
    retrieval_budget_seconds: float = 2.5
    kg_limit: int = 10
    subgraph_limit: int = 40
    subgraph_candidate_limit: int = 5000
    subgraph_preselect_limit: int = 150
    subgraph_profile_top_n: int = 3
    evidence_char_budget: int = 6000
    evidence_max_item_chars: int = 600
    evidence_max_items: int = 20
    answer_max_chars: int = 600

    # --- 缓存（S5：Redis 实现 CachePort，domain 层不依赖 redis、端口签名不变）---
    cache_ttl_seconds: int = 300
    # 进程内实现遗留参数：Redis 方案不使用，仅为兼容既有配置/测试保留
    cache_max_size: int = 512
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: SecretStr = Field(default=SecretStr(""), repr=False)
    redis_key_prefix: str = "medical_qa:answer:"
    # 缓存是性能优化能力（12.4）：连接/读写超时必须短，故障快速降级，不拖慢问答
    redis_socket_timeout_seconds: float = 1.0
    redis_socket_connect_timeout_seconds: float = 1.0
    # redis-py 8 默认 retries=10 + 指数退避（无服务时单次操作阻塞约 15s，两次即触发 504）。
    # 缓存故障必须秒级失败，因此默认关闭重试；确需重试时再调大。
    redis_max_retries: int = 0
    # 熔断：Redis 一次失败后在冷却期内直接跳过远端调用，不再每次白等
    # socket_connect_timeout（本机实测每次 get/set 各 0.2s，合计约占单次问答 25%）。
    # 冷却结束自动放行一次探测，成功即恢复。
    redis_breaker_cooldown_seconds: float = 30.0

    # 进程内一级缓存（L1）：命中零网络往返；Redis 不可用时重复问题仍能复用结果（FR-028）
    local_cache_enabled: bool = True
    local_cache_max_entries: int = 256

    # --- 健康检查（D-R1）：/api/v1/health 的探测上限 ---
    # 依赖黑洞时单个 ping 可能吃到自身客户端超时（LLM 30/60s、Neo4j 30s），
    # 这里给每个依赖独立预算 + 整体兜底，避免探针挂起拖垮就绪检查。
    health_ping_timeout_seconds: float = 2.0
    health_llm_ping_timeout_seconds: float = 3.0
    health_total_timeout_seconds: float = 5.0

    # --- 接口 ---
    api_prefix: str = "/api/v1"
    max_question_length: int = 200
    # 调试用只读 trace：**默认关闭**，且仅在 app_env ∈ {dev,test} 生效。
    # 打开后才允许 ?include_trace=1 回传白名单键（路由策略属可被利用的信息，
    # prod 直接忽略该参数，响应体不含 trace 键）。
    enable_trace_expose: bool = False

    # --- P0 多轮会话记忆（docs/多轮会话记忆方案.md v3）---
    # 默认关闭：不配置即单轮行为——缓存键、响应体字段、单轮耗时都不变；
    # 记忆端口未装配时 session_id 一律忽略（不读不写、不回显）。
    enable_conversation_memory: bool = False
    # 会话库独立于知识库：放 runtime/，不进 data/（语料目录）、不参与 ingest / 备份。
    memory_db_path: Path = PROJECT_ROOT / "runtime" / "conversation.db"
    memory_ttl_seconds: int = 1800  # 30 分钟无活动即过期（惰性清理）
    memory_max_turns: int = 50  # 每会话保留轮数
    memory_max_sessions: int = 10000  # 全局会话上限，超出按最旧淘汰
    memory_prompt_turns: int = 3  # 进 prompt 的历史问题条数（P0 只放问题）
    memory_prompt_char_budget: int = 300  # 历史背景合计字符预算
    memory_expose_rewrite: bool = False  # 是否回显 X-Resolved-Question（debug 用）

    # --- S8a 组合链（确定性多跳：串行两次 18 类模板，不新增 Cypher）---
    # 默认开启（与 enable_subgraph 同类：确定性、只在共现问法下触发、有缺口闸门兜底）。
    # 关闭时 chain 检测不注册，行为与改造前逐字节一致。
    enable_chain_query: bool = True
    chain_top_n: int = 2  # 只对前 N 个中间实体做第二跳（证据预算 ≤12，见下）
    chain_hop1_limit: int = 6  # 第一跳最多保留几个中间实体
    chain_per_mid: int = 5  # 每个中间实体第二跳最多取几条
    chain_evidence_max: int = 12  # 链内证据上限（evidence_max_items=20 之内）

    # --- 启动预热 ---
    # 默认关闭：存活探针与单元测试保持"零外部依赖"契约。开启后由 lifespan 在
    # 后台线程加载 BGE-M3 + 打开 Milvus + 构建 BM25（约 16s / +2.5GB），
    # 把"首个开放式问题 16s"变成"服务启动后 1.5s"。演示 / 频繁重启时值得开。
    warmup_on_startup: bool = False

    # --- 安全与业务边界 ---
    health_disclaimer: str = (
        "本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生。"
        "涉及用药、诊疗决策请咨询专业医师。"
    )
    insufficient_evidence_notice: str = (
        "当前资料中未找到充分依据，以下内容仅供参考，请咨询专业人员核实。"
    )

    @property
    def secret_values(self) -> list[str]:
        """用于日志脱敏的明文列表（仅内部使用，不得输出到接口或日志）。"""
        values: list[str] = []
        for item in (self.llm_api_key, self.neo4j_password, self.redis_password):
            raw = item.get_secret_value() if isinstance(item, SecretStr) else str(item)
            if raw and len(raw) >= 6 and not raw.startswith("<"):
                values.append(raw)
        return values

    def masked_dump(self) -> dict:
        """可安全用于日志/响应的配置快照。"""
        data = self.model_dump(mode="json")
        return {k: ("***REDACTED***" if isinstance(getattr(self, k, None), SecretStr) else v)
                for k, v in data.items()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程内单例配置；测试可用 get_settings.cache_clear() 重置。"""
    return Settings()
