/**
 * 全局导航守卫（与 router 实例解耦，便于单测直接调用）。
 *
 * 顺序固定：
 * 1. 会话权威在后端 → 首次导航先 `ensureSession`（只确认一次，失败降级匿名）；
 * 2. 公开页：已登录访问 `/login` 按角色送回 `/admin` 或 `/chat`；
 * 3. 未登录 → `/login?redirect=目标路径`（登录页消费该参数）；
 * 4. 强制改密 → 除 `/password` 外一律拦回；
 * 5. 角色 → 非 admin/maintainer 访问后台一律 `/chat`（有后台身份则 `/admin/403`）；
 * 6. 权限 → 缺当前页权限时回退到「第一条本人有权限的后台页」，都没有才 `/admin/403`。
 */
import type { NavigationGuardReturn, RouteLocationNormalized } from 'vue-router'

import { ADMIN_MENU } from '@/config/adminMenu'
import { useAuthStore } from '@/stores/auth'

export async function navigationGuard(to: RouteLocationNormalized): Promise<NavigationGuardReturn> {
  const auth = useAuthStore()
  await auth.ensureSession()

  if (to.meta.public) {
    if (auth.isLoggedIn && to.name === 'login') {
      return auth.canAccessAdmin() ? '/admin' : '/chat'
    }
    return true
  }

  if (!auth.isLoggedIn) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }

  // 强制改密：除改密页外一律拦到 /password
  if (auth.mustChangePassword && to.name !== 'password') {
    return { path: '/password' }
  }

  const denied = auth.canAccessAdmin() ? '/admin/403' : '/chat'
  const roles = to.meta.roles as string[] | undefined
  if (roles && auth.role && !roles.includes(auth.role)) {
    return denied
  }

  const permission = to.meta.permission as string | undefined
  if (permission && !auth.has(permission)) {
    // 有后台身份但缺这一项权限时，落到第一条他有权限的页面，而不是一进门就 403
    const fallback = ADMIN_MENU.find((item) => auth.has(item.permission))
    if (fallback && fallback.path !== to.path) return fallback.path
    return denied
  }

  return true
}
