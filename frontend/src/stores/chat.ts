import { defineStore } from 'pinia'
import { computed, reactive, ref } from 'vue'

import { ApiError } from '@/api/client'
import { askQuestion, createSession, deleteSession } from '@/api/qa'
import type { AskResponse, ChatMessage, ChatSession } from '@/api/types'
import {
  CHAT_STORAGE_KEY,
  clearChatStorage,
  readSessionJSON,
  uid,
  writeSessionJSON,
} from '@/utils/storage'

import { useMetaStore } from './meta'

const MAX_SESSIONS = 30

/** 后端未装配会话记忆时只探测一次，避免每题都打一个 404 */
let sessionUnsupported = false

/** 刷新时把未结算的请求标为「已中断」，否则会永久转圈 */
function restoreSessions(): ChatSession[] {
  const stored = readSessionJSON<ChatSession[]>(CHAT_STORAGE_KEY, [])
  for (const session of stored) {
    for (const message of session.messages) {
      if (message.pending) {
        message.pending = false
        message.interrupted = true
      }
    }
  }
  return stored
}

function emptySession(): ChatSession {
  const now = Date.now()
  return {
    id: uid('s'),
    sessionId: null,
    title: '新对话',
    createdAt: now,
    updatedAt: now,
    messages: [],
  }
}

