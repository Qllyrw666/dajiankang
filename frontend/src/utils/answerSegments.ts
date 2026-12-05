/**
 * 回答分段：把一篇 Markdown 回答按「语义段」切开，供「整段快捷复制」使用。
 *
 * 设计约束（改动前请先读）：
 * 1. 纯函数，只依赖 `./markdown`，**不 import store / vue / `@/` 运行时代码**，
 *    这样 vitest 与裸 node 都能直接跑；`AnswerStatus` 只做类型引用，会被完全擦除。
 * 2. 分段是渲染期派生，不落库、不进 store，因此历史会话无需迁移。
 * 3. 规则必须是**全序**的（R1 → R7 → R2 → R3 → R4 → R5 → R6），
 *    否则同一块会被多条规则争抢，规则表与验收用例就会脱钩。
 * 4. 解析失败一律降级为「单段 = 全文」，绝不允许回答变空白。
 *
 * 规则来源是后端 prompt 的回答结构（`ANSWER_SYSTEM`：结论 + 3~6 个加粗要点 + 就医信号），
 * 以及 `Answer.render()` 的拼接顺序（正文 + `提示：{notice}` + disclaimer）。
 */
import type { AnswerStatus } from '@/api/types'

import { parseMarkdown, renderMarkdown, toAnswerText } from './markdown'
import type { MarkdownToken } from './markdown'

export type SegmentKind = 'lead' | 'section' | 'notice' | 'disclaimer' | 'plain'

export type SegmentFallback = 'empty' | 'too-many' | 'parse-error' | null

export interface AnswerSegment {
  index: number
  kind: SegmentKind
  /** 只有真的小标题才有值；不要用兜底名污染 aria-label */
  title: string | null
  /** 下拉与 toast 的显示名 */
  label: string
  /** 原始 Markdown 切片（「复制为 Markdown」用） */
  raw: string
  html: string
  text: string
}

export interface SegmentResult {
  segments: AnswerSegment[]
  /** 注意：不要叫 degraded，`ChatMessage.degraded` 是后端服务降级语义 */
  fallbackReason: SegmentFallback
}

export interface SegmentCtx {
  disclaimer?: string
  notices?: string[]
  status?: AnswerStatus | null
}

export interface SegmentDeps {
  parse?: (text: string) => MarkdownToken[]
  render?: (text: string) => string
}

/** 段数上限：prompt 允许 3~6 个要点，正常区间 2~8；超过说明结构已崩，宁可失去分段 */
const MAX_SEGMENTS = 12
/** R3：引导句作标题的最小长度（`资料显示` = 4 字） */
const MIN_TITLE_CHARS = 4
/** R4 闸 1：列表后的段落达到这个长度才值得独立成段 */
const MIN_TAIL_CHARS = 20
/** R4 闸 2：回指词（只拦「收拾上面那个列表」的收尾句，`因此/所以/此外` 是开新话题，不拦） */
const ANAPHORA = ['以上', '上述', '综上', '总的来说', '总之', '这些', '前文', '前述']

const R3_NEXT = new Set(['bullet_list_open', 'ordered_list_open', 'table_open', 'fence'])
const R4_PREV = new Set([
  'bullet_list_open',
  'ordered_list_open',
  'table_open',
  'fence',
  'blockquote_open',
])
const LIST_BLOCK = new Set(['bullet_list_open', 'ordered_list_open', 'table_open'])

const DISCLAIMER_RE = /^(本回答|以上内容|本文)[\s\S]{0,40}(不构成|不能替代|仅供参考)/
const NOTICE_PREFIX_RE = /^提示：/
const NOTICE_HINT_RE = /依据|参考|事实/
const GUIDE_END_RE = /[：:]$/

interface BlockInfo {
  /** 源码起始行 */
  start: number
  type: string
  text: string
  inline: MarkdownToken | null
}

interface Draft {
  start: number
  kind: SegmentKind
  title: string | null
  hasList: boolean
}

/** 只取顶层块：内部 token（段内 paragraph、列表项、表格行）不参与切段 */
function collectBlocks(tokens: MarkdownToken[]): BlockInfo[] {
  const blocks: BlockInfo[] = []
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i]
    if (token.level !== 0 || !token.map) continue
    const block: BlockInfo = { start: token.map[0], type: token.type, text: '', inline: null }
    if (token.type === 'paragraph_open' || token.type === 'heading_open') {
      const inline = tokens[i + 1]
      if (inline && inline.type === 'inline') {
        block.inline = inline
        block.text = inline.content
      }
    }
    blocks.push(block)
  }
  return blocks
}

