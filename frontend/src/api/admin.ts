/**
 * 管理后台真实请求（D5）—— 与 `adminMock.ts` **逐函数同签名**。
 *
 * - `USE_MOCK`（`VITE_USE_MOCK=true`）时走 `adminMock.ts`，用**动态 import**，
 *   mock 因此被拆成独立 chunk，不进生产主包；
 * - 真实模式统一走 `client.ts` 的 axios 实例与 `toApiError` 归一化；
 * - 会话是 HttpOnly Cookie，因此所有请求带 `withCredentials: true`；
 * - 错误一律抛 `ApiError`（含 `code` / `requestId` / `httpStatus` / `retryAfter`），
 *   由视图层按 `code` 分支（401 跳登录、403 跳 /admin/403、409 提示冲突）。
 *
 * 端点路径对应方案 A1~A6；后端尚未落地的端点在对应阶段接通（A1 起逐个）。
 */
import { http, toApiError, USE_MOCK } from './client'
import type {
  AdminFixtureName,
  ArchiveCandidatesResult,
  CacheClearResult,
  CancelResult,
  Capabilities,
  ChunksPage,
  ConfigAppliedRequest,
  ConfigAppliedResult,
  ConfigChanges,
  ConfigRequestCreate,
  ConfigRequestRef,
  ConfigSnapshot,
  ConfigWriteRequest,
  ConfigWriteResult,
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
  TaskDetail,
  TaskEventsPage,
  TaskList,
  TaskRef,
  TokenCreateRequest,
  TokenCreateResult,
  TokenList,
  UserCreateRequest,
  UserItem,
  UserList,
  UserUpdateRequest,
  VersionsInfo,
} from './adminTypes'

type MockModule = typeof import('./adminMock')

/** 动态 import：mock 只在 USE_MOCK 时才进入产物 */
async function mock(): Promise<MockModule> {
  return import('./adminMock')
}

/** 统一错误归一化 */
async function call<T>(run: () => Promise<{ data: T }>): Promise<T> {
  try {
    const response = await run()
    return response.data
  } catch (error) {
    throw toApiError(error)
  }
}

/** Cookie 会话需要带凭证 */
const AUTH = { withCredentials: true } as const

/* ---------------------------------------------------------------- Mock 控制（真实模式为空操作） */

export function setAdminFixture(_name: AdminFixtureName): void {
  // 真实模式没有 mock 状态；保留同名同签名导出，供开发期切换假数据套件
}

export function resetAdminMock(): void {
  // 同上
}

/* ---------------------------------------------------------------- A1 鉴权 */

export async function login(payload: LoginRequest): Promise<MeResponse> {
  if (USE_MOCK) return (await mock()).login(payload)
  return call(() => http.post<MeResponse>('/auth/login', payload, AUTH))
}

export async function logout(): Promise<void> {
  if (USE_MOCK) return (await mock()).logout()
  return call(() => http.post<void>('/auth/logout', null, AUTH))
}

export async function getMe(): Promise<MeResponse> {
  if (USE_MOCK) return (await mock()).getMe()
  return call(() => http.get<MeResponse>('/me', AUTH))
}

export async function changePassword(payload: PasswordChangeRequest): Promise<void> {
  if (USE_MOCK) return (await mock()).changePassword(payload)
  return call(() => http.post<void>('/auth/password', payload, AUTH))
}

/* ---------------------------------------------------------------- A2 只读观测 */

export async function getOverview(): Promise<OverviewResponse> {
  if (USE_MOCK) return (await mock()).getOverview()
  return call(() => http.get<OverviewResponse>('/admin/overview', AUTH))
}

export async function getRuntimeInfo(): Promise<RuntimeInfo> {
  if (USE_MOCK) return (await mock()).getRuntimeInfo()
  return call(() => http.get<RuntimeInfo>('/admin/runtime/info', AUTH))
}

export async function getHealthCurrent(): Promise<HealthCurrent> {
  if (USE_MOCK) return (await mock()).getHealthCurrent()
  return call(() => http.get<HealthCurrent>('/admin/health/current', AUTH))
}

export async function getHealthHistory(window: HealthWindow): Promise<HealthHistory> {
  if (USE_MOCK) return (await mock()).getHealthHistory(window)
  return call(() => http.get<HealthHistory>('/admin/health/history', { ...AUTH, params: { window } }))
}

export async function probeHealth(): Promise<HealthProbeResult> {
  if (USE_MOCK) return (await mock()).probeHealth()
  return call(() => http.post<HealthProbeResult>('/admin/health/probe', null, AUTH))
}

export async function getMetricsSummary(range: MetricsRange): Promise<MetricsSummary> {
  if (USE_MOCK) return (await mock()).getMetricsSummary(range)
  return call(() => http.get<MetricsSummary>('/admin/metrics/summary', { ...AUTH, params: { range } }))
}

