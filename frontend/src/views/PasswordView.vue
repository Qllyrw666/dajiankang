<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import BrandMark from '@/components/brand/BrandMark.vue'
import { ApiError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()

const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const error = ref('')
const loading = ref(false)

const forced = computed(() => auth.mustChangePassword)

/** 与后端 `validate_password` 同规则：≥10 位、含字母与数字、不含用户名。 */
function validate(): string {
  if (newPassword.value.length < 10) return '新密码至少 10 位。'
  if (!/[A-Za-z]/.test(newPassword.value)) return '新密码必须包含字母。'
  if (!/\d/.test(newPassword.value)) return '新密码必须包含数字。'
  if (auth.username && newPassword.value.toLowerCase().includes(auth.username.toLowerCase())) {
    return '新密码不得包含用户名。'
  }
  if (newPassword.value !== confirmPassword.value) return '两次输入的新密码不一致。'
  if (newPassword.value === currentPassword.value) return '新密码不得与当前密码相同。'
  return ''
}

async function submit(): Promise<void> {
  if (loading.value) return
  error.value = validate()
  if (error.value) return

  loading.value = true
  try {
    await auth.changePassword(currentPassword.value, newPassword.value)
    currentPassword.value = ''
    newPassword.value = ''
    confirmPassword.value = ''
    await router.replace(auth.canAccessAdmin() ? '/admin' : '/chat')
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '修改失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

async function logout(): Promise<void> {
  await auth.logout()
  await router.replace('/login')
}
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="head">
        <BrandMark :size="32" />
        <div>
          <strong>修改密码</strong>
          <span>{{ auth.displayName }}（{{ auth.username }}）</span>
        </div>
      </div>

      <p v-if="forced" class="notice">当前账号为初始密码或已被重置，请先修改密码后再继续使用。</p>

      <form @submit.prevent="submit">
        <label for="current">当前密码</label>
        <el-input
          id="current"
          v-model="currentPassword"
          type="password"
          show-password
          autocomplete="current-password"
        />

        <label for="next">新密码</label>
        <el-input
          id="next"
          v-model="newPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="至少 10 位，含字母与数字，不得包含用户名"
        />

        <label for="confirm">确认新密码</label>
        <el-input
          id="confirm"
          v-model="confirmPassword"
          type="password"
          show-password
          autocomplete="new-password"
        />

        <p v-if="error" class="form-error">{{ error }}</p>

        <button class="primary" type="submit" :disabled="loading">
          {{ loading ? '提交中…' : '确认修改' }}
        </button>
      </form>

      <button class="link" type="button" @click="logout">退出登录</button>
    </div>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #f6f8f7;
  padding: 40px 20px;
}

.card {
  width: 100%;
  max-width: 380px;
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: 14px;
  padding: 28px 28px 22px;
}

.head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 18px;
}

.head div {
  display: flex;
  flex-direction: column;
  line-height: 1.4;
}

.head strong {
  font-size: 16px;
  color: var(--ink-900);
}

.head span {
  font-size: 11.5px;
  color: var(--ink-400);
}

.notice {
  margin: 0 0 16px;
  padding: 9px 12px;
  border-radius: 9px;
  background: var(--warn-100);
  border: 1px solid var(--warn-300);
  color: var(--warn-700);
  font-size: 12px;
  line-height: 1.6;
}

form label {
  display: block;
  margin: 14px 0 6px;
  font-size: 12px;
  color: var(--ink-500);
}

form label:first-of-type {
  margin-top: 0;
}

.form-error {
  margin: 14px 0 0;
  padding: 8px 11px;
  border-radius: 8px;
  background: var(--danger-100);
  border: 1px solid #f0d3cf;
  color: var(--danger-700);
  font-size: 12px;
  line-height: 1.6;
}

.primary {
  width: 100%;
  height: 40px;
  margin-top: 20px;
  border: none;
  border-radius: 10px;
  background: var(--brand-700);
  color: #fff;
  font-size: 14px;
  letter-spacing: 0.04em;
}

.primary:disabled {
  opacity: 0.7;
}

.link {
  margin-top: 14px;
  width: 100%;
  border: none;
  background: transparent;
  color: var(--ink-400);
  font-size: 12px;
}
</style>
