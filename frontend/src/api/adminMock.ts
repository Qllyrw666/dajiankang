/**
 * 管理后台 Mock 实现（D5）—— 与 `admin.ts` **逐函数同签名**。
 *
 * 内存状态机（不是纯静态返回）：
 * - `confirm_token`：预检签发，绑定 `doc_ids + mode`，10 分钟有效，**一次性**（重放 → 409）；
 * - 任务：queued → running → succeeded/failed/canceled/interrupted，事件表只追加，
 *   `getTaskEvents(after_seq)` 增量返回；
 * - 取消：只写 `cancel_requested_at`；进入破坏性阶段（inserting / manifest）→ **409**；
 * - 幂等：同 `type + canonical(params)` 在 5 分钟窗口内返回既有任务并标 `deduped`；
 * - 配置：申请（requested）→ 回填（applied）才写覆盖层；未回填**不得**生成 override；
 * - 健康探测：10s 冷却（冷却期内返回上次结果并标 `cached=true`）+ 单飞。
 *
 * 约束：禁止随机数据（时钟是固定起点 + 递增秒，id 是递增序号）；
 * 禁止真实个人信息；令牌明文是**占位串**，仅用于演示「只返回一次」。
 */
import { ADMIN_FIXTURES } from './adminFixtures'
import { ApiError } from './client'
import { findAccount, permissionsOf } from '@/config/demoAccounts'
import type {
  AdminFixtureName,
  AdminFixtures,
  AdminMockContract,
  ArchiveCandidatesResult,
  CacheClearResult,
  CancelResult,
  Capabilities,
  ChunksPage,
  ConfigAppliedRequest,
  ConfigAppliedResult,
  ConfigChange,
  ConfigChanges,
  ConfigItem,
  ConfigRequestCreate,
  ConfigRequestRef,
  ConfigSnapshot,
  ConfigWriteRequest,
  ConfigWriteResult,
  DocumentItem,
  DocumentRegisterRequest,
  DocumentRegisterResult,
  DocumentsList,
  ErrorDetail,
  ErrorFilter,
  ErrorList,
  EvalReports,
  EvalRunRequest,
  GraphPreview,
  GraphSample,
  GraphSchema,
  HealthCurrent,
  HealthHistory,
  HealthProbeResult,
  HealthWindow,
  IngestMode,
  IngestRequest,
  LoginRequest,
  MeResponse,
  MetricsRange,
  MetricsSummary,
  OverviewResponse,
  PasswordChangeRequest,
  PreflightRequest,
  PreflightResult,
  PromptsInfo,
  ResetPasswordResult,
  RuntimeInfo,
  TaskCheckpoint,
  TaskDetail,
  TaskEvent,
  TaskEventsPage,
  TaskItem,
  TaskList,
  TaskRef,
  TokenCreateRequest,
  TokenCreateResult,
  TokenItem,
  TokenList,
  UserCreateRequest,
  UserItem,
  UserList,
  UserUpdateRequest,
  VersionsInfo,
} from './adminTypes'

/** 可写配置白名单（仅 5 个 key） */
const CONFIG_WHITELIST = [
  'retrieval_top_k',
  'retrieval_budget_seconds',
  'enable_subgraph',
  'enable_doc_multi_query',
  'warmup_on_startup',
] as const

/** 进入破坏性阶段后 cancel 返回 409 */
const DESTRUCTIVE_CHECKPOINTS: TaskCheckpoint[] = ['inserting', 'manifest']

const CONFIRM_TTL_MS = 600_000
const IDEM_WINDOW_MS = 300_000
const PROBE_COOLDOWN_MS = 10_000
const MAX_DOC_BYTES = 50 * 1024 * 1024
/** 固定时钟起点：保证 mock 完全确定性（禁止随机数据） */
const MOCK_EPOCH_MS = Date.parse('2026-12-05T14:00:00.000Z')

interface ConfirmToken {
  docIds: string[]
  mode: IngestMode
  expiresAtMs: number
  used: boolean
}

