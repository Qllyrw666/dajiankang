/**
 * 管理后台（运维控制台）契约类型 —— **唯一类型真源**。
 *
 * 与后端 `contexts/ops_console/interfaces/schemas.py`（Pydantic DTO）逐字段对应：
 * 字段名一律 snake_case（与数据库列名同名，不做 camelCase 转换）。
 * A1 起由 `tests/unit/test_admin_frontend_contract.py` 把本文件的字段名与枚举
 * 与后端契约**逐项锁死**；改动这里必须同步改后端 DTO，反之亦然。
 *
 * 分层（D5）：
 * - `admin.ts`      真实请求（axios）+ `USE_MOCK` 动态 import 分支；
 * - `adminMock.ts`  与 `admin.ts` **逐函数同签名**的内存实现（含状态机）；
 * - `adminFixtures.ts` normal / empty / error / edge 四套假数据，`satisfies` 绑类型。
 *
 * 约束：禁止随机数据；禁止真实个人信息（账号一律用「演示/示例」前缀）。
 */
import type { ApiErrorCode } from './types'

/* ---------------------------------------------------------------- 枚举 */

/** 账号角色（员工端三值） */
export type AdminRole = 'admin' | 'maintainer' | 'employee'

/** 身份来源 */
export type AuthMethod = 'cookie' | 'bearer' | 'anonymous'

/** 任务状态机：queued → running → succeeded/failed/canceled/interrupted */
export type TaskStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'canceled'
  | 'interrupted'

/** 双车道：ingest 1 worker / job 1 worker */
export type TaskLane = 'ingest' | 'job'

/** 任务类型（maintainer 仅允许 graph_check / eval_offline） */
export type TaskType = 'ingest' | 'reindex' | 'eval_offline' | 'graph_check'

/** 任务检查点（cancel 在检查点生效；进入 inserting 之后取消返回 409） */
export type TaskCheckpoint = 'parsed' | 'embedded' | 'inserting' | 'manifest'

/** 错误流水类别（仅 5xx / 504 / 429 / degraded / 未捕获异常） */
export type ErrorKind = 'server_error' | 'timeout' | 'rate_limited' | 'degraded' | 'unhandled'

/** 依赖健康口径（与 `/api/v1/health` 一致） */
export type HealthStatus = 'ok' | 'degraded' | 'unavailable'

/** 配置申请状态（首期无审批状态机） */
export type ConfigRequestStatus = 'requested' | 'applied'

/** 入库模式：预检 parse_only / 高成本 dry_run / 正式 ingest */
export type IngestMode = 'parse_only' | 'dry_run' | 'ingest'

/** 事件级别 */
export type TaskEventLevel = 'info' | 'warn' | 'error'

/** 指标时间窗 */
export type MetricsRange = '24h' | '7d' | '30d'

/** 健康历史时间窗 */
export type HealthWindow = '24h' | '7d'

/* ---------------------------------------------------------------- A1 鉴权 */

export interface LoginRequest {
  username: string
  password: string
}

export interface MeResponse {
  username: string
  display_name: string
  role: AdminRole
  permissions: string[]
  must_change_password: boolean
}

export interface PasswordChangeRequest {
  current_password: string
  new_password: string
}

/* ---------------------------------------------------------------- A2 只读观测 */

/** 维护态：入库 / 重建期间 POST /api/v1/ask 返回 503 + Retry-After */
export interface MaintenanceState {
  active: boolean
  task_id: string | null
  since: string | null
}

export interface OverviewResponse {
  maintenance: MaintenanceState
  health: HealthStatus
  dependencies: Record<string, boolean>
  ask_count_24h: number
  error_count_24h: number
  degraded_count_24h: number
  p95_ms_24h: number | null
  active_tasks: number
}

export interface DependencyItem {
  name: string
  required: boolean
  available: boolean
  note: string
}

