/**
 * 路由守卫单测（后台 A1~A6）。
 *
 * 做法：把守卫与路由表拆开（`guard.ts` / `routes.ts`），用**内存 history** 复用真实路由表，
 * `router.resolve()` 只解析目标、不加载异步组件，因此在 node 环境下就能覆盖守卫全部分支：
 * 会话确认 → 公开页 → 未登录 → 强制改密 → 角色 → 权限（含回退）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { MeResponse } from '@/api/adminTypes'
import { ApiError } from '@/api/client'
import { ADMIN_MENU } from '@/config/adminMenu'

const api = vi.hoisted(() => ({
  getMe: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  changePassword: vi.fn(),
}))

vi.mock('@/api/admin', () => api)

const { navigationGuard } = await import('./guard')
const { routes } = await import('./routes')
const { useAuthStore } = await import('@/stores/auth')

const router = createRouter({ history: createMemoryHistory(), routes })
type GuardTarget = Parameters<typeof navigationGuard>[0]
const at = (path: string): GuardTarget => router.resolve(path) as unknown as GuardTarget

const ADMIN: MeResponse = {
  username: 'demo-admin',
  display_name: '演示管理员',
  role: 'admin',
  permissions: ADMIN_MENU.map((item) => item.permission),
  must_change_password: false,
}

/** 维护人员：有 overview / errors 读权限，没有 users:read */
const MAINTAINER: MeResponse = {
  username: 'demo-maintainer',
  display_name: '示例运维员',
  role: 'maintainer',
  permissions: ['overview:read', 'errors:read'],
  must_change_password: false,
}

const EMPLOYEE: MeResponse = {
  username: 'demo-employee',
  display_name: '示例员工',
  role: 'employee',
  permissions: [],
  must_change_password: false,
}

function signIn(me: MeResponse | null): void {
  const auth = useAuthStore()
  auth.me = me
  auth.checked = true
}

describe('导航守卫', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    setActivePinia(createPinia())
  })

  it('首次导航先确认会话：401 降级匿名并回登录页（带 redirect）', async () => {
    api.getMe.mockRejectedValue(new ApiError('UNAUTHORIZED', '登录状态已失效。', 'rid', 401))

    const result = await navigationGuard(at('/admin/errors'))

    expect(api.getMe).toHaveBeenCalledTimes(1)
    expect(result).toEqual({ path: '/login', query: { redirect: '/admin/errors' } })
  })

  it('未登录访问后台 → /login 且保留来路', async () => {
    signIn(null)

    await expect(navigationGuard(at('/admin/config'))).resolves.toEqual({
      path: '/login',
      query: { redirect: '/admin/config' },
    })
  })

  it('未登录访问公开登录页 → 放行', async () => {
    signIn(null)

    await expect(navigationGuard(at('/login'))).resolves.toBe(true)
  })

  it('已登录访问登录页 → 按角色送回后台或问答', async () => {
    signIn(ADMIN)
    await expect(navigationGuard(at('/login'))).resolves.toBe('/admin')

    // 同一 pinia 内 store 复用，换实例才能重设身份
    setActivePinia(createPinia())
    signIn(EMPLOYEE)
    await expect(navigationGuard(at('/login'))).resolves.toBe('/chat')
  })

  it('员工访问后台 → /chat（无任何后台权限）', async () => {
    signIn(EMPLOYEE)

    await expect(navigationGuard(at('/admin/errors'))).resolves.toBe('/chat')
    await expect(navigationGuard(at('/admin/403'))).resolves.toBe('/chat')
  })

  it('强制改密 → /password；改密页本身放行', async () => {
    signIn({ ...ADMIN, must_change_password: true })

    await expect(navigationGuard(at('/admin/errors'))).resolves.toEqual({ path: '/password' })
    await expect(navigationGuard(at('/password'))).resolves.toBe(true)
    // 问答页同样被拦（改密前不允许继续使用）
    await expect(navigationGuard(at('/chat'))).resolves.toEqual({ path: '/password' })
  })

  it('维护人员缺 users:read → 回退到第一条本人有权限的后台页', async () => {
    signIn(MAINTAINER)

    // ADMIN_MENU 第一项是 /admin/dashboard（overview:read）
    await expect(navigationGuard(at('/admin/users'))).resolves.toBe('/admin/dashboard')
    // 有权限的页面正常放行
    await expect(navigationGuard(at('/admin/errors'))).resolves.toBe(true)
  })

  it('后台身份但权限被收回（permissions 为空）→ /admin/403', async () => {
    signIn({ ...ADMIN, permissions: [] })

    await expect(navigationGuard(at('/admin/dashboard'))).resolves.toBe('/admin/403')
    // 403 页本身没有 permission meta，放行，避免重定向环
    await expect(navigationGuard(at('/admin/403'))).resolves.toBe(true)
  })

  it('管理员有权限 → 放行', async () => {
    signIn(ADMIN)

    await expect(navigationGuard(at('/admin/users'))).resolves.toBe(true)
    await expect(navigationGuard(at('/admin/tokens'))).resolves.toBe(true)
  })

  it('无 roles / permission 的普通页放行', async () => {
    signIn(EMPLOYEE)

    await expect(navigationGuard(at('/chat'))).resolves.toBe(true)
    await expect(navigationGuard(at('/password'))).resolves.toBe(true)
  })

  it('路由表与菜单目录逐项对齐（防菜单/路由漂移）', () => {
    for (const item of ADMIN_MENU) {
      const resolved = router.resolve(item.path)
      expect(resolved.name, item.path).toMatch(/^admin-/)
      expect(resolved.meta.permission).toBe(item.permission)
      expect(resolved.meta.roles).toEqual(['admin', 'maintainer'])
      expect(resolved.meta.title).toBe(item.label)
    }
  })
})
