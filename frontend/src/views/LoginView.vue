<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { USE_MOCK, ApiError } from '@/api/client'
import BrandMark from '@/components/brand/BrandMark.vue'
import { DEMO_ACCOUNTS, type DemoAccount } from '@/config/demoAccounts'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const username = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

function fill(account: DemoAccount): void {
  username.value = account.username
  password.value = account.password
  error.value = ''
}

async function submit(): Promise<void> {
  if (loading.value) return
  error.value = ''
  loading.value = true

  try {
    await auth.login({ username: username.value.trim(), password: password.value })
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
    // 强制改密、越权等拦截统一交给路由守卫
    await router.replace(redirect || (auth.canAccessAdmin() ? '/admin' : '/chat'))
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '登录失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login">
    <section class="brand-panel">
      <div class="glow glow-a" />
      <div class="glow glow-b" />

      <div class="brand-inner">
        <div class="brand-top">
          <BrandMark :size="38" variant="light" />
          <div>
            <strong>智能问答系统</strong>
            <span>AI 问答系统 · 内网版</span>
          </div>
        </div>

        <h1>让每一个健康问题<br />都有据可依</h1>
        <p class="brand-desc">
          面向内部员工的大健康问答助手：自然语言提问，经意图识别、知识图谱与医学文献检索后，
          给出可追溯依据的中文回答。
        </p>

        <ul class="feature-list">
          <li>
            <strong>18 类</strong>
            <span>固定意图问答与图谱只读查询</span>
          </li>
          <li>
            <strong>617 段</strong>
            <span>医学文献切分入库，稠密 + BM25 混合检索</span>
          </li>
          <li>
            <strong>可追溯</strong>
            <span>回答状态、依据条数与 request_id 全链路可见</span>
          </li>
        </ul>

        <p class="brand-foot">
          本系统仅对内部员工开放，当前版本不提供用户注册、个人信息管理与健康档案功能。
        </p>
      </div>
    </section>

    <section class="form-panel">
      <div class="form-wrap">
        <h2>员工登录</h2>
        <p class="form-sub">
          {{
            USE_MOCK
              ? 'Mock 模式：账号由本地演示表校验，仅用于流程演示，不作为安全边界。'
              : '使用运维管理员发放的账号登录；会话由服务端签发（HttpOnly Cookie）。'
          }}
        </p>

        <form @submit.prevent="submit">
          <label for="username">账号</label>
          <el-input
            id="username"
            v-model="username"
            size="large"
            :placeholder="USE_MOCK ? 'demo-employee / demo-admin' : '请输入账号'"
            autocomplete="username"
            @keyup.enter="submit"
          />

          <label for="password">密码</label>
          <el-input
            id="password"
            v-model="password"
            type="password"
            size="large"
            show-password
            :placeholder="USE_MOCK ? 'Demo2026ab' : '请输入密码'"
            autocomplete="current-password"
            @keyup.enter="submit"
          />

          <p v-if="error" class="form-error">{{ error }}</p>

          <button class="login-btn" type="submit" :disabled="loading">
            {{ loading ? '登录中…' : '登录' }}
          </button>
        </form>

        <div v-if="USE_MOCK" class="demo">
          <p class="demo-title">演示账号（点击自动填入）</p>
          <button
            v-for="account in DEMO_ACCOUNTS"
            :key="account.username"
            class="demo-card"
            type="button"
            @click="fill(account)"
          >
            <span class="demo-role">{{ account.roleLabel }}</span>
            <strong>{{ account.username }} / {{ account.password }}</strong>
            <small>{{ account.description }}</small>
          </button>
        </div>

        <p class="form-note">
          本系统仅对内部员工开放，不提供用户注册、个人信息管理、健康档案、长期画像与多轮长期记忆能力。
        </p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login {
  height: 100vh;
  display: flex;
  background: #fff;
}

.brand-panel {
  position: relative;
  width: 52%;
  max-width: 720px;
  flex: none;
  background: linear-gradient(155deg, #12463a 0%, #1a5a4a 52%, #206b59 100%);
  color: #fff;
  padding: 56px 60px;
  display: flex;
  align-items: center;
  overflow: hidden;
}

.glow {
  position: absolute;
  border-radius: 50%;
  filter: blur(70px);
  pointer-events: none;
}

.glow-a {
  width: 380px;
  height: 380px;
  background: rgba(90, 180, 155, 0.32);
  top: -110px;
  right: -80px;
}

.glow-b {
  width: 300px;
  height: 300px;
  background: rgba(40, 120, 100, 0.4);
  bottom: -120px;
  left: -60px;
}

.brand-inner {
  position: relative;
  z-index: 1;
  max-width: 460px;
}

.brand-top {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 48px;
}

.brand-top div {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.brand-top strong {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.brand-top span {
  font-size: 11.5px;
  color: rgba(255, 255, 255, 0.62);
}

.brand-inner h1 {
  margin: 0 0 18px;
  font-size: 34px;
  line-height: 1.4;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.brand-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.9;
  color: rgba(255, 255, 255, 0.72);
  max-width: 430px;
}

.feature-list {
  list-style: none;
  margin: 40px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.feature-list li {
  display: flex;
  align-items: baseline;
  gap: 16px;
  padding: 13px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.12);
}

.feature-list li:last-child {
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}

.feature-list strong {
  font-size: 17px;
  font-weight: 600;
  min-width: 76px;
  color: #d9efe8;
}

.feature-list span {
  font-size: 12px;
  color: rgba(255, 255, 255, 0.66);
  line-height: 1.6;
}

.brand-foot {
  margin: 40px 0 0;
  font-size: 11px;
  line-height: 1.7;
  color: rgba(255, 255, 255, 0.45);
  max-width: 400px;
}

.form-panel {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px 32px;
}

.form-wrap {
  width: 100%;
  max-width: 352px;
}

.form-wrap h2 {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 600;
  color: var(--ink-900);
}

.form-sub {
  margin: 0 0 26px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--ink-400);
}

form label {
  display: block;
  margin: 16px 0 7px;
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

.login-btn {
  width: 100%;
  height: 42px;
  margin-top: 22px;
  border: none;
  border-radius: 10px;
  background: var(--brand-700);
  color: #fff;
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0.06em;
  transition: background 0.16s ease, box-shadow 0.16s ease;
  box-shadow: 0 6px 16px rgba(31, 111, 92, 0.2);
}

.login-btn:hover:not(:disabled) {
  background: var(--brand-800);
}

.login-btn:disabled {
  opacity: 0.7;
}

.demo {
  margin-top: 28px;
  padding-top: 20px;
  border-top: 1px solid var(--line-100);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.demo-title {
  margin: 0 0 2px;
  font-size: 11px;
  color: var(--ink-300);
}

.demo-card {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: center;
  gap: 4px 10px;
  text-align: left;
  padding: 10px 12px;
  background: #fafbfb;
  border: 1px solid var(--line-200);
  border-radius: 10px;
  transition: all 0.16s ease;
}

.demo-card:hover {
  border-color: var(--brand-300);
  background: var(--brand-50);
}

.demo-role {
  grid-row: span 2;
  font-size: 10.5px;
  color: var(--brand-700);
  background: var(--brand-100);
  border: 1px solid var(--brand-200);
  border-radius: 6px;
  padding: 3px 7px;
  white-space: nowrap;
}

.demo-card strong {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-900);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.demo-card small {
  font-size: 10.5px;
  color: var(--ink-400);
}

.form-note {
  margin: 22px 0 0;
  font-size: 10.5px;
  line-height: 1.7;
  color: var(--ink-300);
}

@media (max-width: 900px) {
  .brand-panel {
    display: none;
  }
}
</style>