export interface WarmupState {
  enabled: boolean
  done: boolean
  report: Record<string, number | boolean | string> | null
}

export interface RuntimeInfo {
  app_name: string
  app_env: string
  app_version: string
  python_version: string
  pid: number
  process_start_at: string
  uptime_seconds: number
  dependency_matrix: DependencyItem[]
  warmup: WarmupState
  documents_root: string
  milvus_collection: string
  kb_version: string
}

export interface HealthCurrent {
  ts: string
  status: HealthStatus
  kg: boolean
  documents: boolean
  cache: boolean
  latency_ms: number | null
}

export interface HealthHistory {
  window: HealthWindow
  samples: HealthCurrent[]
}

export interface HealthProbeResult {
  cached: boolean
  cooldown_seconds: number
  result: HealthCurrent
}

export interface MetricsHour {
  hour: string
  ask_count: number
  ok_count: number
  error_count: number
  degraded_count: number
  p50_ms: number | null
  p95_ms: number | null
  cache_hit_count: number
  reliability: Record<string, number>
  sources: Record<string, number>
}

/** 口径（互斥）：ok_count + degraded_count + error_count = ask_count */
export interface MetricsSummary {
  range: MetricsRange
  hours: MetricsHour[]
  ask_count: number
  error_rate: number
  degraded_rate: number
  cache_hit_rate: number
  p50_ms: number | null
  p95_ms: number | null
}

export interface VersionsInfo {
  app_version: string
  pipeline_version: string
  kb_version: string
  manifest_version: number
  embedding_model: string
  collection: string
  chunk_size: number
  chunk_overlap: number
  ops_schema_version: number
}

/* ---------------------------------------------------------------- A3 知识与资料 */

export interface GraphRelation {
  name: string
  label: string
  available: boolean
  gap_note: string | null
}

export interface GraphSchema {
  node_labels: string[]
  relations: GraphRelation[]
}

export interface GraphPreviewRow {
  subject: string
  relation: string
  object: string
}

export interface GraphPreview {
  query_type: string
  subject: string
  rows: GraphPreviewRow[]
  truncated: boolean
}

export interface GraphSample {
  intent: string
  question: string
  rows: GraphPreviewRow[]
}

export interface DocumentItem {
  /** doc_id = sha256 前 12 位 */
  doc_id: string
  file: string
  sha256: string
  size_bytes: number
  pages: number
  chunks: number
  has_text: boolean
  in_manifest: boolean
  in_store: boolean
  consistent: boolean
  archived_candidate: boolean
}

export interface DocumentsList {
  documents: DocumentItem[]
  manifest_document_count: number
  store_document_count: number
  store_chunk_count: number
  consistent: boolean
  archived_candidates: string[]
}

export interface DocumentRegisterRequest {
  path: string
}

export interface DocumentRegisterResult {
  doc_id: string
  file: string
  sha256: string
  size_bytes: number
  duplicate: boolean
  duplicate_of: string | null
}

export interface PreflightRequest {
  doc_ids: string[]
  /**
   * 声明**将要执行**的模式（默认 `ingest`）：预检本身固定以 `parse_only` 执行
   * （不加载 BGE-M3、不碰 Milvus），但 `confirm_token` 必须绑定 `doc_ids + mode`，
   * 否则「预检用 parse_only、入库用 ingest」会导致 token 校验失败。
   */
  mode?: IngestMode
}

export interface PreflightResult {
  confirm_token: string
  expires_at: string
  mode: IngestMode
  doc_ids: string[]
  document_count: number
  chunk_count: number
  duplicates: string[]
  empty_text: string[]
  estimated_seconds: number
  /** dry_run 为高成本（要全量向量化） */
  high_cost: boolean
}

export interface IngestRequest {
  doc_ids: string[]
  mode: IngestMode
  confirm_token: string
}

export interface TaskRef {
  task_id: string
  status: TaskStatus
  /** 幂等命中（5 分钟窗口内同 type+params） */
  deduped: boolean
}

