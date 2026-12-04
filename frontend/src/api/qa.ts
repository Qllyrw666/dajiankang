/**
 * 问答接口封装：真实后端与 Mock 二选一，调用方无需感知。
 *
 * 真实契约：
 * - POST {prefix}/ask[?include_evidence=1] → AskResponse（有回答内容统一 200）
 * - GET  {prefix}/meta                    → 标签与限制（唯一真源）
 * - GET  {prefix}/health                  → HealthResponse
 * - POST {prefix}/sessions               → 会话 id（记忆未装配时 404，静默降级）
 * - DELETE {prefix}/sessions/{id}        → 204 幂等
 */
import { http, toApiError, USE_MOCK } from './client'
import { mockAsk, mockCreateSession, mockHealth, mockMeta } from './mock'
import type { AskResponse, AskResult, HealthResponse, MetaResponse } from './types'

export interface AskOptions {
  /** 请求结构化依据（P1-c）；老后端会忽略该参数 */
  includeEvidence?: boolean
  signal?: AbortSignal
}

export async function askQuestion(
  question: string,
  sessionId?: string | null,
  options: AskOptions = {},
): Promise<AskResult> {
  if (USE_MOCK) {
    return { data: await mockAsk(question, options) }
  }

  try {
    const response = await http.post<AskResponse>(
      '/ask',
      {
        question,
        ...(sessionId ? { session_id: sessionId } : {}),
      },
      {
        params: options.includeEvidence ? { include_evidence: 1 } : undefined,
        signal: options.signal,
      },
    )
    const headerSession = response.headers['x-session-id']
    return {
      data: response.data,
      sessionId: typeof headerSession === 'string' && headerSession ? headerSession : undefined,
    }
  } catch (error) {
    throw toApiError(error)
  }
}

export async function fetchMeta(): Promise<MetaResponse> {
  if (USE_MOCK) return mockMeta()
  try {
    const response = await http.get<MetaResponse>('/meta')
    return response.data
  } catch (error) {
    throw toApiError(error)
  }
}

export async function fetchHealth(): Promise<HealthResponse> {
  if (USE_MOCK) return mockHealth()
  try {
    const response = await http.get<HealthResponse>('/health')
    return response.data
  } catch (error) {
    throw toApiError(error)
  }
}

/** 记忆功能默认关闭（配置 enable_conversation_memory=false），404 视为「单轮模式」 */
export async function createSession(): Promise<string | null> {
  if (USE_MOCK) return mockCreateSession()
  try {
    const response = await http.post<{ session_id: string }>('/sessions')
    return response.data.session_id ?? null
  } catch {
    return null
  }
}

export async function deleteSession(sessionId: string): Promise<void> {
  if (USE_MOCK) return
  try {
    await http.delete(`/sessions/${encodeURIComponent(sessionId)}`)
  } catch {
    // 隐私清理是尽力而为，失败不影响前端会话删除
  }
}
