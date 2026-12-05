"""ops_console 接口层 DTO（A2~A6）：与前端 ``frontend/src/api/adminTypes.ts`` 逐字段一致。

约定：
- 字段名一律 snake_case，**与前端类型同名同序**（由
  ``tests/unit/test_admin_frontend_contract.py`` 逐项锁死）；
- 请求体一律 ``extra="forbid"``（多余字段 → 400，不静默丢弃）；
- 错误体复用共享契约 ``contexts.medical_qa.interfaces.schemas.ErrorResponse``（三字段）。

枚举（``Literal`` 别名）与 ``adminTypes.ts`` 的字符串联合类型取值、顺序完全一致；
领域枚举（role / task_status / lane / task_type）直接复用 ``domain.enums``，不重复定义。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    # 枚举 / Literal
    "AdminRole",
    "AuthMethod",
    "ConfigRequestStatus",
    "ErrorKind",
    "HealthStatus",
    "HealthWindow",
    "IngestMode",
    "MetricsRange",
    "TaskCheckpoint",
    "TaskEventLevel",
    # A1 鉴权
    "LoginRequest",
    "MeResponse",
    "PasswordChangeRequest",
    # A2 只读观测
    "MaintenanceState",
    "OverviewResponse",
    "DependencyItem",
    "WarmupState",
    "RuntimeInfo",
    "HealthCurrent",
    "HealthHistory",
    "HealthProbeResult",
    "MetricsHour",
    "MetricsSummary",
    "VersionsInfo",
    # A3 知识与资料
    "GraphRelation",
    "GraphSchema",
    "GraphPreviewRow",
    "GraphPreview",
    "GraphSample",
    "DocumentItem",
    "DocumentsList",
    "DocumentRegisterRequest",
    "DocumentRegisterResult",
    "PreflightRequest",
    "PreflightResult",
    "IngestRequest",
    "TaskRef",
    "ChunkItem",
    "ChunksPage",
    "ArchiveCandidatesResult",
    "TaskItem",
    "TaskList",
    "TaskDetail",
    "TaskEvent",
    "TaskEventsPage",
    "CancelResult",
    # A4 配置
    "ConfigItem",
    "ConfigSnapshot",
    "ConfigChange",
    "ConfigChanges",
    "ConfigRequestCreate",
    "ConfigRequestRef",
    "ConfigAppliedRequest",
    "ConfigAppliedResult",
    "ConfigWriteRequest",
    "ConfigWriteResult",
    "CacheClearResult",
    # A5 异常
    "ErrorItem",
    "ErrorList",
    "ErrorDetail",
    "ErrorFilter",
    # A6 能力 / 版本 / 用户 / 令牌
    "CapabilityIntent",
    "CapabilityRelation",
    "Capabilities",
    "PromptInfo",
    "PromptsInfo",
    "EvalRunRequest",
    "EvalReport",
    "EvalReports",
    "UserItem",
    "UserList",
    "UserCreateRequest",
    "UserUpdateRequest",
    "ResetPasswordResult",
    "TokenItem",
    "TokenList",
    "TokenCreateRequest",
    "TokenCreateResult",
]

# --------------------------------------------------------------------------- 枚举


#: 账号角色（与 ``domain.enums.Role`` 取值一致；前端 ``AdminRole`` 同值）
AdminRole = Literal["admin", "maintainer", "employee"]
AuthMethod = Literal["cookie", "bearer", "anonymous"]
TaskCheckpoint = Literal["parsed", "embedded", "inserting", "manifest"]
ErrorKind = Literal["server_error", "timeout", "rate_limited", "degraded", "unhandled"]
HealthStatus = Literal["ok", "degraded", "unavailable"]
ConfigRequestStatus = Literal["requested", "applied"]
IngestMode = Literal["parse_only", "dry_run", "ingest"]
TaskEventLevel = Literal["info", "warn", "error"]
MetricsRange = Literal["24h", "7d", "30d"]
HealthWindow = Literal["24h", "7d"]


class _Model(BaseModel):
    """统一基类：多余字段一律 400。"""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- A1 鉴权


class LoginRequest(_Model):
    username: str
    password: str


class MeResponse(_Model):
    username: str
    display_name: str
    role: AdminRole
    permissions: list[str]
    must_change_password: bool


class PasswordChangeRequest(_Model):
    current_password: str
    new_password: str


# --------------------------------------------------------------------------- A2 只读观测


class MaintenanceState(_Model):
    """维护态（入库 / 重建期间）：``POST /api/v1/ask`` 返回 503 + Retry-After。"""

    active: bool
    task_id: str | None = None
    since: str | None = None


class OverviewResponse(_Model):
    maintenance: MaintenanceState
    health: HealthStatus
    dependencies: dict[str, bool]
    ask_count_24h: int
    error_count_24h: int
    degraded_count_24h: int
    p95_ms_24h: float | None
    active_tasks: int


class DependencyItem(_Model):
    name: str
    required: bool
    available: bool
    note: str


class WarmupState(_Model):
    enabled: bool
    done: bool
    report: dict[str, Any] | None


class RuntimeInfo(_Model):
    app_name: str
    app_env: str
    app_version: str
    python_version: str
    pid: int
    process_start_at: str
    uptime_seconds: float
    dependency_matrix: list[DependencyItem]
    warmup: WarmupState
    documents_root: str
    milvus_collection: str
    kb_version: str


class HealthCurrent(_Model):
    ts: str
    status: HealthStatus
    kg: bool
    documents: bool
    cache: bool
    latency_ms: float | None


class HealthHistory(_Model):
    window: HealthWindow
    samples: list[HealthCurrent]


class HealthProbeResult(_Model):
    cached: bool
    cooldown_seconds: float
    result: HealthCurrent


class MetricsHour(_Model):
    hour: str
    ask_count: int
    ok_count: int
    error_count: int
    degraded_count: int
    p50_ms: float | None
    p95_ms: float | None
    cache_hit_count: int
    reliability: dict[str, int]
    sources: dict[str, int]


class MetricsSummary(_Model):
    """口径（互斥）：``ok_count + degraded_count + error_count = ask_count``。"""

    range: MetricsRange
    hours: list[MetricsHour]
    ask_count: int
    error_rate: float
    degraded_rate: float
    cache_hit_rate: float
    p50_ms: float | None
    p95_ms: float | None


class VersionsInfo(_Model):
    app_version: str
    pipeline_version: str
    kb_version: str
    manifest_version: int
    embedding_model: str
    collection: str
    chunk_size: int
    chunk_overlap: int
    ops_schema_version: int


# --------------------------------------------------------------------------- A3 知识与资料


class GraphRelation(_Model):
    name: str
    label: str
    available: bool
    gap_note: str | None


class GraphSchema(_Model):
    node_labels: list[str]
    relations: list[GraphRelation]


class GraphPreviewRow(_Model):
    subject: str
    relation: str
    object: str


class GraphPreview(_Model):
    query_type: str
    subject: str
    rows: list[GraphPreviewRow]
    truncated: bool


class GraphSample(_Model):
    intent: str
    question: str
    rows: list[GraphPreviewRow]


class DocumentItem(_Model):
    """``doc_id`` = sha256 前 12 位。"""

    doc_id: str
    file: str
    sha256: str
    size_bytes: int
    pages: int
    chunks: int
    has_text: bool
    in_manifest: bool
    in_store: bool
    consistent: bool
    archived_candidate: bool


class DocumentsList(_Model):
    documents: list[DocumentItem]
    manifest_document_count: int
    store_document_count: int
    store_chunk_count: int
    consistent: bool
    archived_candidates: list[str]


class DocumentRegisterRequest(_Model):
    path: str


class DocumentRegisterResult(_Model):
    doc_id: str
    file: str
    sha256: str
    size_bytes: int
    duplicate: bool
    duplicate_of: str | None


class PreflightRequest(_Model):
    """预检固定以 ``parse_only`` 执行；``mode`` 声明**将要执行**的模式（token 绑定它）。"""

    doc_ids: list[str]
    mode: IngestMode = "ingest"


class PreflightResult(_Model):
    confirm_token: str
    expires_at: str
    mode: IngestMode
    doc_ids: list[str]
    document_count: int
    chunk_count: int
    duplicates: list[str]
    empty_text: list[str]
    estimated_seconds: int
    high_cost: bool


class IngestRequest(_Model):
    doc_ids: list[str]
    mode: IngestMode
    confirm_token: str


class TaskRef(_Model):
    task_id: str
    status: str
    deduped: bool


class ChunkItem(_Model):
    chunk_id: int
    page: int
    content: str


class ChunksPage(_Model):
    doc_id: str
    chunks: list[ChunkItem]
    limit: int
    total: int


class ArchiveCandidatesResult(_Model):
    registered: list[str]
    note: str


class TaskItem(_Model):
    id: str
    type: str
    lane: str
    status: str
    progress: int
    created_at: str
    started_at: str | None
    finished_at: str | None
    cancel_requested_at: str | None
    checkpoint: TaskCheckpoint | None
    error_code: str | None
    error_message: str | None
    request_id: str | None
    created_by: int | None


class TaskList(_Model):
    tasks: list[TaskItem]
    total: int


class TaskDetail(TaskItem):
    params: dict[str, Any]
    result: dict[str, Any] | None
    idem_key: str | None


class TaskEvent(_Model):
    seq: int
    ts: str
    level: TaskEventLevel
    event: str
    detail: dict[str, Any] | None


class TaskEventsPage(_Model):
    task_id: str
    after_seq: int
    events: list[TaskEvent]
    last_seq: int


class CancelResult(_Model):
    task_id: str
    cancel_requested_at: str
    destructive: bool


# --------------------------------------------------------------------------- A4 配置


class ConfigItem(_Model):
    key: str
    current: str | int | bool | None
    override: str | int | bool | None
    editable: bool
    requires_restart: bool
    source: Literal["env", "override", "default"]


class ConfigSnapshot(_Model):
    items: list[ConfigItem]
    masked: dict[str, str]
    override_path: str
    override_exists: bool
    config_write_enabled: bool


class ConfigChange(_Model):
    id: int
    key: str
    current_value: str | None
    requested_value: str
    reason: str | None
    requested_by: int | None
    requested_at: str
    applied_at: str | None
    applied_by: int | None
    status: ConfigRequestStatus
    applied_note: str | None
    request_id: str | None


class ConfigChanges(_Model):
    changes: list[ConfigChange]
    total: int


class ConfigRequestCreate(_Model):
    key: str
    requested_value: str
    reason: str


class ConfigRequestRef(_Model):
    id: int
    key: str
    status: ConfigRequestStatus
    requested_at: str


class ConfigAppliedRequest(_Model):
    applied_note: str


class ConfigAppliedResult(_Model):
    id: int
    status: ConfigRequestStatus
    applied_at: str
    override_written: bool


class ConfigWriteRequest(_Model):
    values: dict[str, str | int | bool]


class ConfigWriteResult(_Model):
    written: list[str]
    override_path: str


class CacheClearResult(_Model):
    cleared: int
    scope: str


# --------------------------------------------------------------------------- A5 异常


class ErrorItem(_Model):
    id: int
    ts: str
    request_id: str
    code: str
    http_status: int
    query_type: str | None
    elapsed_ms: float | None
    reliability: str | None
    degraded: bool
    kind: ErrorKind


class ErrorList(_Model):
    items: list[ErrorItem]
    total: int


class ErrorDetail(_Model):
    request_id: str
    ts: str
    code: str
    http_status: int
    query_type: str | None
    elapsed_ms: float | None
    stages: dict[str, float]
    sources: dict[str, int]
    reliability: str | None
    degraded: bool
    degraded_reason: str | None
    error_type: str | None
    kind: ErrorKind


class ErrorFilter(_Model):
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    code: str | None = None
    http_status: int | None = None
    query_type: str | None = None
    request_id: str | None = None
    limit: int | None = None
    offset: int | None = None


# --------------------------------------------------------------------------- A6 能力 / 版本 / 用户 / 令牌


class CapabilityIntent(_Model):
    value: str
    label: str


class CapabilityRelation(_Model):
    name: str
    label: str
    available: bool
    gap_note: str | None


class Capabilities(_Model):
    intents: list[CapabilityIntent]
    relations: list[CapabilityRelation]
    switches: dict[str, bool]
    gaps: list[str]


class PromptInfo(_Model):
    name: str
    sha256: str
    length: int


class PromptsInfo(_Model):
    prompts: list[PromptInfo]


class EvalRunRequest(_Model):
    suite: str
    limit: int | None = None


class EvalReport(_Model):
    file: str
    created_at: str
    size_bytes: int


class EvalReports(_Model):
    reports: list[EvalReport]


class UserItem(_Model):
    id: int
    username: str
    display_name: str
    role: AdminRole
    is_active: bool
    must_change_password: bool
    last_login_at: str | None
    created_at: str


class UserList(_Model):
    users: list[UserItem]
    total: int


class UserCreateRequest(_Model):
    username: str
    display_name: str
    role: AdminRole
    password: str


class UserUpdateRequest(_Model):
    role: AdminRole | None = None
    is_active: bool | None = None


class ResetPasswordResult(_Model):
    user_id: int
    must_change_password: bool


class TokenItem(_Model):
    id: int
    name: str
    scope: str
    created_at: str
    expires_at: str | None
    revoked_at: str | None
    last_used_at: str | None
    created_by: str | None


class TokenList(_Model):
    tokens: list[TokenItem]
    total: int


class TokenCreateRequest(_Model):
    name: str
    scope: str
    expires_at: str | None = None


class TokenCreateResult(_Model):
    id: int
    name: str
    token: str
