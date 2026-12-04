/**
 * 标签驱动：启动时拉 `GET /api/v1/meta`，拉不到就用 `labels.json` 兜底。
 * 组件只通过本 store 取标签，不再各自维护映射表。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

import {
  DEFAULT_MAX_QUESTION_LENGTH,
  FALLBACK_QUERY_TYPES,
  FALLBACK_RELIABILITY,
  FALLBACK_SOURCES,
  RELIABILITY_TONE,
} from '@/api/labels'
import { fetchMeta } from '@/api/qa'

function toMap(items: { value: string; label: string }[] | undefined, fallback: Record<string, string>): Record<string, string> {
  if (!items?.length) return { ...fallback }
  return items.reduce<Record<string, string>>((acc, item) => {
    acc[item.value] = item.label
    return acc
  }, {})
}

export const useMetaStore = defineStore('meta', () => {
  const queryTypes = ref<Record<string, string>>({ ...FALLBACK_QUERY_TYPES })
  const sources = ref<Record<string, string>>({ ...FALLBACK_SOURCES })
  const reliabilities = ref<Record<string, string>>({ ...FALLBACK_RELIABILITY })
  const maxQuestionLength = ref(DEFAULT_MAX_QUESTION_LENGTH)
  const disclaimer = ref('')
  /** 会话记忆是否装配；真实后端默认关闭，前端据此跳过 /sessions 的 404 探测 */
  const memoryEnabled = ref(false)
  /** 非关键依赖：不再由前端硬编码，避免 UI 与 /health 各说一套 */
  const optionalDependencies = ref<string[]>(['cache'])
  const source = ref<'fallback' | 'server'>('fallback')
  let loading: Promise<void> | null = null

  const reliabilityTones = RELIABILITY_TONE

  async function load(): Promise<void> {
    if (source.value === 'server') return
    if (loading) return loading
    loading = (async () => {
      try {
        const meta = await fetchMeta()
        queryTypes.value = toMap(meta.query_types, FALLBACK_QUERY_TYPES)
        sources.value = toMap(meta.sources, FALLBACK_SOURCES)
        reliabilities.value = toMap(meta.reliability_levels, FALLBACK_RELIABILITY)
        maxQuestionLength.value = meta.max_question_length || DEFAULT_MAX_QUESTION_LENGTH
        disclaimer.value = meta.disclaimer || ''
        memoryEnabled.value = Boolean(meta.conversation_memory)
        optionalDependencies.value = Array.isArray(meta.optional_dependencies)
          ? meta.optional_dependencies
          : ['cache']
        source.value = 'server'
      } catch {
        // 后端未升级 / 不可达：保留兜底表，页面照常可用
        source.value = 'fallback'
      } finally {
        loading = null
      }
    })()
    return loading
  }

  /** 开放式问题没有 query_type，不能笼统叫「未识别」 */
  function queryTypeLabel(value: string | null | undefined, evidenceCount = 0): string {
    if (!value) return evidenceCount > 0 ? '开放式检索' : '未识别'
    return queryTypes.value[value] ?? value
  }

  function sourceLabel(value: string): string {
    return sources.value[value] ?? value
  }

  function reliabilityLabel(value: string | null | undefined): string | null {
    if (!value) return null
    return reliabilities.value[value] ?? value
  }

  function reliabilityTone(value: string | null | undefined): string {
    if (!value) return 'muted'
    return RELIABILITY_TONE[value] ?? 'muted'
  }

  return {
    queryTypes,
    sources,
    reliabilities,
    maxQuestionLength,
    disclaimer,
    memoryEnabled,
    optionalDependencies,
    source,
    reliabilityTones,
    load,
    queryTypeLabel,
    sourceLabel,
    reliabilityLabel,
    reliabilityTone,
  }
})
