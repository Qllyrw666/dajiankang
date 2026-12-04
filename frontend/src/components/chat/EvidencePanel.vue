<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import type { ChatMessage } from '@/api/types'
import { useMetaStore } from '@/stores/meta'

import StatusTag from './StatusTag.vue'

const props = defineProps<{ message: ChatMessage | null; latestFailed?: boolean }>()

const meta = useMetaStore()
const expanded = ref(false)

watch(
  () => props.message?.id,
  () => {
    expanded.value = false
  },
)

const queryTypeLabel = computed(() =>
  meta.queryTypeLabel(props.message?.queryType, props.message?.evidenceCount ?? 0),
)

const sourceList = computed(() =>
  (props.message?.sources ?? []).map((item) => ({ key: item, label: meta.sourceLabel(item) })),
)

const reliabilityLabel = computed(() => meta.reliabilityLabel(props.message?.reliability))
const reliabilityTone = computed(() => meta.reliabilityTone(props.message?.reliability))

const evidenceItems = computed(() => props.message?.evidence ?? [])
const visibleEvidence = computed(() =>
  expanded.value ? evidenceItems.value : evidenceItems.value.slice(0, 3),
)
const hasMore = computed(() => evidenceItems.value.length > 3)

async function copyRequestId(): Promise<void> {
  const rid = props.message?.requestId
  if (!rid) return
  try {
    await navigator.clipboard.writeText(rid)
    ElMessage.success('request_id 已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择')
  }
}
</script>

<template>
  <aside class="panel">
    <div class="panel-head">
      <h3>回答依据</h3>
      <span class="panel-sub">Evidence</span>
    </div>

    <div v-if="!message" class="panel-empty">
      <div class="empty-icon">
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6">
          <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H10l2 2h6.5A1.5 1.5 0 0 1 20 7.5v10A1.5 1.5 0 0 1 18.5 19h-13A1.5 1.5 0 0 1 4 17.5v-12Z" stroke-linejoin="round" />
          <path d="M8.5 12h7M8.5 15h4.5" stroke-linecap="round" />
        </svg>
      </div>
      <p>回答完成后，这里会显示</p>
      <ul>
        <li>命中来源（知识图谱 / 医学文献）</li>
        <li>依据条数与可靠度</li>
        <li>可读的依据片段</li>
        <li>request_id 便于问题排查</li>
      </ul>
    </div>

    <div v-else class="panel-body">
      <p v-if="latestFailed" class="fail-note">
        最近一次提问未成功，以下保留上一次有效回答的依据。
      </p>

      <section class="block">
        <h4>回答状态</h4>
        <div class="status-row">
          <StatusTag v-if="message.status" :status="message.status" :degraded="message.degraded" size="md" />
          <span v-if="reliabilityLabel" class="reliability" :class="reliabilityTone">
            {{ reliabilityLabel }}
          </span>
        </div>
        <dl class="kv">
          <div>
            <dt>问题类型</dt>
            <dd>{{ queryTypeLabel }}</dd>
          </div>
          <div>
            <dt>耗时</dt>
            <dd>{{ message.elapsedMs ? `${(message.elapsedMs / 1000).toFixed(1)} 秒` : '—' }}</dd>
          </div>
        </dl>
      </section>

      <section class="block">
        <h4>依据统计</h4>
        <div class="evidence-count">
          <strong>{{ message.evidenceCount ?? 0 }}</strong>
          <span>条依据</span>
        </div>
        <div class="sources">
          <span v-if="!sourceList.length" class="source muted">无来源</span>
          <span v-for="source in sourceList" :key="source.key" class="source">
            {{ source.label }}
          </span>
        </div>
        <p
          v-if="(message.evidenceCount ?? 0) > 0 && !evidenceItems.length"
          class="evidence-hint"
        >
          当前接口未返回可读片段（后端需升级至支持 include_evidence）。
        </p>
      </section>

      <section v-if="evidenceItems.length" class="block">
        <h4>依据片段</h4>
        <ul class="evidence-list">
          <li v-for="(item, index) in visibleEvidence" :key="`${item.source_name}-${index}`" class="evidence-item">
            <div class="evidence-head">
              <span class="source-tag">{{ meta.sourceLabel(item.source_type) }}</span>
              <span class="evidence-name" :title="item.source_name">{{ item.source_name }}</span>
            </div>
            <p class="evidence-excerpt">{{ item.excerpt }}</p>
          </li>
        </ul>
        <button v-if="hasMore" class="expand" type="button" @click="expanded = !expanded">
          {{ expanded ? '收起' : `展开全部 ${evidenceItems.length} 条` }}
        </button>
      </section>

      <section class="block">
        <h4>请求追踪</h4>
        <div class="rid-box">
          <code>{{ message.requestId || '—' }}</code>
          <button v-if="message.requestId" class="copy" type="button" @click="copyRequestId">
            复制
          </button>
        </div>
        <p class="rid-hint">反馈问题时请提供该编号，便于系统维护人员定位链路。</p>
      </section>
    </div>

    <div class="panel-foot">
      依据来自只读知识图谱与本地医学文献库，不对外写入，不返回内部技术细节。
    </div>
  </aside>