interface MockState {
  fixture: AdminFixtureName
  data: AdminFixtures
  ticks: number
  seq: number
  session: string | null
  failedLogins: Record<string, number>
  tasks: TaskDetail[]
  events: Record<string, TaskEvent[]>
  confirmTokens: Record<string, ConfirmToken>
  configItems: ConfigItem[]
  configChanges: ConfigChange[]
  overrideExists: boolean
  configWriteEnabled: boolean
  users: UserItem[]
  apiTokens: TokenItem[]
  documents: DocumentItem[]
  probeLast: { result: HealthCurrent; atMs: number } | null
  probeInFlight: Promise<HealthCurrent> | null
}

function createState(fixture: AdminFixtureName): MockState {
  const data = structuredClone(ADMIN_FIXTURES[fixture])
  return {
    fixture,
    data,
    ticks: 0,
    seq: 0,
    // A1：会话必须由 login() 建立（与真实后端一致：未登录即匿名）
    session: null,
    failedLogins: {},
    tasks: [structuredClone(data.taskDetail)],
    events: { [data.taskDetail.id]: structuredClone(data.taskEvents) },
    confirmTokens: {},
    configItems: structuredClone(data.config.items),
    configChanges: structuredClone(data.configChanges.changes),
    overrideExists: data.config.override_exists,
    configWriteEnabled: data.config.config_write_enabled,
    users: structuredClone(data.users.users),
    apiTokens: structuredClone(data.tokens.tokens),
    documents: structuredClone(data.documents.documents),
    probeLast: null,
    probeInFlight: null,
  }
}

let state: MockState = createState('normal')

/* ---------------------------------------------------------------- 工具 */

function nowMs(): number {
  state.ticks += 1
  return MOCK_EPOCH_MS + state.ticks * 1000
}

function iso(ms: number): string {
  return new Date(ms).toISOString()
}

function nextId(prefix: string): string {
  state.seq += 1
  return `${prefix}-${String(state.seq).padStart(4, '0')}`
}

/** 占位摘要：确定性、**非**真实 sha256，仅用于 mock 造 doc_id / token */
function placeholderHex(input: string, length: number): string {
  let out = ''
  let seed = 0x811c9dc5
  for (let round = 0; out.length < length; round += 1) {
    for (let i = 0; i < input.length; i += 1) {
      seed ^= input.charCodeAt(i) + round * 31
      seed = Math.imul(seed, 0x01000193) >>> 0
    }
    out += seed.toString(16).padStart(8, '0')
  }
  return out.slice(0, length)
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    )
    return `{${entries.map(([k, v]) => `${k}:${canonical(v)}`).join(',')}}`
  }
  return JSON.stringify(value ?? null)
}

function fail(code: 'INVALID_REQUEST' | 'UNAUTHORIZED' | 'FORBIDDEN' | 'NOT_FOUND' | 'CONFLICT', message: string, status: number): never {
  throw new ApiError(code, message, 'mock-request-id', status)
}

function toItem(task: TaskDetail): TaskItem {
  const { params: _params, result: _result, idem_key: _idem, ...item } = task
  return item
}

function appendEvent(taskId: string, level: TaskEvent['level'], event: string, detail: Record<string, unknown> | null): void {
  const list = state.events[taskId] ?? []
  const seq = list.length === 0 ? 1 : list[list.length - 1].seq + 1
  list.push({ seq, ts: iso(nowMs()), level, event, detail })
  state.events[taskId] = list
}

function createTask(type: TaskDetail['type'], lane: TaskDetail['lane'], params: Record<string, unknown>): TaskRef {
  const idemKey = placeholderHex(`${type}:${canonical(params)}`, 32)
  const now = nowMs()
  const hit = state.tasks.find(
    (task) => task.idem_key === idemKey && Date.parse(task.created_at) + IDEM_WINDOW_MS > now,
  )
  if (hit) {
    return { task_id: hit.id, status: hit.status, deduped: true }
  }
  const id = nextId('task')
  const created: TaskDetail = {
    id,
    type,
    lane,
    status: 'queued',
    progress: 0,
    created_at: iso(now),
    started_at: null,
    finished_at: null,
    cancel_requested_at: null,
    checkpoint: null,
    error_code: null,
    error_message: null,
    request_id: `req-mock-${id}`,
    created_by: 1,
    params,
    result: null,
    idem_key: idemKey,
  }
  state.tasks.unshift(created)
  state.events[id] = []
  appendEvent(id, 'info', 'queued', null)
  return { task_id: id, status: 'queued', deduped: false }
}

