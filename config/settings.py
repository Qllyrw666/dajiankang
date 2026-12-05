"""应用配置（S0）。

设计约束：
- 所有敏感信息（API Key、数据库口令）只从环境变量 / .env 读取，类型为 SecretStr；
- 配置对象可被 repr / model_dump 打印，但不会泄露明文；
- 业务层只依赖本模块，不直接读 os.environ，便于测试与替换。
"""

from __future__ import annotations

import json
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

    # --- 运维控制台（A0）---
    # 资料登记根目录：服务端路径登记（不做浏览器上传），register 时做前缀校验。
    documents_root: Path = PROJECT_ROOT / "runtime" / "documents"
    # 运维库（账号 / 会话 / 令牌 / 审计 / 任务 / 采样 / 指标 / 错误流水 / 配置申请）。
    ops_db_path: Path = PROJECT_ROOT / "runtime" / "ops.db"
    # 入库 / 重建互斥锁：CLI 与后台共用同一文件。
    ingest_lock_path: Path = PROJECT_ROOT / "runtime" / "ingest.lock"
    # 配置覆盖层：仅白名单 key，优先级高于 .env，**仅重启生效**。
    config_override_path: Path = PROJECT_ROOT / "runtime" / "config_override.json"
    # 会话 Cookie 是否加 Secure（生产 https 置 true）。
    cookie_secure: bool = False
    # 维护态（入库 / 重建期间）POST /ask 返回 503 时带的 Retry-After 秒数。
    maintenance_retry_after_seconds: int = 60

    # --- 鉴权（A1）---
    # 员工端阶段③开关：true 时匿名 POST /ask 返回 401；默认 false（匿名照旧可用）。
    require_auth_for_ask: bool = False
    # 会话 Cookie 签名密钥（HMAC-SHA256）。留空时 dev/test 用进程内随机值
    # （重启即失效），app_env=prod 留空会直接启动失败。**不得写入日志**。
    ops_session_secret: SecretStr = SecretStr("")
    # CSRF 额外允许的 Origin（逗号分隔）；同源 Origin 与 Sec-Fetch-Site: same-origin
    # 始终放行，Cookie 认证的非 GET 缺失 Origin 一律 403。
    csrf_allowed_origins: str = ""

    @property
    def csrf_origin_allowlist(self) -> tuple[str, ...]:
        """CSRF 额外允许的 Origin 列表。"""
        return tuple(
            item.strip() for item in (self.csrf_allowed_origins or "").split(",") if item.strip()
        )

    # --- LLM（OpenAI 兼容协议）---
    llm_api_base: str = "https://api.deepseek.com"
    llm_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    llm_model: str = "deepseek-flash"
    # 生成链路超时：30s 是"等一个可能永远不回来的请求"，20s 足够长回答且更快失败
    llm_timeout_seconds: float = 20.0
    llm_temperature: float = 0.1
    # 关思考后 450 字中文回答约 270~350 token，512 留足余量且能快速触顶截断
    llm_max_tokens: int = 512
    # 实测 deepseek-flash 默认产出 reasoning token（132~620 个/次，占 completion
    # 的 30~50%），且计入 max_completion_tokens。关闭后同一 prompt 生成快 25~40%，
    # 输出内容不变（见 docs/时延优化方案评审与修订_20261204.md §2.2）。
    llm_enable_thinking: bool = False
    # 意图分类只需要一行 JSON：关思考 + 64 token + 2s 超时，不能拖住整条问答链路
    llm_intent_enable_thinking: bool = False
    llm_intent_max_tokens: int = 64
    llm_intent_timeout_seconds: float = 2.0

    # --- Neo4j 知识图谱（只读）---
    # 默认值必须是 IPv4 回环字面量：Windows 上 localhost 优先解析到 ::1，驱动要等
    # IPv6 连接失败才回落 127.0.0.1，实测首次建连 4.1s（IPv4 字面量仅 0.014s），
    # 且每个 Neo4j 驱动各付一次（图谱适配器 + 实体解析器）。
    neo4j_uri: str = "neo4j://127.0.0.1:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: SecretStr = Field(default=SecretStr(""), repr=False)
    neo4j_database: str = "ai0923"
    # 图谱查询实测 6ms 级；10s 只会让"偶发慢查询"变成用户侧 10s 长尾，收紧到 3s
    neo4j_query_timeout_seconds: float = 3.0

    # --- Milvus Lite ---
    milvus_db_path: Path = PROJECT_ROOT / "milvus_medical.db"
    milvus_collection: str = "medical_documents"
    # 向量检索源头超时：pymilvus 的 MilvusClient.search(timeout=...)
    milvus_search_timeout_seconds: float = 2.0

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
    evidence_char_budget: int = 3500
    evidence_max_item_chars: int = 400
    evidence_max_items: int = 20
    # 回答字数硬上限：prompt 里写死同一口径，生成后再按句截断兜底。
    # 实测每 100 字 ≈ 0.5~0.8s（开思考）/ 0.5s（关思考），600→450 省 0.8~1.2s。
    answer_max_chars: int = 450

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
    # 就绪门控：预热未完成时 /ask 最多等这么久（秒），超时按"未就绪"继续回答。
    # 只影响启动窗口内的前几个请求；配合"未就绪跳过文献"，1.5s 足够把首问
    # 压到秒级，又不会让用户明显感知到"卡住等预热"。
    warmup_wait_seconds: float = 1.5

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
        for item in (self.llm_api_key, self.neo4j_password, self.redis_password, self.ops_session_secret):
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


#: 配置覆盖层白名单：只有这 5 个 key 允许被 ``runtime/config_override.json`` 覆盖。
#: ``answer_max_chars`` / ``llm_max_tokens`` / ``evidence_char_budget`` 刻意**不入**白名单
#: （它们直接决定回答质量与成本，变更必须走代码评审而不是运维开关）。
CONFIG_OVERRIDE_WHITELIST: tuple[str, ...] = (
    "retrieval_top_k",
    "retrieval_budget_seconds",
    "enable_subgraph",
    "enable_doc_multi_query",
    "warmup_on_startup",
)


def _read_override(path: Path) -> dict:
    """读覆盖层 JSON；缺失 / 损坏 / 非对象一律返回 ``{}``（绝不因覆盖层启动失败）。"""
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_settings() -> Settings:
    """启动期配置：``Settings()`` → 合并覆盖层（仅白名单）→ 返回**新对象**。

    - 覆盖层优先级**高于** ``.env``（作为 ``Settings(**override)`` 的初始化参数传入，
      pydantic-settings 中 init 参数优先级最高），且**仅重启生效**；
    - 白名单之外的 key 一律忽略（不报错、不生效）；
    - 与 :func:`get_settings` 的单例语义互不影响：``get_settings()`` 一字未改，
      仍返回进程内单例；本函数每次返回新对象，供 ``create_app`` 使用。
    """
    base = Settings()
    override = _read_override(base.config_override_path)
    merged = {k: v for k, v in override.items() if k in CONFIG_OVERRIDE_WHITELIST}
    if not merged:
        return base
    return Settings(**merged)
