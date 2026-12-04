<script setup lang="ts">
import { computed } from 'vue'

import { STATUS_META } from '@/api/labels'
import type { AnswerStatus } from '@/api/types'

const props = withDefaults(
  defineProps<{
    status?: AnswerStatus | null
    degraded?: boolean
    size?: 'sm' | 'md'
  }>(),
  { status: null, degraded: false, size: 'sm' },
)

const meta = computed(() => (props.status ? STATUS_META[props.status] : null))
</script>

<template>
  <span v-if="meta" class="status-tag" :class="[meta.tone, size]" :title="meta.hint">
    <i class="dot" />
    {{ meta.label }}
  </span>
  <span v-if="degraded" class="status-tag warn" :class="size" title="部分依赖不可用，回答已降级">
    降级
  </span>
</template>

<style scoped>
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-weight: 500;
  white-space: nowrap;
}

.status-tag.sm {
  font-size: 11px;
  padding: 2px 8px;
}

.status-tag.md {
  font-size: 12px;
  padding: 3px 10px;
}

.status-tag .dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}

.status-tag.ok {
  color: var(--brand-700);
  background: var(--brand-100);
  border-color: var(--brand-200);
}

.status-tag.warn {
  color: var(--warn-700);
  background: var(--warn-100);
  border-color: var(--warn-300);
}

.status-tag.muted {
  color: var(--ink-500);
  background: #f1f4f3;
  border-color: var(--line-200);
}
</style>