function requireTask(taskId: string): TaskDetail {
  const task = state.tasks.find((item) => item.id === taskId)
  if (!task) fail('NOT_FOUND', '任务不存在。', 404)
  return task
}

/* ---------------------------------------------------------------- Mock 控制 */

export function setAdminFixture(name: AdminFixtureName): void {
  state = createState(name)
}

export function resetAdminMock(): void {
  state = createState(state.fixture)
}

/* ---------------------------------------------------------------- A1 鉴权 */

/** 账号 → `/me` 形状（权限一律由角色推导，不读假数据里的 me.permissions）。 */
function toMe(user: UserItem): MeResponse {
  return {
    username: user.username,
    display_name: user.display_name,
    role: user.role,
    permissions: permissionsOf(user.role),
    must_change_password: user.must_change_password,
  }
}

export async function login(payload: LoginRequest): Promise<MeResponse> {
  // demo-empty 属于 empty 套件：登录即切套件，避免「用空账号登录却看到 normal 的数据」
  if (state.fixture !== 'empty' && ADMIN_FIXTURES.empty.me.username === payload.username) {
    state = createState('empty')
  }

  let user = state.users.find((item) => item.username === payload.username)
  if (!user && state.fixture === 'empty' && state.data.me.username === payload.username) {
    // empty 套件的用户列表故意为空（空态演示），这里用该套件的 me 合成登录身份
    const me = state.data.me
    user = {
      id: 0,
      username: me.username,
      display_name: me.display_name,
      role: me.role,
      is_active: true,
      must_change_password: me.must_change_password,
      last_login_at: null,
      created_at: '2026-12-01T00:00:00.000Z',
    }
    state.users.push(user)
  }

  const unified = '登录失败：账号或密码错误。'
  if (!user || !user.is_active) fail('UNAUTHORIZED', unified, 401)
  if ((state.failedLogins[payload.username] ?? 0) >= 5) {
    fail('UNAUTHORIZED', '登录失败次数过多，请 15 分钟后再试。', 401)
  }
  const account = findAccount(payload.username, payload.password)
  if (!account || account.role !== user.role) {
    state.failedLogins[payload.username] = (state.failedLogins[payload.username] ?? 0) + 1
    fail('UNAUTHORIZED', unified, 401)
  }
  delete state.failedLogins[payload.username]
  state.session = user.username
  return toMe(user)
}

export async function logout(): Promise<void> {
  state.session = null
}

export async function getMe(): Promise<MeResponse> {
  if (state.session === null) fail('UNAUTHORIZED', '登录状态已失效，请重新登录后重试。', 401)
  const user = state.users.find((item) => item.username === state.session)
  if (!user) fail('UNAUTHORIZED', '登录状态已失效，请重新登录后重试。', 401)
  return toMe(user)
}

export async function changePassword(payload: PasswordChangeRequest): Promise<void> {
  const user = state.users.find((item) => item.username === state.session)
  if (!user) fail('UNAUTHORIZED', '登录状态已失效，请重新登录后重试。', 401)
  const account = findAccount(user.username, payload.current_password)
  if (!account) fail('INVALID_REQUEST', '当前密码不正确。', 400)
  const value = payload.new_password
  if (
    value.length < 10 ||
    !/[A-Za-z]/.test(value) ||
    !/\d/.test(value) ||
    value.toLowerCase().includes(user.username.toLowerCase())
  ) {
    fail('INVALID_REQUEST', '新密码至少 10 位，需含字母与数字，且不得包含用户名。', 400)
  }
  account.password = value
  user.must_change_password = false
}

/* ---------------------------------------------------------------- A2 只读观测 */

