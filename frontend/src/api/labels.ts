/**
 * 标签口径。
 *
 * 唯一真源是后端 `GET /api/v1/meta`；本文件只提供**离线兜底**，
 * 用于后端未升级 / 网络抖动时不至于把枚举值直接暴露给用户。
 * `labels.json` 与 `domain/enums.py` 的一致性由
 * `tests/unit/test_frontend_labels.py` 锁定。
 */
import raw from './labels.json'
import type { AnswerStatus } from './types'

export const FALLBACK_QUERY_TYPES: Record<string, string> = raw.query_types
export const FALLBACK_SOURCES: Record<string, string> = raw.sources
export const FALLBACK_RELIABILITY: Record<string, string> = raw.reliability_levels

export const DEFAULT_MAX_QUESTION_LENGTH = 200

/** 回答状态是前端展示语义，不属于后端枚举（避免把 4 种状态说成 6 种） */
export const STATUS_META: Record<AnswerStatus, { label: string; tone: string; hint: string }> = {
  ok: { label: '回答正常', tone: 'ok', hint: '检索到可用依据并生成回答' },
  insufficient_evidence: {
    label: '依据不足',
    tone: 'warn',
    hint: '资料中未找到充分依据，内容仅供参考',
  },
  no_result: { label: '未找到结果', tone: 'muted', hint: '知识库与文献库中无匹配内容' },
  fallback: { label: '降级回答', tone: 'warn', hint: '依赖不可用，已切换到模板兜底回答' },
  service_unavailable: { label: '服务不可用', tone: 'muted', hint: '依赖服务异常' },
  rejected: { label: '已拒绝', tone: 'muted', hint: '问题包含不被允许的操作请求' },
}

/** 可靠性等级的展示色：unknown 必须表达「未校验」，不能暗示「无依据」 */
export const RELIABILITY_TONE: Record<string, string> = {
  supported: 'ok',
  partially_supported: 'warn',
  unsupported: 'muted',
  unknown: 'muted',
}
