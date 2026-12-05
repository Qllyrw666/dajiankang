/**
 * 回答渲染：LLM 提示词明确允许「加粗小标题」，因此必须按 Markdown 渲染，
 * 否则页面上会直接出现 `**`。
 *
 * 安全边界：`html: false` 让原始 HTML 全部转义；`linkify: false` 不自动识别 URL；
 * 并禁用 image / link / html 规则，避免回答中出现外链跳转或远程图片请求
 * （远程图片会泄露内网访问痕迹，且可能被用作追踪像素）。
 */
import MarkdownIt from 'markdown-it'

const md = new MarkdownIt({
  html: false,
  linkify: false,
  breaks: true,
  typographer: false,
})

md.disable(['image', 'link', 'html_inline', 'html_block'])

/**
 * 结构化 token 视图：`markdown-it` 的 Token 结构上兼容它。
 *
 * 只用结构化接口而不 import `markdown-it` 的 Token 类型，是为了让
 * `answerSegments.ts` 在纯 node / vitest 环境下不需要额外类型路径，
 * 也避免 `markdown-it@15` 与 `@types/markdown-it@14` 的版本错配外溢。
 */
export interface MarkdownToken {
  type: string
  tag: string
  level: number
  /** 源码行范围 `[lineBegin, lineEnd)`；块级 token 才有 */
  map: [number, number] | null
  content: string
  children: MarkdownToken[] | null
  attrs: Array<[string, string]> | null
  markup: string
  info: string
}

export function renderMarkdown(text: string): string {
  return md.render(text ?? '')
}

/** 只解析不渲染：分段需要 token 的 `map`（源码行号）来精确切片 */
export function parseMarkdown(text: string): MarkdownToken[] {
  return md.parse(text ?? '', {}) as unknown as MarkdownToken[]
}

/** inline token → 纯文本（去记号、保留换行） */
function inlineText(token: MarkdownToken | undefined): string {
  if (!token || token.type !== 'inline') return ''
  const children = token.children ?? []
  let out = ''
  for (const child of children) {
    switch (child.type) {
      case 'text':
      case 'code_inline':
        out += child.content
        break
      case 'softbreak':
      case 'hardbreak':
        out += '\n'
        break
      default:
        // strong / em / s / link 等只丢记号，内容已由 text 子节点给出
        break
    }
  }
  return out
}

function listStart(token: MarkdownToken): number {
  const attrs = token.attrs ?? []
  const found = attrs.find(([name]) => name === 'start')
  const value = found ? Number(found[1]) : Number.NaN
  return Number.isFinite(value) && value > 0 ? value : 1
}

/**
 * 复制用纯文本：由 token 生成，**不对 raw 跑正则**。
 *
 * 正则版本会在嵌套列表上抹平缩进、在表格 cell 内含 `|` 时错列、
 * 在代码块里误删 `**`；这里按 token 类型逐条落到文本形态。
 */
export function toAnswerText(tokens: MarkdownToken[]): string {
  const blocks: string[] = []
  const listStack: Array<{ ordered: boolean; counter: number }> = []
  let listLines: string[] = []
  let itemPrefix: string | null = null
  let tableRows: string[] = []
  let tableCells: string[] = []
  let inTable = false
  let quoteDepth = 0

  const flushList = (): void => {
    if (!listLines.length) return
    blocks.push(listLines.join('\n'))
    listLines = []
  }

  const indentOf = (level: number): string => '  '.repeat(Math.max(0, level))
  const currentIndent = (): string => indentOf(listStack.length - 1)

  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i]

    switch (token.type) {
      case 'bullet_list_open':
        listStack.push({ ordered: false, counter: 0 })
        break
      case 'ordered_list_open':
        listStack.push({ ordered: true, counter: listStart(token) })
        break
      case 'bullet_list_close':
      case 'ordered_list_close':
        listStack.pop()
        if (!listStack.length) flushList()
        break
      case 'list_item_open': {
        const top = listStack[listStack.length - 1]
        const marker = top && top.ordered ? `${top.counter++}. ` : '· '
        itemPrefix = currentIndent() + marker
        break
      }
      case 'list_item_close':
        itemPrefix = null
        break
      case 'blockquote_open':
        quoteDepth += 1
        break
      case 'blockquote_close':
        quoteDepth = Math.max(0, quoteDepth - 1)
        break
      case 'table_open':
        inTable = true
        tableRows = []
        break
      case 'table_close':
        inTable = false
        if (tableRows.length) blocks.push(tableRows.join('\n'))
        tableRows = []
        break
      case 'tr_open':
        tableCells = []
        break
      case 'tr_close':
        tableRows.push(tableCells.join(' | '))
        tableCells = []
        break
      case 'heading_open':
      case 'paragraph_open': {
        const text = inlineText(tokens[i + 1])
        i += 1 // 跳过 inline，避免重复处理
        if (!text.trim()) break
        const lines = text.split('\n')
        if (inTable) {
          tableCells.push(lines.join(' '))
          break
        }
        if (listStack.length && itemPrefix !== null) {
          listLines.push(itemPrefix + lines[0])
          for (const extra of lines.slice(1)) listLines.push(currentIndent() + '  ' + extra)
          itemPrefix = null
          break
        }
        if (listStack.length) {
          for (const line of lines) listLines.push(currentIndent() + '  ' + line)
          break
        }
        if (quoteDepth > 0) {
          blocks.push(lines.map((line) => `  ${line}`).join('\n'))
          break
        }
        blocks.push(lines.join('\n'))
        break
      }
      case 'inline':
        // 表格 cell 里的 inline（没有 paragraph_open 包裹）
        if (inTable) {
          const text = inlineText(token).replace(/\n/g, ' ').trim()
          if (text) tableCells.push(text)
        }
        break
      case 'fence':
      case 'code_block':
        blocks.push(token.content.trimEnd())
        break
      default:
        break
    }
  }

  flushList()
  return blocks.filter((block) => block.trim()).join('\n\n').trim()
}

/** 复制用纯文本：去掉 Markdown 记号，避免用户粘贴到文档里看到 `**` */
export function toPlainText(text: string): string {
  return (text ?? '')
    .replace(/```[\s\S]*?```/g, (block) => block.replace(/```[a-zA-Z]*\n?/g, ''))
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/__(.+?)__/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/^\s*\d+\.\s+/gm, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .trim()
}
