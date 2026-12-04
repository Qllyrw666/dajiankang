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

export function renderMarkdown(text: string): string {
  return md.render(text ?? '')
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