export async function getOverview(): Promise<OverviewResponse> {
  const running = state.tasks.find((task) => task.lane === 'ingest' && task.status === 'running')
  return {
    ...state.data.overview,
    maintenance: {
      active: running !== undefined,
      task_id: running ? running.id : null,
      since: running ? running.started_at : null,
    },
    active_tasks: state.tasks.filter((task) => task.status === 'queued' || task.status === 'running').length,
  }
}

export async function getRuntimeInfo(): Promise<RuntimeInfo> {
  return structuredClone(state.data.runtime)
}

export async function getHealthCurrent(): Promise<HealthCurrent> {
  return structuredClone(state.data.healthCurrent)
}

export async function getHealthHistory(window: HealthWindow): Promise<HealthHistory> {
  return { window, samples: structuredClone(state.data.healthHistory.samples) }
}

export async function probeHealth(): Promise<HealthProbeResult> {
  const now = nowMs()
  if (state.probeLast && now - state.probeLast.atMs < PROBE_COOLDOWN_MS) {
    const remaining = PROBE_COOLDOWN_MS - (now - state.probeLast.atMs)
    return {
      cached: true,
      cooldown_seconds: Math.ceil(remaining / 1000),
      result: structuredClone(state.probeLast.result),
    }
  }
  if (state.probeInFlight) {
    const shared = await state.probeInFlight
    return { cached: false, cooldown_seconds: 0, result: structuredClone(shared) }
  }
  const running = Promise.resolve(structuredClone(state.data.healthCurrent))
  state.probeInFlight = running
  const result = await running
  state.probeInFlight = null
  state.probeLast = { result, atMs: nowMs() }
  return { cached: false, cooldown_seconds: PROBE_COOLDOWN_MS / 1000, result: structuredClone(result) }
}

export async function getMetricsSummary(range: MetricsRange): Promise<MetricsSummary> {
  const base = structuredClone(state.data.metrics)
  const hours = base.hours
  const askCount = hours.reduce((sum, hour) => sum + hour.ask_count, 0)
  const errorCount = hours.reduce((sum, hour) => sum + hour.error_count, 0)
  const degradedCount = hours.reduce((sum, hour) => sum + hour.degraded_count, 0)
  const cacheHit = hours.reduce((sum, hour) => sum + hour.cache_hit_count, 0)
  return {
    ...base,
    range,
    ask_count: askCount,
    error_rate: askCount === 0 ? 0 : errorCount / askCount,
    degraded_rate: askCount === 0 ? 0 : degradedCount / askCount,
    cache_hit_rate: askCount === 0 ? 0 : cacheHit / askCount,
  }
}

export async function getVersions(): Promise<VersionsInfo> {
  return structuredClone(state.data.versions)
}

/* ---------------------------------------------------------------- A3 知识与资料 */

export async function getGraphSchema(): Promise<GraphSchema> {
  return structuredClone(state.data.graphSchema)
}

export async function getGraphCatalog(): Promise<GraphSchema> {
  // 与 schema 同源（后端两个端点都返回 knowledge.schema()）
  return structuredClone(state.data.graphSchema)
}

export async function checkGraphCatalog(): Promise<TaskRef> {
  return createTask('graph_check', 'job', { scope: 'catalog' })
}

export async function getGraphPreview(queryType: string, subject: string): Promise<GraphPreview> {
  const base = structuredClone(state.data.graphPreview)
  return { ...base, query_type: queryType || base.query_type, subject: subject || base.subject }
}

export async function getGraphSample(intent: string): Promise<GraphSample> {
  const base = structuredClone(state.data.graphSample)
  return { ...base, intent: intent || base.intent }
}

export async function getDocuments(): Promise<DocumentsList> {
  const documents = structuredClone(state.documents)
  return {
    documents,
    manifest_document_count: state.data.documents.manifest_document_count,
    store_document_count: documents.filter((doc) => doc.in_store).length,
    store_chunk_count: documents.reduce((sum, doc) => sum + doc.chunks, 0),
    consistent: documents.every((doc) => doc.consistent),
    archived_candidates: documents.filter((doc) => doc.archived_candidate).map((doc) => doc.doc_id),
  }
}

