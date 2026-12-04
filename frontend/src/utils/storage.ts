/** 带异常兜底的存储读写（隐私模式 / 配额满时不影响主流程） */

export const CHAT_STORAGE_KEY = 'xinglin.chat.sessions.v2'
const LEGACY_CHAT_KEY = 'xinglin.chat.sessions.v1'

export function readJSON<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key)
    return raw ? (JSON.parse(raw) as T) : fallback
  } catch {
    return fallback
  }
}

export function writeJSON(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // 忽略写入失败
  }
}

export function removeKey(key: string): void {
  try {
    localStorage.removeItem(key)
  } catch {
    // 忽略
  }
}

/**
 * 会话正文只进 sessionStorage：
 * - 刷新本标签页仍可回看（体验不变）；
 * - 关闭标签页即清除，共用办公电脑上不残留同事问过的病情（FR-041 隐私口径）。
 */
export function readSessionJSON<T>(key: string, fallback: T): T {
  try {
    const raw = sessionStorage.getItem(key)
    return raw ? (JSON.parse(raw) as T) : fallback
  } catch {
    return fallback
  }
}

export function writeSessionJSON(key: string, value: unknown): void {
  try {
    sessionStorage.setItem(key, JSON.stringify(value))
  } catch {
    // 忽略写入失败
  }
}

/** 退出登录 / 清理时调用：连旧版 localStorage 的会话一并清掉 */
export function clearChatStorage(): void {
  try {
    sessionStorage.removeItem(CHAT_STORAGE_KEY)
  } catch {
    // 忽略
  }
  removeKey(LEGACY_CHAT_KEY)
  removeKey(CHAT_STORAGE_KEY)
}

export function uid(prefix = 'm'): string {
  return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
}

/** 相对时间：刚刚 / n 分钟前 / n 小时前 / MM-DD */
export function formatRelative(timestamp: number): string {
  const diff = Date.now() - timestamp
  if (diff < 60_000) return '刚刚'
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  const date = new Date(timestamp)
  return `${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}
