<script setup lang="ts">
import { useRouter } from 'vue-router'

import BrandMark from '@/components/brand/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
</script>

<template>
  <div class="page">
    <div class="card">
      <div class="head">
        <BrandMark :size="32" />
        <div>
          <strong>无访问权限</strong>
          <span>{{ auth.displayName }}（{{ auth.username }}）</span>
        </div>
      </div>

      <p class="desc">
        当前账号（{{ auth.role }}）缺少访问该页面所需的权限。若确需使用，请联系系统管理员申请授权。
      </p>

      <div class="actions">
        <button class="primary" type="button" @click="router.push('/admin')">返回管理后台</button>
        <button class="link" type="button" @click="router.push('/chat')">进入智能问答</button>
      </div>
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
  max-width: 420px;
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: 14px;
  padding: 28px;
}

.head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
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

.desc {
  margin: 0 0 20px;
  font-size: 12.5px;
  line-height: 1.8;
  color: var(--ink-500);
}

.actions {
  display: flex;
  align-items: center;
  gap: 14px;
}

.primary {
  height: 36px;
  padding: 0 18px;
  border: none;
  border-radius: 9px;
  background: var(--brand-700);
  color: #fff;
  font-size: 13px;
}

.link {
  border: none;
  background: transparent;
  color: var(--ink-400);
  font-size: 12px;
}
</style>
