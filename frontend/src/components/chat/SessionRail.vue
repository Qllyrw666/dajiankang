<script setup lang="ts">
import { computed } from 'vue'

import type { ChatSession } from '@/api/types'
import { toPlainText } from '@/utils/markdown'
import { formatRelative } from '@/utils/storage'

const props = defineProps<{
  sessions: ChatSession[]
  activeId: string
  sending: boolean
}>()

const emit = defineEmits<{
  create: []
  select: [id: string]
  remove: [id: string]
}>()

/** 会话摘要：优先取最后一条回答，没有则取最后一条消息 */
function preview(session: ChatSession): string {
  const list = session.messages
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const message = list[i]
    if (message.role === 'assistant' && message.content) {
      // 摘要用纯文本：回答是 Markdown，直接截断会把 `**` 带进列表
      return toPlainText(message.content).replace(/\s+/g, ' ').slice(0, 42)
    }
  }
  const lastUser = [...list].reverse().find((item) => item.role === 'user')
  if (lastUser) return `提问：${lastUser.content.slice(0, 40)}`
  return '暂无内容'
}

const sortedSessions = computed(() => props.sessions)
</script>

<template>
  <aside class="rail">
    <div class="rail-head">
      <button class="new-btn" type="button" @click="emit('create')">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 5v14M5 12h14" stroke-linecap="round" />
        </svg>
        新建对话
      </button>
      <p class="rail-tip">会话仅保留在当前标签页，关闭即清除</p>
    </div>

    <div class="rail-list">
      <div v-if="!sortedSessions.length" class="rail-empty">
        <p>还没有对话</p>
        <span>点击「新建对话」开始提问</span>
      </div>

      <div
        v-for="session in sortedSessions"
        :key="session.id"
        class="session-card"
        :class="{ active: session.id === activeId }"
        role="button"
        tabindex="0"
        @click="emit('select', session.id)"
        @keydown.enter.self="emit('select', session.id)"
      >
        <div class="card-top">
          <span class="title">{{ session.title }}</span>
          <button
            class="remove"
            type="button"
            aria-label="删除会话"
            title="删除会话"
            @click.stop="emit('remove', session.id)"
          >
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
            </svg>
          </button>
        </div>
        <p class="preview">{{ preview(session) }}</p>
        <div class="card-foot">
          <span>{{ session.messages.length }} 条消息</span>
          <span>{{ formatRelative(session.updatedAt) }}</span>
        </div>
      </div>
    </div>

    <div class="rail-foot">
      <span class="dot" :class="{ busy: sending }" />
      {{ sending ? '正在检索' : '服务就绪' }}
    </div>
  </aside>
</template>

<style scoped>
.rail {
  width: 268px;
  flex: none;
  background: var(--bg-panel);
  border-right: 1px solid var(--line-200);
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.rail-head {
  padding: 16px 16px 10px;
}

.new-btn {
  width: 100%;
  height: 40px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  border: none;
  border-radius: 10px;
  background: var(--brand-700);
  color: #fff;
  font-size: 13.5px;
  font-weight: 500;
  letter-spacing: 0.2px;
  transition: background 0.16s ease, box-shadow 0.16s ease;
  box-shadow: 0 4px 12px rgba(31, 111, 92, 0.18);
}

.new-btn:hover {
  background: var(--brand-800);
}

.new-btn:active {
  transform: translateY(1px);
}

.rail-tip {
  margin: 8px 2px 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--ink-300);
}

.rail-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}

.rail-empty {
  padding: 24px 8px;
  text-align: center;
}

.rail-empty p {
  margin: 0 0 4px;
  font-size: 13px;
  color: var(--ink-500);
}

.rail-empty span {
  font-size: 11.5px;
  color: var(--ink-300);
}

.session-card {
  border: 1px solid var(--line-200);
  background: #fff;
  border-radius: var(--radius-md);
  padding: 11px 12px;
  cursor: pointer;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, background 0.16s ease;
  outline: none;
}

.session-card:hover {
  border-color: var(--brand-200);
  box-shadow: var(--shadow-sm);
}

.session-card.active {
  background: var(--brand-50);
  border-color: var(--brand-300);
}

.session-card:focus-visible {
  box-shadow: 0 0 0 2px rgba(31, 111, 92, 0.2);
}

.card-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 6px;
}

.title {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-900);
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.remove {
  flex: none;
  width: 20px;
  height: 20px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--ink-300);
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0;
  transition: all 0.14s ease;
}

.session-card:hover .remove {
  opacity: 1;
}

.remove:hover {
  background: var(--danger-100);
  color: var(--danger-700);
}

.preview {
  margin: 5px 0 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--ink-400);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.card-foot {
  display: flex;
  justify-content: space-between;
  margin-top: 7px;
  font-size: 10.5px;
  color: var(--ink-300);
}

.rail-foot {
  border-top: 1px solid var(--line-200);
  padding: 10px 16px;
  font-size: 11px;
  color: var(--ink-400);
  display: flex;
  align-items: center;
  gap: 6px;
}

.rail-foot .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--brand-500);
}

.rail-foot .dot.busy {
  background: var(--warn-700);
  animation: pulse 1.1s infinite ease-in-out;
}

@keyframes pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}
</style>