export async function getVersions(): Promise<VersionsInfo> {
  if (USE_MOCK) return (await mock()).getVersions()
  return call(() => http.get<VersionsInfo>('/admin/versions', AUTH))
}

/* ---------------------------------------------------------------- A3 知识与资料 */

export async function getGraphSchema(): Promise<GraphSchema> {
  if (USE_MOCK) return (await mock()).getGraphSchema()
  return call(() => http.get<GraphSchema>('/admin/graph/schema', AUTH))
}

/**
 * 关系目录（`GET /admin/graph/catalog`）。
 *
 * 后端与 `/graph/schema` 同源（同一 `knowledge.schema()`），单独列出是为了对齐
 * `ADMIN_ROUTES` 的全部端点；知识维护页用它取目录，schema 端点保留给其他调用方。
 */
export async function getGraphCatalog(): Promise<GraphSchema> {
  if (USE_MOCK) return (await mock()).getGraphCatalog()
  return call(() => http.get<GraphSchema>('/admin/graph/catalog', AUTH))
}

export async function checkGraphCatalog(): Promise<TaskRef> {
  if (USE_MOCK) return (await mock()).checkGraphCatalog()
  return call(() => http.post<TaskRef>('/admin/graph/catalog/check', null, AUTH))
}

export async function getGraphPreview(queryType: string, subject: string): Promise<GraphPreview> {
  if (USE_MOCK) return (await mock()).getGraphPreview(queryType, subject)
  return call(() =>
    http.get<GraphPreview>('/admin/graph/preview', {
      ...AUTH,
      params: { query_type: queryType, subject },
    }),
  )
}

export async function getGraphSample(intent: string): Promise<GraphSample> {
  if (USE_MOCK) return (await mock()).getGraphSample(intent)
  return call(() => http.get<GraphSample>('/admin/graph/sample', { ...AUTH, params: { intent } }))
}

export async function getDocuments(): Promise<DocumentsList> {
  if (USE_MOCK) return (await mock()).getDocuments()
  return call(() => http.get<DocumentsList>('/admin/documents', AUTH))
}

export async function registerDocument(payload: DocumentRegisterRequest): Promise<DocumentRegisterResult> {
  if (USE_MOCK) return (await mock()).registerDocument(payload)
  return call(() => http.post<DocumentRegisterResult>('/admin/documents/register', payload, AUTH))
}

export async function preflightDocuments(payload: PreflightRequest): Promise<PreflightResult> {
  if (USE_MOCK) return (await mock()).preflightDocuments(payload)
  return call(() => http.post<PreflightResult>('/admin/documents/preflight', payload, AUTH))
}

export async function ingestDocuments(payload: IngestRequest): Promise<TaskRef> {
  if (USE_MOCK) return (await mock()).ingestDocuments(payload)
  return call(() => http.post<TaskRef>('/admin/documents/ingest', payload, AUTH))
}

export async function reindexDocuments(): Promise<TaskRef> {
  if (USE_MOCK) return (await mock()).reindexDocuments()
  return call(() => http.post<TaskRef>('/admin/documents/reindex', null, AUTH))
}

export async function getDocumentChunks(docId: string, limit = 20): Promise<ChunksPage> {
  if (USE_MOCK) return (await mock()).getDocumentChunks(docId, limit)
  return call(() =>
    http.get<ChunksPage>(`/admin/documents/${encodeURIComponent(docId)}/chunks`, {
      ...AUTH,
      params: { limit },
    }),
  )
}

export async function registerArchiveCandidates(): Promise<ArchiveCandidatesResult> {
  if (USE_MOCK) return (await mock()).registerArchiveCandidates()
  return call(() => http.post<ArchiveCandidatesResult>('/admin/documents/archive-candidates', null, AUTH))
}

export async function getTasks(): Promise<TaskList> {
  if (USE_MOCK) return (await mock()).getTasks()
  return call(() => http.get<TaskList>('/admin/tasks', AUTH))
}

export async function getTask(taskId: string): Promise<TaskDetail> {
  if (USE_MOCK) return (await mock()).getTask(taskId)
  return call(() => http.get<TaskDetail>(`/admin/tasks/${encodeURIComponent(taskId)}`, AUTH))
}

export async function getTaskEvents(taskId: string, afterSeq: number): Promise<TaskEventsPage> {
  if (USE_MOCK) return (await mock()).getTaskEvents(taskId, afterSeq)
  return call(() =>
    http.get<TaskEventsPage>(`/admin/tasks/${encodeURIComponent(taskId)}/events`, {
      ...AUTH,
      params: { after_seq: afterSeq },
    }),
  )
}

export async function cancelTask(taskId: string): Promise<CancelResult> {
  if (USE_MOCK) return (await mock()).cancelTask(taskId)
  return call(() => http.post<CancelResult>(`/admin/tasks/${encodeURIComponent(taskId)}/cancel`, null, AUTH))
}

