<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { toApiError } from '@/api/client'
import { fetchHealth } from '@/api/qa'
import type { HealthResponse } from '@/api/types'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import EvidencePanel from '@/components/chat/EvidencePanel.vue'
import MessageBubble from '@/components/chat/MessageBubble.vue'
import SessionRail from '@/components/chat/SessionRail.vue'
import AppHeader from '@/components/layout/AppHeader.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useMetaStore } from '@/stores/meta'

const EXAMPLES = [
  '难产有哪些症状？',
  '感冒了吃什么药？',
  '高血压患者饮食要注意什么？',
  '二甲双胍的常见不良反应有哪些？',
]

const auth = useAuthStore()
const chat = useChatStore()
const meta = useMetaStore()

const scrollEl = ref<HTMLElement | null>(null)
const panelOpen = ref(true)
const health = ref<HealthResponse | null>(null)
const healthError = ref<string | null>(null)
const clock = ref(Date.now())
let healthTimer: number | undefined
let clockTimer: number | undefined

const activeTitle = computed(() => chat.activeSession?.title ?? '智能问答')

/** 限流冷却剩余秒数；驱动输入框与重试按钮的禁用态 */
const cooldownLeft = computed(() =>
  Math.max(0, Math.ceil((chat.cooldownUntil - clock.value) / 1000)),
)

/** 停止后的收敛期：服务端仍在收尾，期间不允许发送 */
const settling = computed(() => chat.settledUntil > clock.value)

const lastUserQuestion = computed(() => {
  const list = chat.messages
  for (let i = list.length - 1; i >= 0; i -= 1) {
    if (list[i].role === 'user') return list[i].content
  }
  return ''
})

function scrollToBottom(smooth = true): void {
  nextTick(() => {
    const el = scrollEl.value
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  })
}

async function send(question: string): Promise<void> {
  scrollToBottom()
  await chat.send(question)
  scrollToBottom()
}

async function retry(): Promise<void> {
  // 停止 / 刷新中断后 lastFailedQuestion 为空，退回本会话最后一个用户问题
  const question = chat.lastFailedQuestion || lastUserQuestion.value
  if (!question) return
  await chat.send(question, { retry: true })
  scrollToBottom()
}

async function clearSession(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '将清空当前会话的全部问答内容，左侧会话仍保留。确定清空吗？',
      '清空会话',
      { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  chat.clearActiveSession()
  ElMessage.success('当前会话已清空')
}

function handleCreate(): void {
  chat.createNewSession()
}

async function refreshHealth(): Promise<void> {
  try {
    health.value = await fetchHealth()
    healthError.value = null
  } catch (error) {
    health.value = null
    healthError.value = toApiError(error).message
  }
}

watch(
  () => [chat.messages.length, chat.lastAssistant?.content, chat.sending],
  () => scrollToBottom(),
)

onMounted(() => {
  if (!chat.sessions.length) chat.createNewSession()
  void meta.load()
  void refreshHealth()
  // /health 会真实 ping LLM（约 0.9s、2 token）；60s 一次在多标签页下会放大，
  // 状态面板不需要分钟级刷新，5 分钟足够
  healthTimer = window.setInterval(() => void refreshHealth(), 300_000)
  clockTimer = window.setInterval(() => {
    clock.value = Date.now()
  }, 1000)
  scrollToBottom(false)
})

onBeforeUnmount(() => {
  if (healthTimer) window.clearInterval(healthTimer)
  if (clockTimer) window.clearInterval(clockTimer)
})
</script>

<template>
  <div class="chat-page">
    <AppHeader :health="health" :health-error="healthError" />

    <div class="workspace">
      <SessionRail
        :sessions="chat.sessions"
        :active-id="chat.activeId"
        :sending="chat.sending"
        @create="handleCreate"
        @select="(id: string) => chat.selectSession(id)"
        @remove="(id: string) => chat.removeSession(id)"
      />

      <main class="chat-pane">
        <div class="chat-head">
          <div class="head-text">
            <h1>{{ activeTitle }}</h1>
            <p>
              智能问答 ·
              <span>{{ auth.displayName }}</span>
              · 回答基于知识图谱与医学文献，可追溯依据
            </p>
          </div>
          <div class="head-actions">
            <button
              class="head-btn"
              type="button"
              :disabled="!chat.messages.length"
              @click="clearSession"
            >
              清空会话
            </button>
            <button
              class="head-btn"
              type="button"
              :class="{ on: panelOpen }"
              @click="panelOpen = !panelOpen"
            >
              依据面板
            </button>
          </div>
        </div>

        <div ref="scrollEl" class="chat-scroll">
          <div v-if="!chat.messages.length" class="empty">
            <div class="empty-badge">内部员工专用</div>
            <h2>有什么健康问题需要查证？</h2>
            <p class="empty-sub">
              输入自然语言问题，系统会先识别意图，再检索知识图谱与医学文献，最后给出带依据的回答。
            </p>

            <div class="examples">
              <button
                v-for="example in EXAMPLES"
                :key="example"
                class="example"
                type="button"
                @click="send(example)"
              >
                <span>{{ example }}</span>
                <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9">
                  <path d="M5 12h13M13 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>

            <ul class="empty-notes">
              <li>共 18 类固定问答 + 开放式文献检索</li>
              <li>回答状态、提示与依据均可查看</li>
              <li>检索中可随时停止，会话关闭标签页即清除</li>
            </ul>
          </div>

          <div v-else class="msg-list">
            <MessageBubble
              v-for="message in chat.messages"
              :key="message.id"
              :message="message"
              :retry-disabled="cooldownLeft > 0"
              :retry-countdown="cooldownLeft"
              @retry="retry"
            />
          </div>
        </div>

        <ChatComposer
          :disabled="chat.sending"
          :max-length="meta.maxQuestionLength"
          :cooldown-left="cooldownLeft"
          :settling="settling"
          @send="send"
          @stop="chat.stop()"
        />
      </main>

      <EvidencePanel
        v-if="panelOpen"
        :message="chat.lastAssistant"
        :latest-failed="chat.latestFailed"
      />
    </div>
  </div>
</template>

<style scoped>
.chat-page {
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.workspace {
  flex: 1;
  display: flex;
  min-height: 0;
}

.chat-pane {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: var(--bg-app);
}

.chat-head {
  flex: none;
  padding: 16px 28px 14px;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  border-bottom: 1px solid var(--line-200);
  background: rgba(255, 255, 255, 0.72);
  backdrop-filter: blur(6px);
}

.head-text h1 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--ink-900);
  letter-spacing: 0.01em;
}