export async function registerDocument(payload: DocumentRegisterRequest): Promise<DocumentRegisterResult> {
  const root = state.data.runtime.documents_root
  const path = payload.path.trim()
  if (path === '' || path.includes('..') || !path.toLowerCase().endsWith('.pdf')) {
    fail('INVALID_REQUEST', '仅支持 documents_root 下的 .pdf 相对路径，不得包含 .. 。', 400)
  }
  const normalized = path.replace(/\\/g, '/')
  if (normalized.startsWith('/') || /^[A-Za-z]:/.test(normalized)) {
    fail('INVALID_REQUEST', '不得使用绝对路径，请传相对 documents_root 的路径。', 400)
  }
  if (root === '') fail('INVALID_REQUEST', 'documents_root 未配置。', 400)
  const file = normalized.split('/').pop() ?? normalized
  const sha256 = placeholderHex(normalized, 64)
  const docId = sha256.slice(0, 12)
  const existing = state.documents.find((doc) => doc.file === file)
  if (existing) {
    return {
      doc_id: existing.doc_id,
      file: existing.file,
      sha256: existing.sha256,
      size_bytes: existing.size_bytes,
      duplicate: true,
      duplicate_of: existing.doc_id,
    }
  }
  const item: DocumentItem = {
    doc_id: docId,
    file,
    sha256,
    size_bytes: 1_048_576,
    pages: 8,
    chunks: 0,
    has_text: true,
    in_manifest: false,
    in_store: false,
    consistent: false,
    archived_candidate: false,
  }
  if (item.size_bytes > MAX_DOC_BYTES) fail('INVALID_REQUEST', '单个文件不得超过 50MB。', 400)
  state.documents.push(item)
  return {
    doc_id: item.doc_id,
    file: item.file,
    sha256: item.sha256,
    size_bytes: item.size_bytes,
    duplicate: false,
    duplicate_of: null,
  }
}

export async function preflightDocuments(payload: PreflightRequest): Promise<PreflightResult> {
  const mode: IngestMode = payload.mode ?? 'ingest'
  if (payload.doc_ids.length === 0) fail('INVALID_REQUEST', 'doc_ids 不能为空。', 400)
  const docs = payload.doc_ids.map((docId) => {
    const doc = state.documents.find((item) => item.doc_id === docId)
    if (!doc) fail('NOT_FOUND', `文档不存在：${docId}`, 404)
    return doc
  })
  const token = nextId('ct')
  const expiresAtMs = nowMs() + CONFIRM_TTL_MS
  state.confirmTokens[token] = { docIds: [...payload.doc_ids], mode, expiresAtMs, used: false }
  const chunkCount = docs.reduce((sum, doc) => sum + doc.chunks, 0)
  return {
    confirm_token: token,
    expires_at: iso(expiresAtMs),
    mode: 'parse_only',
    doc_ids: [...payload.doc_ids],
    document_count: docs.length,
    chunk_count: chunkCount,
    duplicates: docs.filter((doc) => doc.in_store).map((doc) => doc.doc_id),
    empty_text: docs.filter((doc) => !doc.has_text).map((doc) => doc.doc_id),
    estimated_seconds: Math.ceil(chunkCount * 0.8),
    high_cost: mode === 'dry_run',
  }
}

export async function ingestDocuments(payload: IngestRequest): Promise<TaskRef> {
  const record = state.confirmTokens[payload.confirm_token]
  if (!record) fail('INVALID_REQUEST', '缺少或无效的 confirm_token，请重新预检。', 400)
  if (record.used) fail('CONFLICT', 'confirm_token 已使用，请重新预检。', 409)
  if (record.expiresAtMs <= nowMs()) fail('CONFLICT', 'confirm_token 已过期，请重新预检。', 409)
  if (record.mode !== payload.mode || canonical(record.docIds) !== canonical(payload.doc_ids)) {
    fail('INVALID_REQUEST', 'confirm_token 与 doc_ids / mode 不匹配。', 400)
  }
  record.used = true
  const ref = createTask('ingest', 'ingest', { doc_ids: payload.doc_ids, mode: payload.mode })
  const task = requireTask(ref.task_id)
  task.status = 'running'
  task.started_at = iso(nowMs())
  task.checkpoint = 'parsed'
  appendEvent(task.id, 'info', 'started', { mode: payload.mode })
  appendEvent(task.id, 'info', 'checkpoint', { checkpoint: 'parsed' })
  return { task_id: task.id, status: task.status, deduped: ref.deduped }
}