/**
 * R2：段落是否呈「加粗小标题」形态。
 *
 * 只认正向白名单（strong 之后的剩余内容为空 / softbreak / 空白 / 冒号），
 * 不做覆盖率阈值、不做「为主/是/需」这类负向词表——词表永远列不全，
 * 而白名单能把 `**休息、补液**为主，…` 这类强调稳定判回普通段落。
 */
function strongHeading(inline: MarkdownToken | null): string | null {
  if (!inline) return null
  const children = inline.children ?? []
  const startIndex = children.findIndex(
    (child) => !(child.type === 'text' && !child.content.trim()),
  )
  if (startIndex < 0) return null
  if (children[startIndex].type !== 'strong_open') return null

  let depth = 0
  let closeIndex = -1
  for (let i = startIndex; i < children.length; i += 1) {
    const type = children[i].type
    if (type === 'strong_open') depth += 1
    else if (type === 'strong_close') {
      depth -= 1
      if (depth === 0) {
        closeIndex = i
        break
      }
    }
  }
  if (closeIndex < 0) return null

  const title = children
    .slice(startIndex + 1, closeIndex)
    .map((child) => child.content)
    .join('')
    .trim()
  if (!title || title.length > 20) return null

  // 注意：`breaks: true` 下 markdown-it 会在 strong 两侧各插一个空 text token，
  // 所以尾部必须跳过空 text 再判，否则「整段只有加粗」会被误判成普通段落。
  for (let i = closeIndex + 1; i < children.length; i += 1) {
    const tail = children[i]
    if (tail.type === 'text' && !tail.content) continue
    if (tail.type === 'softbreak' || tail.type === 'hardbreak') return title // **标题**\n正文
    if (tail.type !== 'text') return null
    if (/^\s/.test(tail.content)) return title // **标题** 正文
    if (/^[：:]/.test(tail.content)) return title // **标题**：正文
    return null
  }
  return title // 整段就是 **标题**
}

function startsWithAnaphora(text: string): boolean {
  return ANAPHORA.some((word) => text.startsWith(word))
}

/**
 * 标题清理：真实回答常写成 `**先给结论：**`，冒号会跟着进 label。
 * 只去掉结尾冒号与多余空白，正文里的冒号不动。
 */
function cleanTitle(text: string): string {
  return text.replace(/[：:,，。；;]+$/, '').trim()
}

interface Boundary {
  kind: SegmentKind
  title: string | null
}

/** 全序判定：R1 → R7 → R2 → R3 → R4（R5/R6 由「返回 null 即追加」表达） */
function decideBoundary(
  block: BlockInfo,
  prev: BlockInfo | null,
  next: BlockInfo | null,
  isLast: boolean,
  ctx: SegmentCtx,
): Boundary | null {
  const text = block.text.trim()

  // R1 标题
  if (block.type === 'heading_open' && text) {
    return { kind: 'section', title: cleanTitle(text) }
  }

  // R7 声明 / 提示：强制成段，且必须先于 R3/R4，否则会被结构规则争抢
  if (text) {
    const disclaimer = (ctx.disclaimer ?? '').trim()
    const noticeHit = (ctx.notices ?? []).some((notice) => `提示：${notice}`.trim() === text)
    if (disclaimer && text === disclaimer) return { kind: 'disclaimer', title: null }
    // 末块 + 正则：配置改过文案、`/meta` 未到达、历史会话都能切出声明段
    if (isLast && DISCLAIMER_RE.test(text)) return { kind: 'disclaimer', title: null }
    if (noticeHit) return { kind: 'notice', title: null }
    if (NOTICE_PREFIX_RE.test(text) && text.length < 60 && NOTICE_HINT_RE.test(text)) {
      return { kind: 'notice', title: null }
    }
  }

  // R2 加粗小标题
  if (block.type === 'paragraph_open') {
    const strong = strongHeading(block.inline)
    if (strong) return { kind: 'section', title: cleanTitle(strong) }
  }

  // R3 冒号引导句 + 紧邻列表/表格/代码块
  if (block.type === 'paragraph_open' && GUIDE_END_RE.test(text) && next && R3_NEXT.has(next.type)) {
    const title = cleanTitle(text)
    return title.length >= MIN_TITLE_CHARS
      ? { kind: 'section', title }
      : { kind: 'plain', title: null }
  }

  // R4 列表/表格后的新段落（双闸：长度 + 非回指）
  if (block.type === 'paragraph_open' && prev && R4_PREV.has(prev.type)) {
    if (text.length >= MIN_TAIL_CHARS && !startsWithAnaphora(text)) {
      return { kind: 'plain', title: null }
    }
  }

  return null
}

