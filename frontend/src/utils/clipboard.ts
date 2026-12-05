/**
 * 复制入口：全文复制与分段复制共用同一套降级链，避免两个按钮粘出两种格式。
 *
 * 降级顺序：
 * 1. `navigator.clipboard.write`（可同时写 text/plain + text/html，粘到 Word/飞书保留格式）；
 * 2. `navigator.clipboard.writeText`；
 * 3. `document.execCommand('copy')`（非安全上下文 / 内网 http 部署时唯一可用路径）。
 *
 * 注意：非安全上下文下 `navigator.clipboard` 是 `undefined` 而不是 reject，
 * 所以必须先判 `window.isSecureContext`，不能只 try/catch。
 */

function legacyCopy(text: string): boolean {
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.top = '-1000px'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}

export async function copyText(text: string): Promise<boolean> {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 权限被拒 / 浏览器策略：继续走 execCommand
    }
  }
  return legacyCopy(text)
}

/** 富文本复制（P2 预留）：不支持 ClipboardItem 时自动回落为纯文本 */
export async function copyRichText(text: string, html: string): Promise<boolean> {
  if (window.isSecureContext && navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
    try {
      await navigator.clipboard.write([
        new ClipboardItem({
          'text/plain': new Blob([text], { type: 'text/plain' }),
          'text/html': new Blob([html], { type: 'text/html' }),
        }),
      ])
      return true
    } catch {
      // 回落
    }
  }
  return copyText(text)
}