export async function reindexDocuments(): Promise<TaskRef> {
  const ref = createTask('reindex', 'ingest', { scope: 'all' })
  const task = requireTask(ref.task_id)
  task.status = 'running'
  task.started_at = iso(nowMs())
  task.checkpoint = 'embedded'
  appendEvent(task.id, 'info', 'started', null)
  return { task_id: task.id, status: task.status, deduped: ref.deduped }
}

export async function getDocumentChunks(docId: string, limit = 20): Promise<ChunksPage> {
  const doc = state.documents.find((item) => item.doc_id === docId)
  if (!doc) fail('NOT_FOUND', `文档不存在：${docId}`, 404)
  const base = state.data.chunks.doc_id === docId ? state.data.chunks : { chunks: [], total: doc.chunks }
  return {
    doc_id: docId,
    chunks: structuredClone(base.chunks).slice(0, limit),
    limit,
    total: base.total,
  }
}

export async function registerArchiveCandidates(): Promise<ArchiveCandidatesResult> {
  const registered = state.documents.filter((doc) => doc.archived_candidate).map((doc) => doc.doc_id)
  return { registered, note: '只登记归档候选，不删除任何数据。' }
}

export async function getTasks(): Promise<TaskList> {
  return { tasks: state.tasks.map(toItem), total: state.tasks.length }
}

export async function getTask(taskId: string): Promise<TaskDetail> {
  return structuredClone(requireTask(taskId))
}

export async function getTaskEvents(taskId: string, afterSeq: number): Promise<TaskEventsPage> {
  requireTask(taskId)
  const list = state.events[taskId] ?? []
  const events = list.filter((event) => event.seq > afterSeq)
  const lastSeq = list.length === 0 ? 0 : list[list.length - 1].seq
  return { task_id: taskId, after_seq: afterSeq, events: structuredClone(events), last_seq: lastSeq }
}

export async function cancelTask(taskId: string): Promise<CancelResult> {
  const task = requireTask(taskId)
  if (task.checkpoint !== null && DESTRUCTIVE_CHECKPOINTS.includes(task.checkpoint)) {
    fail('CONFLICT', '任务已进入删除/写入阶段，无法取消。', 409)
  }
  if (task.cancel_requested_at === null) {
    task.cancel_requested_at = iso(nowMs())
    appendEvent(task.id, 'warn', 'cancel_requested', null)
  }
  return { task_id: task.id, cancel_requested_at: task.cancel_requested_at, destructive: false }
}

/* ---------------------------------------------------------------- A4 配置 */

export async function getConfig(): Promise<ConfigSnapshot> {
  return {
    items: structuredClone(state.configItems),
    masked: structuredClone(state.data.config.masked),
    override_path: state.data.config.override_path,
    override_exists: state.overrideExists,
    config_write_enabled: state.configWriteEnabled,
  }
}

export async function getConfigChanges(): Promise<ConfigChanges> {
  return { changes: structuredClone(state.configChanges), total: state.configChanges.length }
}

export async function createConfigRequest(payload: ConfigRequestCreate): Promise<ConfigRequestRef> {
  if (!(CONFIG_WHITELIST as readonly string[]).includes(payload.key)) {
    fail('INVALID_REQUEST', '该配置项不在可写白名单内。', 400)
  }
  if (payload.requested_value.trim() === '') fail('INVALID_REQUEST', '申请值不能为空。', 400)
  const current = state.configItems.find((item) => item.key === payload.key)
  const change: ConfigChange = {
    id: state.configChanges.length + 1,
    key: payload.key,
    current_value: current && current.current !== null ? String(current.current) : null,
    requested_value: payload.requested_value,
    reason: payload.reason,
    requested_by: 1,
    requested_at: iso(nowMs()),
    applied_at: null,
    applied_by: null,
    status: 'requested',
    applied_note: null,
    request_id: `req-mock-cfg-${state.configChanges.length + 1}`,
  }
  state.configChanges.unshift(change)
  return { id: change.id, key: change.key, status: change.status, requested_at: change.requested_at }
}