/** 首分句作显示名；不足 6 字（如「因此」）顺延并入下一分句，避免无信息量标签 */
function firstClauseLabel(text: string): string {
  const compact = text.replace(/\s+/g, ' ').trim()
  if (!compact) return '段落'
  const clauses = compact
    .split(/[，。；：、\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  if (!clauses.length) return truncate(compact)
  let label = clauses[0]
  if (label.length < 6 && clauses[1]) label = `${clauses[0]}，${clauses[1]}`
  return truncate(label)
}

function truncate(text: string): string {
  return text.length > 14 ? `${text.slice(0, 14)}…` : text
}

function resolveLabel(segment: AnswerSegment, isFirst: boolean, ctx: SegmentCtx, hasList: boolean): string {
  if (segment.title) return segment.title
  if (segment.kind === 'notice') return '提示'
  if (segment.kind === 'disclaimer') return '免责声明'
  if (isFirst) return ctx.status === 'ok' ? '概述' : '说明'
  if (hasList) return '要点'
  return firstClauseLabel(segment.text)
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** 兜底：单段 = 全文。复制能力不受影响，只失去分段下拉 */
function fallbackResult(
  markdown: string,
  render: (text: string) => string,
  parse: (text: string) => MarkdownToken[],
  reason: SegmentFallback,
): SegmentResult {
  const raw = markdown.trimEnd()
  let html = ''
  try {
    html = render(raw)
  } catch {
    html = ''
  }
  if (!html.trim()) html = `<p>${escapeHtml(raw)}</p>`
  let text = raw
  try {
    text = toAnswerText(parse(raw)) || raw
  } catch {
    text = raw
  }
  return {
    segments: [{ index: 0, kind: 'plain', title: null, label: '回答', raw, html, text }],
    fallbackReason: reason,
  }
}

export function parseAnswerSegments(
  markdown: string,
  ctx: SegmentCtx = {},
  deps: SegmentDeps = {},
): SegmentResult {
  const source = markdown ?? ''
  if (!source.trim()) return { segments: [], fallbackReason: 'empty' }

  const parse = deps.parse ?? parseMarkdown
  const render = deps.render ?? renderMarkdown

  try {
    const lines = source.split(/\r?\n/)
    const blocks = collectBlocks(parse(source))
    if (!blocks.length) return fallbackResult(source, render, parse, 'parse-error')

    // ---- 切段：全序规则逐块判定 ----
    const drafts: Draft[] = []
    // 首块必须先建立段，否则「开头的普通段落」会被整段丢掉
    const first = blocks[0]
    const firstBoundary = decideBoundary(first, null, blocks[1] ?? null, blocks.length === 1, ctx)
    let current: Draft = {
      start: first.start,
      kind: firstBoundary?.kind ?? 'plain',
      title: firstBoundary?.title ?? null,
      hasList: LIST_BLOCK.has(first.type) || first.type === 'fence',
    }

    for (let index = 1; index < blocks.length; index += 1) {
      const block = blocks[index]
      const boundary = decideBoundary(
        block,
        blocks[index - 1],
        blocks[index + 1] ?? null,
        index === blocks.length - 1,
        ctx,
      )
      if (boundary) {
        drafts.push(current)
        current = { start: block.start, kind: boundary.kind, title: boundary.title, hasList: false }
      }
      if (LIST_BLOCK.has(block.type) || block.type === 'fence') current.hasList = true
    }
    drafts.push(current)

    // ---- 切片 + 渲染：右界取「下一段起点行」，跨块空行与 hr 不会漏 ----
    const built: Array<AnswerSegment & { hasList: boolean }> = []
    drafts.forEach((draft, index) => {
      const endLine = drafts[index + 1]?.start ?? lines.length
      const raw = lines.slice(draft.start, endLine).join('\n').trimEnd()
      if (!raw.trim()) return
      const text = toAnswerText(parse(raw)) || raw
      built.push({
        index: built.length,
        kind: draft.kind,
        title: draft.title,
        label: '',
        raw,
        html: render(raw),
        text,
        hasList: draft.hasList,
      })
    })

    if (!built.length) return fallbackResult(source, render, parse, 'parse-error')
    if (built.length > MAX_SEGMENTS) return fallbackResult(source, render, parse, 'too-many')

    const segments = built.map((segment, index) => {
      const isFirst = index === 0
      const kind: SegmentKind =
        isFirst && segment.kind === 'plain' && !segment.title ? 'lead' : segment.kind
      const normalized: AnswerSegment = { ...segment, index, kind }
      return { ...normalized, label: resolveLabel(normalized, isFirst, ctx, segment.hasList) }
    })

    return { segments, fallbackReason: null }
  } catch {
    return fallbackResult(source, render, parse, 'parse-error')
  }
}
