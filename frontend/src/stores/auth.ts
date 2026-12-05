/**
 * 鉴权状态（A1）。
 *
 * - **会话权威在后端**：Cookie `xinglin_sid`（HttpOnly），前端不存任何凭证，
 *   也不再把登录态写进 localStorage（去掉 `xinglin.auth.v1`）；
 * - 启动/首次导航时用 `GET /me` 确认会话（`ensureSession`，只确认一次）；
 * - 权限判断一律走 `has(permission)`（数据来自后端 `MeResponse.permissions`），
 *   前端不复制角色策略；仅 `canAccessAdmin()` 这类「是否显示后台入口」用角色判断；
 * - 401 一律降级为匿名（`me = null`），其余错误在 `ensureSession` 里也降级为匿名，
 *   避免后端不可达时卡在路由守卫。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import {
  changePassword as apiChangePassword,
  getMe,
  login as apiLogin,
  logout as apiLogout,
} from '@/api/admin'
import type { AdminRole, MeResponse } from '@/api/adminTypes'
import { ApiError } from '@/api/client'

function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && (error.httpStatus === 401 || error.code === 'UNAUTHORIZED')
}

export const useAuthStore = defineStore('auth', () => {
  const me = ref<MeResponse | null>(null)
  /** 是否已向后端确认过会话（避免每次导航都打 `/me`） */
  const checked = ref(false)
  let pending: Promise<void> | null = null

  const isLoggedIn = computed(() => me.value !== null)
  const role = computed<AdminRole | null>(() => me.value?.role ?? null)
  const username = computed(() => me.value?.username ?? '')
  const displayName = computed(() => me.value?.display_name ?? '')
  const permissions = computed<string[]>(() => me.value?.permissions ?? [])
  const mustChangePassword = computed(() => me.value?.must_change_password ?? false)

  function has(permission: string): boolean {
    return permissions.value.includes(permission)
  }

  /** 是否可以进入管理后台（admin / maintainer；employee 无任何后台权限） */
  function canAccessAdmin(): boolean {
    return role.value === 'admin' || role.value === 'maintainer'
  }

  function apply(next: MeResponse | null): void {
    me.value = next
    checked.value = true
  }

  async function login(payload: { username: string; password: string }): Promise<MeResponse> {
    const next = await apiLogin(payload)
    apply(next)
    return next
  }

  /** 重新拉 `/me`；401 → 匿名（不抛），其它错误照抛。 */
  async function refresh(): Promise<void> {
    try {
      apply(await getMe())
    } catch (error) {
      if (isUnauthorized(error)) {
        apply(null)
        return
      }
      throw error
    }
  }

  /** 首次导航时确认会话；并发只发一次；任何失败都降级为匿名。 */
  async function ensureSession(): Promise<void> {
    if (checked.value) return
    if (pending === null) {
      pending = refresh()
        .catch(() => apply(null))
        .finally(() => {
          pending = null
        })
    }
    await pending
  }

  /** 登出：即使后端失败也要清本地态（Cookie 由后端清除）。 */
  async function logout(): Promise<void> {
    try {
      await apiLogout()
    } finally {
      apply(null)
    }
  }

  async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
    await apiChangePassword({ current_password: currentPassword, new_password: newPassword })
    await refresh()
  }

  function reset(): void {
    me.value = null
    checked.value = false
  }

  return {
    me,
    checked,
    isLoggedIn,
    role,
    username,
    displayName,
    permissions,
    mustChangePassword,
    has,
    canAccessAdmin,
    login,
    refresh,
    ensureSession,
    logout,
    changePassword,
    reset,
  }
})
