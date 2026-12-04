import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { findAccount, type Role } from '@/config/demoAccounts'
import { readJSON, removeKey, writeJSON } from '@/utils/storage'

const STORAGE_KEY = 'xinglin.auth.v1'

interface AuthState {
  username: string
  displayName: string
  role: Role
}

export const useAuthStore = defineStore('auth', () => {
  const state = ref<AuthState | null>(readJSON<AuthState | null>(STORAGE_KEY, null))

  const isLoggedIn = computed(() => state.value !== null)
  const role = computed<Role | null>(() => state.value?.role ?? null)
  const displayName = computed(() => state.value?.displayName ?? '')

  function login(username: string, password: string): { ok: boolean; redirect: string; message?: string } {
    const account = findAccount(username, password)
    if (!account) {
      return { ok: false, redirect: '', message: '账号或密码不正确，请使用下方演示账号。' }
    }
    state.value = {
      username: account.username,
      displayName: account.displayName,
      role: account.role,
    }
    writeJSON(STORAGE_KEY, state.value)
    return { ok: true, redirect: account.entryPath }
  }

  function logout(): void {
    state.value = null
    removeKey(STORAGE_KEY)
  }

  return { state, isLoggedIn, role, displayName, login, logout }
})
