/**
 * 鉴权 store 单测（A1）：会话权威在后端，前端只缓存 `/me` 结果。
 *
 * API 层用 `vi.mock` 替身，不发真实请求；覆盖：登录、首次确认会话（单飞 + 401/网络错误降级匿名）、
 * 登出（后端失败也要清本地态）、改密后刷新、权限与后台入口判断。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { MeResponse } from '@/api/adminTypes'
import { ApiError } from '@/api/client'

const api = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  getMe: vi.fn(),
  changePassword: vi.fn(),
}))

vi.mock('@/api/admin', () => api)

const { useAuthStore } = await import('./auth')

const ADMIN: MeResponse = {
  username: 'demo-admin',
  display_name: '演示管理员',
  role: 'admin',
  permissions: ['overview:read', 'config:write'],
  must_change_password: false,
}

const EMPLOYEE: MeResponse = {
  username: 'demo-employee',
  display_name: '示例员工',
  role: 'employee',
  permissions: [],
  must_change_password: false,
}

function unauthorized(): ApiError {
  return new ApiError('UNAUTHORIZED', '登录状态已失效，请重新登录后重试。', 'rid', 401)
}

describe('auth store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('login 保存 /me 并标记会话已确认', async () => {
    api.login.mockResolvedValue(ADMIN)
    const auth = useAuthStore()

    const me = await auth.login({ username: 'demo-admin', password: 'Demo2026ab' })

    expect(me).toEqual(ADMIN)
    expect(auth.isLoggedIn).toBe(true)
    expect(auth.role).toBe('admin')
    expect(auth.displayName).toBe('演示管理员')
    expect(auth.checked).toBe(true)
    expect(api.getMe).not.toHaveBeenCalled()
  })

  it('login 失败不写入任何身份', async () => {
    api.login.mockRejectedValue(unauthorized())
    const auth = useAuthStore()

    await expect(auth.login({ username: 'demo-admin', password: 'wrong' })).rejects.toBeInstanceOf(ApiError)
    expect(auth.isLoggedIn).toBe(false)
    expect(auth.role).toBeNull()
  })

  it('ensureSession 首次确认会话，401 降级匿名且不抛', async () => {
    api.getMe.mockRejectedValue(unauthorized())
    const auth = useAuthStore()

    await auth.ensureSession()

    expect(auth.isLoggedIn).toBe(false)
    expect(auth.checked).toBe(true)
    expect(api.getMe).toHaveBeenCalledTimes(1)
  })

  it('ensureSession 只确认一次（后续导航不再打 /me）', async () => {
    api.getMe.mockResolvedValue(ADMIN)
    const auth = useAuthStore()

    await auth.ensureSession()
    await auth.ensureSession()

    expect(api.getMe).toHaveBeenCalledTimes(1)
    expect(auth.isLoggedIn).toBe(true)
  })

  it('ensureSession 并发只发一次请求（单飞）', async () => {
    api.getMe.mockResolvedValue(ADMIN)
    const auth = useAuthStore()

    await Promise.all([auth.ensureSession(), auth.ensureSession(), auth.ensureSession()])

    expect(api.getMe).toHaveBeenCalledTimes(1)
  })

  it('ensureSession 遇到网络错误也降级匿名（不卡路由守卫）', async () => {
    api.getMe.mockRejectedValue(new ApiError('NETWORK_ERROR', '无法连接问答服务。'))
    const auth = useAuthStore()

    await expect(auth.ensureSession()).resolves.toBeUndefined()
    expect(auth.isLoggedIn).toBe(false)
    expect(auth.checked).toBe(true)
  })

  it('refresh 非 401 错误照抛（不静默吞掉）', async () => {
    api.getMe.mockRejectedValue(new ApiError('INTERNAL_ERROR', '服务异常。', 'rid', 500))
    const auth = useAuthStore()

    await expect(auth.refresh()).rejects.toBeInstanceOf(ApiError)
  })

  it('logout 即使后端失败也清空本地身份', async () => {
    api.login.mockResolvedValue(ADMIN)
    api.logout.mockRejectedValue(new ApiError('NETWORK_ERROR', '无法连接问答服务。'))
    const auth = useAuthStore()
    await auth.login({ username: 'demo-admin', password: 'Demo2026ab' })

    await expect(auth.logout()).rejects.toBeInstanceOf(ApiError)

    expect(auth.isLoggedIn).toBe(false)
    expect(auth.permissions).toEqual([])
  })

  it('changePassword 成功后刷新身份（must_change_password 必须清零）', async () => {
    api.login.mockResolvedValue({ ...ADMIN, must_change_password: true })
    api.changePassword.mockResolvedValue(undefined)
    api.getMe.mockResolvedValue(ADMIN)
    const auth = useAuthStore()
    await auth.login({ username: 'demo-admin', password: 'Demo2026ab' })
    expect(auth.mustChangePassword).toBe(true)

    await auth.changePassword('Demo2026ab', 'Health2026cd')

    expect(api.changePassword).toHaveBeenCalledWith({
      current_password: 'Demo2026ab',
      new_password: 'Health2026cd',
    })
    expect(auth.mustChangePassword).toBe(false)
  })

  it('has / canAccessAdmin 按后端下发的权限与角色判断', async () => {
    api.getMe.mockResolvedValue(EMPLOYEE)
    const employee = useAuthStore()
    await employee.ensureSession()

    expect(employee.has('overview:read')).toBe(false)
    expect(employee.canAccessAdmin()).toBe(false)

    // 换一个 pinia 实例：同一实例里 useAuthStore 会复用（checked 已为 true）
    setActivePinia(createPinia())
    api.getMe.mockResolvedValue(ADMIN)
    const admin = useAuthStore()
    await admin.ensureSession()

    expect(admin.has('config:write')).toBe(true)
    expect(admin.has('users:write')).toBe(false)
    expect(admin.canAccessAdmin()).toBe(true)
  })
})
