/**
 * `useApiError` 分支单测（后台 A2~A6 的统一错误收口）。
 *
 * 需要真实的 router / pinia / Vue app context 才能拿到 `useRouter()` 与 `useAuthStore()`；
 * 这里用 `app.runWithContext()`（Vue 3.3+）在 node 环境下建立依赖上下文，
 * 不挂载组件、不依赖 DOM。ElMessage 用替身，断言「提示 or 跳转」的具体分支。
 */
import { createPinia, setActivePinia } from 'pinia'
import { createApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { MeResponse } from '@/api/adminTypes'
import { ApiError } from '@/api/client'

import type { ApiErrorHandler } from './apiError'

const messages = vi.hoisted(() => ({
  error: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  info: vi.fn(),
}))

vi.mock('element-plus', () => ({ ElMessage: messages }))

const { useApiError } = await import('./apiError')
const { useAuthStore } = await import('@/stores/auth')

const Stub = { render: () => null }

const ADMIN: MeResponse = {
  username: 'demo-admin',
  display_name: '演示管理员',
  role: 'admin',
  permissions: ['overview:read', 'errors:read'],
  must_change_password: false,
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: Stub },
      {
        path: '/admin/errors',
        name: 'admin-errors',
        component: Stub,
        meta: { permission: 'errors:read' },
      },
      {
        path: '/admin/users',
        name: 'admin-users',
        component: Stub,
        meta: { permission: 'users:read' },
      },
      { path: '/admin/403', name: 'admin-forbidden', component: Stub },
    ],
  })
}

interface SetupOptions {
  permissions?: string[]
  start?: string
}

async function setup(options: SetupOptions = {}) {
  const { permissions = ADMIN.permissions, start = '/admin/errors' } = options

  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.me = { ...ADMIN, permissions }
  auth.checked = true

  const router = makeRouter()
  await router.push(start)
  await router.isReady()

  const app = createApp({ render: () => null })
  app.use(pinia)
  app.use(router)

  let handler: ApiErrorHandler = () => {}
  app.runWithContext(() => {
    handler = useApiError()
  })

  return { handler, router }
}

/** 跳转是 fire-and-forget（handler 内 `void router.replace`），断言前需要让微任务跑完 */
async function settle(): Promise<void> {
  await Promise.resolve()
  await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
}

describe('useApiError', () => {
  beforeEach(() => {
    vi.resetAllMocks()
  })

  it('401 → 跳登录页并带上当前路径作为 redirect', async () => {
    const { handler, router } = await setup()

    handler(new ApiError('UNAUTHORIZED', '登录状态已失效。', 'rid', 401))
    await settle()

    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.redirect).toBe('/admin/errors')
  })

  it('401 且已在登录页 → 不重复跳转', async () => {
    const { handler, router } = await setup({ start: '/login' })
    const replace = vi.spyOn(router, 'replace')

    handler(new ApiError('UNAUTHORIZED', '登录状态已失效。', 'rid', 401))
    await settle()

    expect(replace).not.toHaveBeenCalled()
  })

  it('403 页面级越权（当前路由要求的权限已不在）→ /admin/403', async () => {
    const { handler, router } = await setup({ permissions: [], start: '/admin/users' })

    handler(new ApiError('FORBIDDEN', '当前账号无权访问该页面。', 'rid', 403))
    await settle()

    expect(router.currentRoute.value.path).toBe('/admin/403')
    expect(messages.error).not.toHaveBeenCalled()
  })

  it('403 动作级越权（有读权限、缺写权限）→ 只提示，不跳页', async () => {
    const { handler, router } = await setup()

    handler(new ApiError('FORBIDDEN', '没有执行该操作的权限', 'rid', 403))
    await settle()

    expect(router.currentRoute.value.path).toBe('/admin/errors')
    expect(messages.error).toHaveBeenCalledWith('没有执行该操作的权限')
  })

  it('409 冲突 → warning 提示且不跳页', async () => {
    const { handler, router } = await setup()

    handler(new ApiError('CONFLICT', '令牌已吊销。', 'rid', 409))
    await settle()

    expect(messages.warning).toHaveBeenCalledWith('令牌已吊销。')
    expect(router.currentRoute.value.path).toBe('/admin/errors')
    expect(messages.error).not.toHaveBeenCalled()
  })

  it('维护态（SERVICE_MAINTENANCE）→ warning 提示', async () => {
    const { handler } = await setup()

    handler(new ApiError('SERVICE_MAINTENANCE', '知识库更新中。', 'rid', 503))

    expect(messages.warning).toHaveBeenCalledWith('知识库更新中。')
    expect(messages.error).not.toHaveBeenCalled()
  })

  it('其他 ApiError → 用后端 message 弹 error', async () => {
    const { handler } = await setup()

    handler(new ApiError('INTERNAL_ERROR', '服务异常，请稍后重试。', 'rid', 500))

    expect(messages.error).toHaveBeenCalledWith('服务异常，请稍后重试。')
  })

  it('message 为空时用兜底文案', async () => {
    const { handler } = await setup()

    handler(new ApiError('INTERNAL_ERROR', '', 'rid', 500), '加载失败')

    expect(messages.error).toHaveBeenCalledWith('加载失败')
  })

  it('非 ApiError：Error 用自身 message，其余用兜底', async () => {
    const { handler } = await setup()

    handler(new Error('boom'))
    expect(messages.error).toHaveBeenCalledWith('boom')

    handler('weird', '兜底文案')
    expect(messages.error).toHaveBeenLastCalledWith('兜底文案')
  })
})