export interface ChunkItem {
  chunk_id: number
  page: number
  content: string
}

export interface ChunksPage {
  doc_id: string
  chunks: ChunkItem[]
  limit: number
  total: number
}

export interface ArchiveCandidatesResult {
  registered: string[]
  note: string
}

export interface TaskItem {
  id: string
  type: TaskType
  lane: TaskLane
  status: TaskStatus
  progress: number
  created_at: string
  started_at: string | null
  finished_at: string | null
  cancel_requested_at: string | null
  checkpoint: TaskCheckpoint | null
  error_code: string | null
  error_message: string | null
  request_id: string | null
  created_by: number | null
}

export interface TaskList {
  tasks: TaskItem[]
  total: number
}

export interface TaskDetail extends TaskItem {
  params: Record<string, unknown>
  result: Record<string, unknown> | null
  idem_key: string | null
}

export interface TaskEvent {
  seq: number
  ts: string
  level: TaskEventLevel
  event: string
  detail: Record<string, unknown> | null
}

export interface TaskEventsPage {
  task_id: string
  after_seq: number
  events: TaskEvent[]
  last_seq: number
}

export interface CancelResult {
  task_id: string
  cancel_requested_at: string
  /** 进入破坏性阶段（inserting / manifest）时后端返回 409，不产生本结构 */
  destructive: boolean
}

/* ---------------------------------------------------------------- A4 配置 */

export interface ConfigItem {
  key: string
  current: string | number | boolean | null
  override: string | number | boolean | null
  editable: boolean
  requires_restart: boolean
  source: 'env' | 'override' | 'default'
}

export interface ConfigSnapshot {
  items: ConfigItem[]
  /** 密钥一律 masked，不回显明文 */
  masked: Record<string, string>
  override_path: string
  override_exists: boolean
  config_write_enabled: boolean
}

export interface ConfigChange {
  id: number
  key: string
  current_value: string | null
  requested_value: string
  reason: string | null
  requested_by: number | null
  requested_at: string
  applied_at: string | null
  applied_by: number | null
  status: ConfigRequestStatus
  applied_note: string | null
  request_id: string | null
}

export interface ConfigChanges {
  changes: ConfigChange[]
  total: number
}

export interface ConfigRequestCreate {
  key: string
  requested_value: string
  reason: string
}

export interface ConfigRequestRef {
  id: number
  key: string
  status: ConfigRequestStatus
  requested_at: string
}

export interface ConfigAppliedRequest {
  applied_note: string
}

export interface ConfigAppliedResult {
  id: number
  status: ConfigRequestStatus
  applied_at: string
  /** 未回填 applied_at 时不得生成 runtime/config_override.json */
  override_written: boolean
}

export interface ConfigWriteRequest {
  values: Record<string, string | number | boolean>
}

export interface ConfigWriteResult {
  written: string[]
  override_path: string
}

export interface CacheClearResult {
  cleared: number
  scope: string
}

/* ---------------------------------------------------------------- A5 异常 */

export interface ErrorItem {
  id: number
  ts: string
  request_id: string
  code: ApiErrorCode
  http_status: number
  query_type: string | null
  elapsed_ms: number | null
  reliability: string | null
  degraded: boolean
  kind: ErrorKind
}

export interface ErrorList {
  items: ErrorItem[]
  total: number
}

export interface ErrorDetail {
  request_id: string
  ts: string
  code: ApiErrorCode
  http_status: number
  query_type: string | null
  elapsed_ms: number | null
  stages: Record<string, number>
  sources: Record<string, number>
  reliability: string | null
  degraded: boolean
  degraded_reason: string | null
  /** 仅异常类型名，无堆栈、无 message */
  error_type: string | null
  kind: ErrorKind
}