export async function applyConfigRequest(
  id: number,
  payload: ConfigAppliedRequest,
): Promise<ConfigAppliedResult> {
  const change = state.configChanges.find((item) => item.id === id)
  if (!change) fail('NOT_FOUND', '配置申请不存在。', 404)
  if (change.status === 'applied') fail('CONFLICT', '该申请已回填。', 409)
  const appliedAt = iso(nowMs())
  change.status = 'applied'
  change.applied_at = appliedAt
  change.applied_by = 1
  change.applied_note = payload.applied_note
  // 只有回填之后才允许写覆盖层
  state.overrideExists = true
  const item = state.configItems.find((entry) => entry.key === change.key)
  if (item) {
    item.override = change.requested_value
    item.current = change.requested_value
    item.source = 'override'
  }
  return { id: change.id, status: change.status, applied_at: appliedAt, override_written: true }
}

export async function writeConfig(payload: ConfigWriteRequest): Promise<ConfigWriteResult> {
  if (!state.configWriteEnabled) fail('FORBIDDEN', '当前未开启 config:write。', 403)
  const keys = Object.keys(payload.values)
  if (keys.length === 0) fail('INVALID_REQUEST', 'values 不能为空。', 400)
  for (const key of keys) {
    if (!(CONFIG_WHITELIST as readonly string[]).includes(key)) {
      fail('INVALID_REQUEST', `配置项不在可写白名单内：${key}`, 400)
    }
  }
  for (const key of keys) {
    const item = state.configItems.find((entry) => entry.key === key)
    if (item) {
      item.override = payload.values[key]
      item.current = payload.values[key]
      item.source = 'override'
    }
  }
  state.overrideExists = true
  return { written: keys, override_path: state.data.config.override_path }
}

export async function clearCache(): Promise<CacheClearResult> {
  return { cleared: 0, scope: 'qa-cache（本机无 Redis 时为空操作）' }
}

/* ---------------------------------------------------------------- A5 异常 */

export async function getErrors(filter: ErrorFilter = {}): Promise<ErrorList> {
  let items = structuredClone(state.data.errors.items)
  if (filter.code) items = items.filter((item) => item.code === filter.code)
  if (filter.http_status !== undefined) items = items.filter((item) => item.http_status === filter.http_status)
  if (filter.query_type) items = items.filter((item) => item.query_type === filter.query_type)
  if (filter.request_id) items = items.filter((item) => item.request_id === filter.request_id)
  if (filter.from) items = items.filter((item) => item.ts >= filter.from!)
  if (filter.to) items = items.filter((item) => item.ts <= filter.to!)
  const limit = filter.limit ?? 50
  const offset = filter.offset ?? 0
  return { items: items.slice(offset, offset + limit), total: items.length }
}

export async function getErrorDetail(requestId: string): Promise<ErrorDetail> {
  const hit = state.data.errors.items.find((item) => item.request_id === requestId)
  if (!hit) fail('NOT_FOUND', '错误流水不存在。', 404)
  const base = structuredClone(state.data.errorDetail)
  return { ...base, request_id: requestId, ts: hit.ts, code: hit.code, http_status: hit.http_status, kind: hit.kind }
}

/* ---------------------------------------------------------------- A6 能力/用户/令牌 */

export async function getCapabilities(): Promise<Capabilities> {
  return structuredClone(state.data.capabilities)
}

export async function getPrompts(): Promise<PromptsInfo> {
  return structuredClone(state.data.prompts)
}