.head-text p {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: var(--ink-400);
}

.head-text p span {
  color: var(--ink-500);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.head-btn {
  height: 30px;
  padding: 0 12px;
  border: 1px solid var(--line-200);
  background: #fff;
  border-radius: 8px;
  font-size: 12px;
  color: var(--ink-500);
  transition: all 0.16s ease;
}

.head-btn:hover:not(:disabled) {
  border-color: var(--brand-300);
  color: var(--brand-700);
  background: var(--brand-50);
}

.head-btn.on {
  border-color: var(--brand-300);
  background: var(--brand-100);
  color: var(--brand-700);
}

.head-btn:disabled {
  color: var(--ink-300);
  background: #fafbfb;
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 24px 28px 22px;
  min-height: 0;
}

.msg-list {
  max-width: 900px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 22px;
  padding-bottom: 8px;
}

.empty {
  max-width: 620px;
  margin: 6vh auto 0;
  text-align: center;
  padding: 0 12px;
}

.empty-badge {
  display: inline-block;
  font-size: 11px;
  color: var(--brand-700);
  background: var(--brand-100);
  border: 1px solid var(--brand-200);
  padding: 3px 12px;
  border-radius: 999px;
  margin-bottom: 16px;
}

.empty h2 {
  margin: 0 0 10px;
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0.01em;
  color: var(--ink-900);
}

.empty-sub {
  margin: 0 auto;
  max-width: 480px;
  font-size: 13px;
  line-height: 1.75;
  color: var(--ink-400);
}

.examples {
  margin: 26px 0 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.example {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  text-align: left;
  padding: 12px 14px;
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: var(--radius-md);
  font-size: 12.5px;
  color: var(--ink-700);
  transition: all 0.16s ease;
}

.example svg {
  color: var(--ink-300);
  flex: none;
}

.example:hover {
  border-color: var(--brand-300);
  background: var(--brand-50);
  color: var(--brand-800);
  box-shadow: var(--shadow-sm);
}

.example:hover svg {
  color: var(--brand-600);
}

.empty-notes {
  margin: 24px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px 18px;
  font-size: 11.5px;
  color: var(--ink-300);
}

.empty-notes li {
  position: relative;
  padding-left: 12px;
}

.empty-notes li::before {
  content: '';
  position: absolute;
  left: 0;
  top: 7px;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--brand-300);
}

@media (max-width: 1180px) {
  .chat-scroll {
    padding: 20px 20px 8px;
  }
}

@media (max-width: 980px) {
  .examples {
    grid-template-columns: 1fr;
  }
}
</style>
