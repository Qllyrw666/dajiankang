<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import type { ChatMessage } from '@/api/types'
import { useMetaStore } from '@/stores/meta'
import { renderMarkdown, toPlainText } from '@/utils/markdown'

import StatusTag from './StatusTag.vue'

const props = withDefaults(
  defineProps<{
    message: ChatMessage
    retryDisabled?: boolean
    retryCountdown?: number
  }>(),
  { retryDisabled: false, retryCountdown: 0 },
)

defineEmits<{ retry: [] }>()

const meta = useMetaStore()

const ERROR_META: Record<string, { title: string; hint: string }> = {
  RATE_LIMITED: { title: '请求过于频繁', hint: '系统已启用访问限流，请稍后再试。' },
  QUERY_REJECTED: { title: '问题已被拒绝', hint: '如属正常业务问题，请联系系统维护人员。' },
  SERVICE_UNAVAILABLE: { title: '服务暂时不可用', hint: '依赖服务异常，请稍后重试。' },
  GATEWAY_TIMEOUT: { title: '处理超时', hint: '本次检索耗时过长，可缩小问题范围后重试。' },
  INVALID_REQUEST: { title: '请求不合法', hint: '请检查问题内容与长度（不超过 200 字）。' },
  INTERNAL_ERROR: { title: '服务内部错误', hint: '请将 request_id 提供给系统维护人员排查。' },
  NETWORK_ERROR: { title: '无法连接服务', hint: '请确认后端服务已启动。' },
}

const tick = ref(0)
let timer: number | undefined

onMounted(() => {
  if (props.message.pending) {
    timer = window.setInterval(() => {
      tick.value += 1
    }, 200)
  }
})

onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})

const liveSeconds = computed(() => {
  void tick.value
  return ((Date.now() - props.message.createdAt) / 1000).toFixed(1)
})

/** 回答是 Markdown（提示词允许加粗小标题），用户提问按纯文本渲染 */
const rendered = computed(() =>
  props.message.role === 'assistant' ? renderMarkdown(props.message.content) : '',
)

const errorMeta = computed(() =>
  props.message.errorCode ? ERROR_META[props.message.errorCode] : undefined,
)

const reliabilityLabel = computed(() => meta.reliabilityLabel(props.message.reliability))
const reliabilityTone = computed(() => meta.reliabilityTone(props.message.reliability))

const sourcesLabel = computed(() =>
  (props.message.sources ?? []).map((item) => meta.sourceLabel(item)).join(' · '),
)

const timeLabel = computed(() => {
  const date = new Date(props.message.createdAt)
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
})

async function copy(text: string, label: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(`${label}已复制`)
  } catch {
    ElMessage.warning('复制失败，请手动选择文本')
  }
}
</script>