export const useChatStore = defineStore('chat', () => {
  const sessions = ref<ChatSession[]>(restoreSessions())
  const activeId = ref<string>(sessions.value[0]?.id ?? '')
  const sending = ref(false)
  /** 限流冷却截止时间戳：期间发送与重试都禁用 */
  const cooldownUntil = ref(0)
  /** 停止后的收敛期：AbortController 只停前端等待，服务端线程仍在跑 */
  const settledUntil = ref(0)
  const lastFailedQuestion = ref('')

  let inflight: { sessionId: string; controller: AbortController } | null = null

  const activeSession = computed(
    () => sessions.value.find((session) => session.id === activeId.value) ?? null,
  )
  const messages = computed<ChatMessage[]>(() => activeSession.value?.messages ?? [])

  /** 依据面板只展示「最近一次有效回答」：失败 / 停止 / 中断都不覆盖上一次的依据 */
  const lastAssistant = computed<ChatMessage | null>(() => {
    const list = messages.value
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const message = list[i]
      if (message.role !== 'assistant') continue
      if (message.pending || message.errorCode || message.cancelled || message.interrupted) continue
      if (message.content) return message
    }
    return null
  })

  const latestFailed = computed<boolean>(() => {
    const list = messages.value
    const last = list[list.length - 1]
    return Boolean(
      last && last.role === 'assistant' && !last.pending && (last.errorCode || last.cancelled),
    )
  })

  function persist(): void {
    writeSessionJSON(CHAT_STORAGE_KEY, sessions.value.slice(0, MAX_SESSIONS))
  }

  function createNewSession(): string {
    const session = emptySession()
    sessions.value.unshift(session)
    activeId.value = session.id
    persist()
    return session.id
  }

  function selectSession(id: string): void {
    activeId.value = id
  }

  function removeSession(id: string): void {
    const index = sessions.value.findIndex((session) => session.id === id)
    if (index < 0) return
    // 删除正在检索的会话：先中止请求，避免写回已移除的对象
    if (inflight?.sessionId === id) {
      inflight.controller.abort()
      inflight = null
      sending.value = false
    }
    const [removed] = sessions.value.splice(index, 1)
    if (removed.sessionId) void deleteSession(removed.sessionId)
    if (activeId.value === id) {
      activeId.value = sessions.value[0]?.id ?? ''
    }
    persist()
  }

  /** 清除当前会话内容（不销毁会话本身，保留在左侧列表） */
  function clearActiveSession(): void {
    const session = activeSession.value
    if (!session) return
    if (inflight?.sessionId === session.id) {
      inflight.controller.abort()
      inflight = null
      sending.value = false
    }
    if (session.sessionId) void deleteSession(session.sessionId)
    session.messages = []
    session.title = '新对话'
    session.sessionId = null
    session.updatedAt = Date.now()
    persist()
  }

  /** 退出登录：连会话正文与旧版 localStorage 一起清掉 */
  function resetAll(): void {
    if (inflight) {
      inflight.controller.abort()
      inflight = null
    }
    sending.value = false
    sessions.value = []
    activeId.value = ''
    lastFailedQuestion.value = ''
    cooldownUntil.value = 0
    settledUntil.value = 0
    clearChatStorage()
  }

  function stop(): void {
    if (!inflight) return
    inflight.controller.abort()
    // 给服务端留收尾时间：连续「停止→重问」会叠加两次 LLM 调用与 token 消耗
    settledUntil.value = Date.now() + 1200
  }

  function ensureSession(): ChatSession {
    const current = activeSession.value
    if (current) return current
    const id = createNewSession()
    const created = sessions.value.find((session) => session.id === id)
    if (!created) throw new Error('会话创建失败')
    return created
  }

  function applyAnswer(message: ChatMessage, data: AskResponse): void {
    message.content = data.answer
    message.status = data.status
    message.reliability = data.reliability
    message.notices = data.notices ?? []
    message.queryType = data.query_type
    message.evidenceCount = data.evidence_count
    message.sources = data.sources ?? []
    message.evidence = data.evidence ?? []
    message.degraded = data.degraded
    message.requestId = data.request_id
  }

  async function send(question: string, options: { retry?: boolean } = {}): Promise<void> {
    const text = question.trim()
    if (!text || sending.value) return
    if (Date.now() < cooldownUntil.value) return
    if (Date.now() < settledUntil.value) return

    const session = ensureSession()
    const startedAt = performance.now()

    if (!options.retry) {
      session.messages.push({
        id: uid('u'),
        role: 'user',
        content: text,
        createdAt: Date.now(),
      })
      if (session.title === '新对话') {
        session.title = text.length > 22 ? `${text.slice(0, 22)}…` : text
      }
    }

    // 必须是 reactive 对象：后续逐字段回填，原始对象不会触发 computed 失效
    const assistant = reactive<ChatMessage>({
      id: uid('a'),
      role: 'assistant',
      content: '',
      createdAt: Date.now(),
      pending: true,
    })
    session.messages.push(assistant)
    session.updatedAt = Date.now()

    const controller = new AbortController()
    inflight = { sessionId: session.id, controller }
    sending.value = true
    lastFailedQuestion.value = ''
    persist()

    try {
      // /meta 已声明记忆未装配时直接单轮调用，避免每台机器第一次都吃一个 404
      if (!session.sessionId && !sessionUnsupported && useMetaStore().memoryEnabled) {
        const created = await createSession()
        if (created) session.sessionId = created
        else sessionUnsupported = true
      }
      const result = await askQuestion(text, session.sessionId, {
        includeEvidence: true,
        signal: controller.signal,
      })
      if (result.sessionId) session.sessionId = result.sessionId
      applyAnswer(assistant, result.data)
    } catch (error) {
      const apiError =
        error instanceof ApiError ? error : new ApiError('INTERNAL_ERROR', '发生未知错误，请稍后重试。')

      if (apiError.code === 'CANCELED') {
        assistant.cancelled = true
        assistant.content = ''
      } else {
        assistant.errorCode = apiError.code
        assistant.errorMessage = apiError.message
        assistant.requestId = apiError.requestId
        assistant.retryAfter = apiError.retryAfter
        lastFailedQuestion.value = text
        if (apiError.code === 'RATE_LIMITED') {
          const seconds = apiError.retryAfter && apiError.retryAfter > 0 ? apiError.retryAfter : 30
          cooldownUntil.value = Date.now() + seconds * 1000
        }
      }
    } finally {
      if (inflight?.controller === controller) inflight = null
      assistant.pending = false
      assistant.elapsedMs = Math.round(performance.now() - startedAt)
      session.updatedAt = Date.now()
      sending.value = false
      // 有更新的会话置顶
      const index = sessions.value.findIndex((item) => item.id === session.id)
      if (index > 0) {
        sessions.value.splice(index, 1)
        sessions.value.unshift(session)
      }
      persist()
    }
  }

  return {
    sessions,
    activeId,
    sending,
    cooldownUntil,
    settledUntil,
    lastFailedQuestion,
    activeSession,
    messages,
    lastAssistant,
    latestFailed,
    createNewSession,
    selectSession,
    removeSession,
    clearActiveSession,
    resetAll,
    stop,
    send,
  }
})