export async function runEval(payload: EvalRunRequest): Promise<TaskRef> {
  if (payload.suite.trim() === '') fail('INVALID_REQUEST', 'suite 不能为空。', 400)
  return createTask('eval_offline', 'job', { suite: payload.suite, limit: payload.limit ?? null })
}

export async function getEvalReports(): Promise<EvalReports> {
  return structuredClone(state.data.evalReports)
}

export async function getUsers(): Promise<UserList> {
  return { users: structuredClone(state.users), total: state.users.length }
}

export async function createUser(payload: UserCreateRequest): Promise<UserItem> {
  if (state.users.some((user) => user.username === payload.username)) {
    fail('CONFLICT', '用户名已存在。', 409)
  }
  const value = payload.password
  if (value.length < 10 || !/[A-Za-z]/.test(value) || !/\d/.test(value) || value.includes(payload.username)) {
    fail('INVALID_REQUEST', '密码至少 10 位，需含字母与数字，且不得包含用户名。', 400)
  }
  const user: UserItem = {
    id: state.users.reduce((max, item) => Math.max(max, item.id), 0) + 1,
    username: payload.username,
    display_name: payload.display_name,
    role: payload.role,
    is_active: true,
    must_change_password: true,
    last_login_at: null,
    created_at: iso(nowMs()),
  }
  state.users.push(user)
  return structuredClone(user)
}

export async function updateUser(userId: number, payload: UserUpdateRequest): Promise<UserItem> {
  const user = state.users.find((item) => item.id === userId)
  if (!user) fail('NOT_FOUND', '账号不存在。', 404)
  if (payload.is_active === false && user.role === 'admin') {
    const activeAdmins = state.users.filter((item) => item.role === 'admin' && item.is_active)
    if (activeAdmins.length <= 1) fail('CONFLICT', '不得停用最后一个可用管理员。', 409)
  }
  if (payload.role !== undefined) user.role = payload.role
  if (payload.is_active !== undefined) user.is_active = payload.is_active
  return structuredClone(user)
}

export async function resetUserPassword(userId: number): Promise<ResetPasswordResult> {
  const user = state.users.find((item) => item.id === userId)
  if (!user) fail('NOT_FOUND', '账号不存在。', 404)
  user.must_change_password = true
  return { user_id: user.id, must_change_password: true }
}

export async function getTokens(): Promise<TokenList> {
  return { tokens: structuredClone(state.apiTokens), total: state.apiTokens.length }
}

export async function createToken(payload: TokenCreateRequest): Promise<TokenCreateResult> {
  if (payload.name.trim() === '') fail('INVALID_REQUEST', '令牌名不能为空。', 400)
  const id = state.apiTokens.reduce((max, item) => Math.max(max, item.id), 0) + 1
  const item: TokenItem = {
    id,
    name: payload.name,
    scope: payload.scope,
    created_at: iso(nowMs()),
    expires_at: payload.expires_at ?? null,
    revoked_at: null,
    last_used_at: null,
    created_by: state.session,
  }
  state.apiTokens.push(item)
  // 明文仅此一次返回；库内只存 sha256（mock 不落库）
  return { id, name: payload.name, token: `xlk_${placeholderHex(`${id}:${payload.name}`, 64)}` }
}

export async function revokeToken(tokenId: number): Promise<void> {
  const token = state.apiTokens.find((item) => item.id === tokenId)
  if (!token) fail('NOT_FOUND', '令牌不存在。', 404)
  if (token.revoked_at !== null) fail('CONFLICT', '令牌已吊销。', 409)
  token.revoked_at = iso(nowMs())
}

/**
 * 写接口契约校验（编译期）：mock 的三个写实现必须与 `AdminMockContract` 的声明逐字段一致。
 * 该对象不参与任何业务逻辑，只让 `vue-tsc` 在签名漂移时立刻报错。
 */
const MOCK_WRITE_CONTRACT = {
  ingestDocuments,
  createConfigRequest,
  createToken,
} satisfies Pick<
  AdminMockContract,
  'ingestDocuments' | 'createConfigRequest' | 'createToken'
>

void MOCK_WRITE_CONTRACT