export interface ErrorFilter {
  from?: string
  to?: string
  code?: string
  http_status?: number
  query_type?: string
  request_id?: string
  limit?: number
  /** 分页偏移（后端 `errors_list` 的 Query 参数，按时间倒序） */
  offset?: number
}

/* ---------------------------------------------------------------- A6 能力/用户/令牌 */

export interface CapabilityIntent {
  value: string
  label: string
}

export interface CapabilityRelation {
  name: string
  label: string
  available: boolean
  gap_note: string | null
}

export interface Capabilities {
  intents: CapabilityIntent[]
  relations: CapabilityRelation[]
  switches: Record<string, boolean>
  gaps: string[]
}

export interface PromptInfo {
  name: string
  sha256: string
  length: number
}

export interface PromptsInfo {
  prompts: PromptInfo[]
}

export interface EvalRunRequest {
  suite: string
  limit?: number
}

export interface EvalReport {
  file: string
  created_at: string
  size_bytes: number
}

export interface EvalReports {
  reports: EvalReport[]
}

export interface UserItem {
  id: number
  username: string
  display_name: string
  role: AdminRole
  is_active: boolean
  must_change_password: boolean
  last_login_at: string | null
  created_at: string
}

export interface UserList {
  users: UserItem[]
  total: number
}

export interface UserCreateRequest {
  username: string
  display_name: string
  role: AdminRole
  password: string
}

export interface UserUpdateRequest {
  role?: AdminRole
  is_active?: boolean
}

export interface ResetPasswordResult {
  user_id: number
  must_change_password: boolean
}

export interface TokenItem {
  id: number
  name: string
  scope: string
  created_at: string
  expires_at: string | null
  revoked_at: string | null
  last_used_at: string | null
  created_by: string | null
}

export interface TokenList {
  tokens: TokenItem[]
  total: number
}

export interface TokenCreateRequest {
  name: string
  scope: string
  expires_at?: string | null
}

export interface TokenCreateResult {
  id: number
  name: string
  /** 明文仅创建响应返回一次，库内只存 sha256 */
  token: string
}

/* ---------------------------------------------------------------- adminMock 契约 */

/** 假数据套件名：normal / empty / error / edge */
export type AdminFixtureName = 'normal' | 'empty' | 'error' | 'edge'

/** 一套完整的假数据（adminFixtures 用 `satisfies` 绑定本接口） */
export interface AdminFixtures {
  me: MeResponse
  overview: OverviewResponse
  runtime: RuntimeInfo
  healthCurrent: HealthCurrent
  healthHistory: HealthHistory
  metrics: MetricsSummary
  versions: VersionsInfo
  graphSchema: GraphSchema
  graphPreview: GraphPreview
  graphSample: GraphSample
  documents: DocumentsList
  chunks: ChunksPage
  tasks: TaskList
  taskDetail: TaskDetail
  taskEvents: TaskEvent[]
  config: ConfigSnapshot
  configChanges: ConfigChanges
  errors: ErrorList
  errorDetail: ErrorDetail
  capabilities: Capabilities
  prompts: PromptsInfo
  evalReports: EvalReports
  users: UserList
  tokens: TokenList
}

/**
 * adminMock 契约：USE_MOCK 时的本地实现必须覆盖本接口（A1~A6 **按需**扩充）。
 *
 * 目前只锁 3 个写接口：写接口的 mock 最容易与真实实现漂移（参数可空性、返回结构），
 * 读接口由「两文件导出函数集合一致 + 真实模式联调」兜底，不再逐条扩。
 * 函数签名与 `adminMock.ts` 实现的一致性由该文件末尾的 `satisfies` 在编译期校验。
 */
export interface AdminMockContract {
  overview: OverviewResponse
  ingestDocuments: (payload: IngestRequest) => Promise<TaskRef>
  createConfigRequest: (payload: ConfigRequestCreate) => Promise<ConfigRequestRef>
  createToken: (payload: TokenCreateRequest) => Promise<TokenCreateResult>
}