<template>
  <div class="msg" :class="message.role">
    <div class="avatar" :class="message.role">
      <template v-if="message.role === 'user'">员</template>
      <template v-else>
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
          <path
            d="M12.4 20.5c0-5.6 3.5-8.6 7.6-8.9.3 5.1-3.2 8.9-7.6 8.9Z"
            fill="currentColor"
          />
          <path
            d="M11.6 20.5c0-5.6-3.5-8.6-7.6-8.9-.3 5.1 3.2 8.9 7.6 8.9Z"
            fill="currentColor"
            opacity=".6"
          />
        </svg>
      </template>
    </div>

    <div class="body">
      <!-- 检索中 -->
      <div v-if="message.pending" class="bubble typing">
        <span class="dots"><i /><i /><i /></span>
        <span class="typing-text">正在检索知识图谱与医学文献 · {{ liveSeconds }}s</span>
      </div>

      <!-- 中断（刷新页面导致） -->
      <div v-else-if="message.interrupted" class="bubble notice-card">
        <p class="notice-title">本次请求已中断</p>
        <p class="notice-text">页面刷新时请求未完成，本次回答已丢失。</p>
        <button class="ghost-btn" type="button" @click="$emit('retry')">重新提问</button>
      </div>

      <!-- 用户主动停止 -->
      <div v-else-if="message.cancelled" class="bubble notice-card">
        <p class="notice-title">已停止生成</p>
        <p class="notice-text">服务端可能仍在处理本次请求，但结果不会再显示。</p>
        <button class="ghost-btn" type="button" @click="$emit('retry')">重新提问</button>
      </div>

      <!-- 错误态 -->
      <div v-else-if="message.errorCode" class="bubble error-card">
        <div class="error-head">
          <span class="error-icon">!</span>
          <div>
            <strong>{{ errorMeta?.title ?? '请求未完成' }}</strong>
            <p>{{ message.errorMessage }}</p>
          </div>
        </div>
        <p v-if="errorMeta" class="error-hint">{{ errorMeta.hint }}</p>
        <p v-if="retryCountdown > 0" class="error-hint">
          请 {{ retryCountdown }} 秒后重试。
        </p>
        <div class="error-meta">
          <span class="code">{{ message.errorCode }}</span>
          <span v-if="message.requestId" class="rid">request_id：{{ message.requestId }}</span>
          <button
            v-if="message.requestId"
            class="link-btn"
            type="button"
            @click="copy(message.requestId, 'request_id ')"
          >
            复制
          </button>
        </div>
        <div class="error-actions">
          <button class="ghost-btn" type="button" :disabled="retryDisabled" @click="$emit('retry')">
            {{ retryDisabled ? `等待 ${retryCountdown}s` : '重试' }}
          </button>
        </div>
      </div>

      <!-- 正常回答：Markdown 渲染（原始 HTML 已在 markdown-it 中关闭） -->
      <div v-else-if="message.role === 'assistant'" class="bubble answer md-body" v-html="rendered" />
      <div v-else class="bubble user-text">{{ message.content }}</div>

      <div class="meta" :class="{ reverse: message.role === 'user' }">
        <StatusTag v-if="message.status" :status="message.status" :degraded="message.degraded" />
        <span
          v-if="reliabilityLabel && message.role === 'assistant'"
          class="meta-item reliability"
          :class="reliabilityTone"
        >
          {{ reliabilityLabel }}
        </span>
        <span v-if="sourcesLabel" class="meta-item">{{ sourcesLabel }}</span>
        <span v-if="message.elapsedMs" class="meta-item">
          {{ (message.elapsedMs / 1000).toFixed(1) }}s
        </span>
        <span class="meta-item time">{{ timeLabel }}</span>
        <button
          v-if="message.role === 'assistant' && message.content"
          class="link-btn"
          type="button"
          @click="copy(toPlainText(message.content), '回答')"
        >
          复制
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.msg {
  display: flex;
  gap: 12px;
  animation: bubble-in 0.22s ease both;
}

.msg.user {
  flex-direction: row-reverse;
}

.avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  font-size: 13px;
  font-weight: 600;
  margin-top: 2px;
}

.avatar.assistant {
  background: var(--brand-100);
  color: var(--brand-700);
  border: 1px solid var(--brand-200);
}

.avatar.user {
  background: #eef1f0;
  color: var(--ink-500);
  border: 1px solid var(--line-200);
}

.body {
  max-width: min(680px, 78%);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.msg.user .body {
  align-items: flex-end;
}

.bubble {
  border-radius: 14px;
  padding: 12px 16px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--ink-900);
  word-break: break-word;
}

.msg.assistant .bubble {
  background: var(--bg-white);
  border: 1px solid var(--line-200);
  border-top-left-radius: 4px;
  box-shadow: var(--shadow-sm);
}

.user-text {
  background: var(--brand-100);
  border: 1px solid var(--brand-200);
  border-top-right-radius: 4px;
  color: var(--brand-900);
  white-space: pre-line;
}

/* ---- Markdown 排版 ---- */
.md-body :deep(p) {
  margin: 0 0 10px;
}

.md-body :deep(p:last-child) {
  margin-bottom: 0;
}

.md-body :deep(strong) {
  font-weight: 600;
  color: var(--brand-900);
}

.md-body :deep(ul),
.md-body :deep(ol) {
  margin: 4px 0 10px;
  padding-left: 20px;
}

