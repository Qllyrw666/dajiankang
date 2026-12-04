<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    disabled?: boolean
    maxLength?: number
    cooldownLeft?: number
    settling?: boolean
  }>(),
  { disabled: false, maxLength: 200, cooldownLeft: 0, settling: false },
)

const emit = defineEmits<{ send: [question: string]; stop: [] }>()

const draft = ref('')
const textarea = ref<HTMLTextAreaElement | null>(null)

/** 后端按 NFKC 后的长度校验（schemas.py），前端计数必须同口径 */
function nfkcLength(text: string): number {
  try {
    return text.normalize('NFKC').length
  } catch {
    return text.length
  }
}

const used = computed(() => nfkcLength(draft.value.trim()))
const remaining = computed(() => props.maxLength - used.value)
const overLimit = computed(() => remaining.value < 0)

const canSend = computed(
  () =>
    draft.value.trim().length > 0 &&
    !props.disabled &&
    !overLimit.value &&
    !props.settling &&
    props.cooldownLeft <= 0,
)

const hintText = computed(() => {
  if (overLimit.value) return `超出 ${Math.abs(remaining.value)} 字，请精简后再发送`
  if (props.cooldownLeft > 0) return `请求过于频繁，请 ${props.cooldownLeft} 秒后再试`
  // 服务端还在收尾上一条，此时发送会叠一次 LLM 调用与 token 消耗
  if (props.settling) return '正在停止上一条回答，请稍候再发送'
  return 'Enter 发送 · Shift + Enter 换行'
})

function resize(): void {
  const el = textarea.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 152)}px`
}

watch(draft, () => nextTick(resize))

function submit(): void {
  if (!canSend.value) return
  const value = draft.value.trim()
  draft.value = ''
  nextTick(resize)
  emit('send', value)
}

function onKeydown(event: KeyboardEvent): void {
  // 中文输入法组合期间的 Enter 不能当作发送
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
  event.preventDefault()
  submit()
}
</script>

<template>
  <div class="composer">
    <div class="composer-box">
      <textarea
        ref="textarea"
        v-model="draft"
        class="input"
        rows="2"
        placeholder="输入您的问题，例如：难产有哪些症状？"
        :disabled="disabled"
        @keydown="onKeydown"
      />

      <div class="foot">
        <div class="foot-left">
          <el-tooltip content="当前版本暂不支持附件与图片上传" placement="top">
            <button class="icon-btn" type="button" disabled aria-label="上传附件（暂不支持）">
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7">
                <path d="M21.4 11.1 12.3 20a5.6 5.6 0 0 1-7.9-7.9l9.1-8.9a3.7 3.7 0 1 1 5.3 5.2l-9 8.9a1.9 1.9 0 0 1-2.7-2.6l8.2-8.1" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </el-tooltip>
          <span class="hint" :class="{ warn: overLimit || cooldownLeft > 0 || settling }">{{ hintText }}</span>
        </div>

        <div class="foot-right">
          <span class="counter" :class="{ warn: remaining <= 20 && remaining >= 0, full: overLimit }">
            {{ used }}/{{ maxLength }}
          </span>

          <button v-if="disabled" class="stop-btn" type="button" @click="emit('stop')">
            <svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor">
              <rect x="6" y="6" width="12" height="12" rx="2" />
            </svg>
            停止
          </button>

          <button v-else class="send-btn" type="button" :disabled="!canSend" @click="submit">
            <span>发送</span>
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9">
              <path d="M5 12h13M13 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </div>

    <p class="privacy">内部系统 · 会话仅保留在当前标签页，请勿录入患者身份信息等敏感数据</p>
  </div>
</template>

<style scoped>
.composer {
  padding: 0 28px 16px;
  max-width: 900px;
  margin: 0 auto;
  width: 100%;
}

.composer-box {
  background: var(--bg-white);
  border: 1px solid var(--line-200);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 10px 12px 8px;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.composer-box:focus-within {
  border-color: var(--brand-300);
  box-shadow: 0 0 0 3px rgba(31, 111, 92, 0.08);
}

.input {
  width: 100%;
  border: none;
  outline: none;
  resize: none;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.7;
  color: var(--ink-900);
  background: transparent;
  padding: 4px 4px 6px;
  min-height: 52px;
  max-height: 152px;
}

.input::placeholder {
  color: var(--ink-300);
}

.foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 6px;
  border-top: 1px solid var(--line-100);
}

.foot-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.icon-btn {
  width: 30px;
  height: 30px;
  border: 1px solid var(--line-200);
  border-radius: 8px;
  background: #fff;
  color: var(--ink-300);
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
}

.hint {
  font-size: 11.5px;
  color: var(--ink-300);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.hint.warn {
  color: var(--warn-700);
}

.foot-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
}

.counter {
  font-size: 11.5px;
  color: var(--ink-300);
  font-variant-numeric: tabular-nums;
}

.counter.warn {
  color: var(--warn-700);
}

.counter.full {
  color: var(--danger-700);
}

.send-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 16px;
  border: none;
  border-radius: 9px;
  background: var(--brand-700);
  color: #fff;
  font-size: 13px;
  font-weight: 500;
  transition: background 0.16s ease, transform 0.12s ease;
}

.send-btn:hover:not(:disabled) {
  background: var(--brand-800);
}

.send-btn:active:not(:disabled) {
  transform: translateY(1px);
}

.send-btn:disabled {
  background: #cdd8d5;
}

.stop-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--line-200);
  border-radius: 9px;
  background: #fff;
  color: var(--ink-700);
  font-size: 13px;
  transition: all 0.16s ease;
}

.stop-btn:hover {
  border-color: var(--danger-700);
  color: var(--danger-700);
  background: var(--danger-100);
}

.privacy {
  margin: 10px 2px 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--ink-300);
  text-align: center;
}
</style>