</template>

<style scoped>
.panel {
  width: 320px;
  flex: none;
  background: var(--bg-panel);
  border-left: 1px solid var(--line-200);
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.panel-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 18px 20px 12px;
}

.panel-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
}

.panel-sub {
  font-size: 10.5px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--ink-300);
}

.panel-empty {
  flex: 1;
  padding: 24px 22px;
}

.empty-icon {
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: var(--brand-100);
  color: var(--brand-700);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 12px;
}

.panel-empty p {
  margin: 0 0 10px;
  font-size: 12.5px;
  color: var(--ink-500);
}

.panel-empty ul {
  margin: 0;
  padding-left: 16px;
  font-size: 11.5px;
  line-height: 1.9;
  color: var(--ink-400);
}

.panel-body {
  flex: 1;
  overflow-y: auto;
  padding: 0 20px 16px;
}

.fail-note {
  margin: 0 0 4px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--warn-100);
  border: 1px solid var(--warn-300);
  color: var(--warn-700);
  font-size: 11px;
  line-height: 1.6;
}

.block {
  padding: 14px 0;
  border-top: 1px solid var(--line-100);
}

.block:first-child {
  border-top: none;
  padding-top: 4px;
}

.block h4 {
  margin: 0 0 10px;
  font-size: 11.5px;
  font-weight: 500;
  color: var(--ink-400);
  letter-spacing: 0.02em;
}

.status-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.reliability {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line-200);
  color: var(--ink-500);
  background: #fff;
}

.reliability.ok {
  color: var(--brand-700);
  border-color: var(--brand-200);
  background: var(--brand-100);
}

.reliability.warn {
  color: var(--warn-700);
  border-color: var(--warn-300);
  background: var(--warn-100);
}

.kv {
  margin: 12px 0 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.kv div {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
}

.kv dt {
  color: var(--ink-400);
}

.kv dd {
  margin: 0;
  color: var(--ink-900);
  font-weight: 500;
}

.evidence-count {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.evidence-count strong {
  font-size: 26px;
  font-weight: 600;
  color: var(--brand-700);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.evidence-count span {
  font-size: 11.5px;
  color: var(--ink-400);
}

.sources {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.source {
  font-size: 11px;
  padding: 3px 9px;
  border-radius: 999px;
  background: #fff;
  border: 1px solid var(--line-200);
  color: var(--ink-700);
}

.source.muted {
  color: var(--ink-300);
}

.evidence-hint {
  margin: 10px 0 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--ink-300);
}

.evidence-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.evidence-item {
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: var(--radius-sm);
  padding: 9px 10px;
}

.evidence-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.source-tag {
  flex: none;
  font-size: 10px;
  color: var(--brand-700);
  background: var(--brand-100);
  border: 1px solid var(--brand-200);
  border-radius: 5px;
  padding: 1px 6px;
}

.evidence-name {
  font-size: 11px;
  color: var(--ink-500);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.evidence-excerpt {
  margin: 6px 0 0;
  font-size: 11.5px;
  line-height: 1.7;
  color: var(--ink-700);
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.expand {
  margin-top: 8px;
  border: none;
  background: none;
  padding: 0;
  font-size: 11px;
  color: var(--brand-600);
}

.expand:hover {
  text-decoration: underline;
}

.rid-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
}

.rid-box code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px;
  color: var(--ink-700);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.copy {
  border: none;
  background: none;
  font-size: 11px;
  color: var(--brand-600);
  flex: none;
}

.copy:hover {
  text-decoration: underline;
}

.rid-hint {
  margin: 8px 0 0;
  font-size: 10.5px;
  line-height: 1.6;
  color: var(--ink-300);
}

.panel-foot {
  border-top: 1px solid var(--line-200);
  padding: 12px 20px;
  font-size: 10.5px;
  line-height: 1.6;
  color: var(--ink-300);
}
</style>
