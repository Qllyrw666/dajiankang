/** 后端契约类型：与 contexts/medical_qa/interfaces/schemas.py 保持一致 */

/** 14.13.2 回答状态（后端 AnswerStatus，共 6 个取值） */
export type AnswerStatus =
  | 'ok'
  | 'insufficient_evidence'
  | 'no_result'
  | 'fallback'
  | 'service_unavailable'
  | 'rejected'

/** 统一错误码；CANCELED 是前端本地态（用户主动停止），不来自后端 */
export type ApiErrorCode =
  | 'INVALID_REQUEST'
  | 'QUERY_REJECTED'
  | 'RATE_LIMITED'
  | 'NOT_FOUND'
  | 'METHOD_NOT_ALLOWED'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN'
  | 'CONFLICT'
  | 'SERVICE_UNAVAILABLE'
  | 'SERVICE_MAINTENANCE'
  | 'GATEWAY_TIMEOUT'
  | 'INTERNAL_ERROR'
  | 'NETWORK_ERROR'
  | 'CANCELED'

export interface AskRequest {
  question: string
  session_id?: string | null
}

/** 一条可读依据（P1-c：`?include_evidence=1` 时返回） */
export interface EvidenceItem {
  source_type: string
  source_name: string
  excerpt: string
  score: number
}

/** POST /api/v1/ask 成功响应（默认 9 字段；evidence 为增量可选字段） */
export interface AskResponse {
  answer: string
  status: AnswerStatus
  reliability: string
  notices: string[]
  query_type: string | null
  evidence_count: number
  sources: string[]
  degraded: boolean
  request_id: string
  evidence?: EvidenceItem[] | null
}

/** 所有 4xx / 5xx 的统一错误体（严格三字段） */
export interface ErrorResponse {
  code: ApiErrorCode
  message: string
  request_id: string
}

/** GET /api/v1/health */
export interface HealthResponse {
  status: 'ok' | 'degraded' | 'unavailable'
  service: string
  env: string
  dependencies: Record<string, boolean>
  request_id: string
}

export interface LabeledValue {
  value: string
  label: string
}

/** GET /api/v1/meta：后端枚举标签与限制的唯一真源 */
export interface MetaResponse {
  query_types: LabeledValue[]
  sources: LabeledValue[]
  reliability_levels: LabeledValue[]
  max_question_length: number
  disclaimer: string
  conversation_memory: boolean
  /** 非关键依赖（如 cache）：其不可用不等于服务故障，口径由后端给 */
  optional_dependencies: string[]
}

export interface AskResult {
  data: AskResponse
  /** 后端仅在会话记忆装配时回显 X-Session-Id */
  sessionId?: string
}

/** 前端会话内消息（比后端契约多出展示用字段） */
export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  createdAt: number
  pending?: boolean
  /** 页面刷新时未结算的请求：显示「已中断」而不是永久转圈 */
  interrupted?: boolean
  /** 用户主动停止 */
  cancelled?: boolean
  status?: AnswerStatus
  reliability?: string
  notices?: string[]
  queryType?: string | null
  evidenceCount?: number
  sources?: string[]
  evidence?: EvidenceItem[]
  degraded?: boolean
  requestId?: string
  elapsedMs?: number
  errorCode?: ApiErrorCode
  errorMessage?: string
  retryAfter?: number
}

export interface ChatSession {
  id: string
  /** 服务端会话 id，仅当后端开启会话记忆时才有值 */
  sessionId: string | null
  title: string
  createdAt: number
  updatedAt: number
  messages: ChatMessage[]
}
