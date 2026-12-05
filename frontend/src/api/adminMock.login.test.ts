/**
 * Mock 登录回归：登录页演示卡片必须都能真正登录成功。
 *
 * 背景：`demo-empty` 只存在于 `empty` 套件的 `me`，而该套件的 `users` 是空列表
 * （用于演示空态）。早期实现直接查 `state.users`，导致点这张卡片必然 401。
 * 这里锁死两点：登录即切到 empty 套件；并能用套件身份完成会话。
 */
import { beforeEach, describe, expect, it } from 'vitest'

import { getMe, getOverview, getUsers, login, setAdminFixture } from './adminMock'
import { ApiError } from './client'

const PASSWORD = 'Demo2026ab'

describe('Mock 登录', () => {
  beforeEach(() => {
    setAdminFixture('normal')
  })

  it('员工账号可登录，会话与身份一致', async () => {
    const me = await login({ username: 'demo-employee', password: PASSWORD })

    expect(me.role).toBe('employee')
    expect(me.permissions).toEqual([])
    await expect(getMe()).resolves.toMatchObject({ username: 'demo-employee' })
  })

  it('demo-empty 登录后切到空数据套件', async () => {
    const me = await login({ username: 'demo-empty', password: PASSWORD })

    expect(me.role).toBe('employee')
    // 空套件：指标为零，账号列表只剩登录者自己（合成身份）
    await expect(getOverview()).resolves.toMatchObject({ ask_count_24h: 0 })
    await expect(getUsers()).resolves.toMatchObject({ total: 1 })
  })

  it('密码错误 → 401 统一提示', async () => {
    const failed = login({ username: 'demo-admin', password: 'wrong-password' })

    await expect(failed).rejects.toBeInstanceOf(ApiError)
    await expect(failed).rejects.toMatchObject({
      httpStatus: 401,
      message: '登录失败：账号或密码错误。',
    })
  })

  it('未登录访问 /me → 401', async () => {
    await expect(getMe()).rejects.toMatchObject({ httpStatus: 401 })
  })
})