.md-body :deep(li) {
  margin: 2px 0;
}

.md-body :deep(li::marker) {
  color: var(--brand-500);
}

.md-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
  background: #f4f7f6;
  border: 1px solid var(--line-200);
  border-radius: 4px;
  padding: 1px 5px;
}

.md-body :deep(blockquote) {
  margin: 8px 0;
  padding: 4px 0 4px 12px;
  border-left: 3px solid var(--brand-300);
  color: var(--ink-500);
}

.md-body :deep(h1),
.md-body :deep(h2),
.md-body :deep(h3) {
  margin: 12px 0 6px;
  font-size: 14.5px;
  font-weight: 600;
}

.md-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 8px 0;
  font-size: 12.5px;
}

.md-body :deep(th),
.md-body :deep(td) {
  border: 1px solid var(--line-200);
  padding: 6px 8px;
  text-align: left;
}

.md-body :deep(th) {
  background: #f7faf9;
}

/* ---- 非回答态 ---- */
.typing {
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--bg-white);
  border: 1px solid var(--line-200);
  border-top-left-radius: 4px;
  padding: 14px 18px;
}

.dots {
  display: inline-flex;
  gap: 4px;
}

.dots i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--brand-500);
  animation: blink 1.2s infinite ease-in-out;
}

.dots i:nth-child(2) {
  animation-delay: 0.18s;
}

.dots i:nth-child(3) {
  animation-delay: 0.36s;
}

@keyframes blink {
  0%,
  80%,
  100% {
    opacity: 0.25;
    transform: translateY(0);
  }
  40% {
    opacity: 1;
    transform: translateY(-2px);
  }
}

.typing-text {
  font-size: 12.5px;
  color: var(--ink-400);
}

.notice-card {
  background: #fff;
  border: 1px solid var(--line-200);
  border-left: 3px solid var(--brand-300);
  border-top-left-radius: 4px;
  padding: 12px 16px;
}

.notice-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-700);
}

.notice-text {
  margin: 4px 0 10px;
  font-size: 12.5px;
  color: var(--ink-400);
  line-height: 1.6;
}

.error-card {
  background: #fff;
  border: 1px solid #f0d3cf;
  border-left: 3px solid var(--danger-700);
  border-top-left-radius: 4px;
  padding: 14px 16px;
}

.error-head {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.error-icon {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--danger-100);
  color: var(--danger-700);
  font-size: 13px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  margin-top: 2px;
}

.error-head strong {
  font-size: 14px;
  color: var(--danger-700);
}

.error-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--ink-700);
  line-height: 1.65;
}

.error-hint {
  margin: 8px 0 0;
  font-size: 12.5px;
  color: var(--ink-500);
}

.error-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  font-size: 11.5px;
  color: var(--ink-400);
}

.code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  background: #f6f7f7;
  border: 1px solid var(--line-200);
  border-radius: 5px;
  padding: 1px 6px;
  color: var(--ink-700);
}

.rid {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.error-actions {
  margin-top: 12px;
}

.ghost-btn {
  border: 1px solid var(--line-200);
  background: #fff;
  color: var(--ink-700);
  border-radius: 8px;
  padding: 5px 14px;
  font-size: 12.5px;
  transition: all 0.16s ease;
}

.ghost-btn:hover:not(:disabled) {
  border-color: var(--brand-300);
  color: var(--brand-700);
  background: var(--brand-50);
}

.ghost-btn:disabled {
  color: var(--ink-300);
  background: #fafbfb;
}

.meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--ink-400);
  padding: 0 2px;
}

.meta.reverse {
  justify-content: flex-end;
}

.meta-item {
  white-space: nowrap;
}

.meta-item.reliability.ok {
  color: var(--brand-700);
}

.meta-item.reliability.warn {
  color: var(--warn-700);
}

.meta-item.time {
  color: var(--ink-300);
}

.link-btn {
  border: none;
  background: none;
  padding: 0;
  font-size: 11.5px;
  color: var(--brand-600);
  transition: color 0.16s ease;
}

.link-btn:hover {
  color: var(--brand-800);
  text-decoration: underline;
}
</style>