/* ---------------------------------------------------------------- A4 配置 */

export async function getConfig(): Promise<ConfigSnapshot> {
  if (USE_MOCK) return (await mock()).getConfig()
  return call(() => http.get<ConfigSnapshot>('/admin/config', AUTH))
}

export async function getConfigChanges(): Promise<ConfigChanges> {
  if (USE_MOCK) return (await mock()).getConfigChanges()
  return call(() => http.get<ConfigChanges>('/admin/config/changes', AUTH))
}

export async function createConfigRequest(payload: ConfigRequestCreate): Promise<ConfigRequestRef> {
  if (USE_MOCK) return (await mock()).createConfigRequest(payload)
  return call(() => http.post<ConfigRequestRef>('/admin/config/requests', payload, AUTH))
}

export async function applyConfigRequest(
  id: number,
  payload: ConfigAppliedRequest,
): Promise<ConfigAppliedResult> {
  if (USE_MOCK) return (await mock()).applyConfigRequest(id, payload)
  return call(() => http.post<ConfigAppliedResult>(`/admin/config/requests/${id}/applied`, payload, AUTH))
}

export async function writeConfig(payload: ConfigWriteRequest): Promise<ConfigWriteResult> {
  if (USE_MOCK) return (await mock()).writeConfig(payload)
  return call(() => http.put<ConfigWriteResult>('/admin/config', payload, AUTH))
}

export async function clearCache(): Promise<CacheClearResult> {
  if (USE_MOCK) return (await mock()).clearCache()
  return call(() => http.post<CacheClearResult>('/admin/cache/clear', null, AUTH))
}

/* ---------------------------------------------------------------- A5 异常 */

export async function getErrors(filter: ErrorFilter = {}): Promise<ErrorList> {
  if (USE_MOCK) return (await mock()).getErrors(filter)
  return call(() => http.get<ErrorList>('/admin/errors', { ...AUTH, params: filter }))
}

export async function getErrorDetail(requestId: string): Promise<ErrorDetail> {
  if (USE_MOCK) return (await mock()).getErrorDetail(requestId)
  return call(() => http.get<ErrorDetail>(`/admin/errors/${encodeURIComponent(requestId)}`, AUTH))
}

/* ---------------------------------------------------------------- A6 能力/用户/令牌 */

export async function getCapabilities(): Promise<Capabilities> {
  if (USE_MOCK) return (await mock()).getCapabilities()
  return call(() => http.get<Capabilities>('/admin/capabilities', AUTH))
}

export async function getPrompts(): Promise<PromptsInfo> {
  if (USE_MOCK) return (await mock()).getPrompts()
  return call(() => http.get<PromptsInfo>('/admin/prompts', AUTH))
}

export async function runEval(payload: EvalRunRequest): Promise<TaskRef> {
  if (USE_MOCK) return (await mock()).runEval(payload)
  return call(() => http.post<TaskRef>('/admin/eval/run', payload, AUTH))
}

export async function getEvalReports(): Promise<EvalReports> {
  if (USE_MOCK) return (await mock()).getEvalReports()
  return call(() => http.get<EvalReports>('/admin/eval/reports', AUTH))
}

export async function getUsers(): Promise<UserList> {
  if (USE_MOCK) return (await mock()).getUsers()
  return call(() => http.get<UserList>('/admin/users', AUTH))
}

export async function createUser(payload: UserCreateRequest): Promise<UserItem> {
  if (USE_MOCK) return (await mock()).createUser(payload)
  return call(() => http.post<UserItem>('/admin/users', payload, AUTH))
}

export async function updateUser(userId: number, payload: UserUpdateRequest): Promise<UserItem> {
  if (USE_MOCK) return (await mock()).updateUser(userId, payload)
  return call(() => http.put<UserItem>(`/admin/users/${userId}`, payload, AUTH))
}

export async function resetUserPassword(userId: number): Promise<ResetPasswordResult> {
  if (USE_MOCK) return (await mock()).resetUserPassword(userId)
  return call(() => http.post<ResetPasswordResult>(`/admin/users/${userId}/reset-password`, null, AUTH))
}

export async function getTokens(): Promise<TokenList> {
  if (USE_MOCK) return (await mock()).getTokens()
  return call(() => http.get<TokenList>('/admin/tokens', AUTH))
}

export async function createToken(payload: TokenCreateRequest): Promise<TokenCreateResult> {
  if (USE_MOCK) return (await mock()).createToken(payload)
  return call(() => http.post<TokenCreateResult>('/admin/tokens', payload, AUTH))
}

export async function revokeToken(tokenId: number): Promise<void> {
  if (USE_MOCK) return (await mock()).revokeToken(tokenId)
  return call(() => http.delete<void>(`/admin/tokens/${tokenId}`, AUTH))
}
