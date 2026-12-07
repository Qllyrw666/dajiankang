<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { getOverview } from '@/api/admin'
import { ADMIN_MENU } from '@/config/adminMenu'
import { useAuthStore } from '@/stores/auth'
import type { MaintenanceState } from '@/api/adminTypes'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const maintenance = ref<MaintenanceState>({ active: false, task_id: null, since: null })
let timer: number | undefined

const menus = computed(() => ADMIN_MENU.filter((item) => auth.has(item.permission)))
const activePath = computed(() => route.path)

async function refreshMaintenance(): Promise<void> {
  try {
    const overview = await getOverview()
    maintenance.value = overview.maintenance
  } catch {
    // 维护态只是提示信息，失败不打断页面
  }
}

async function handleLogout(): Promise<void> {
  await auth.logout()
  await router.push('/login')
}

onMounted(() => {
  void refreshMaintenance()
  timer = window.setInterval(() => void refreshMaintenance(), 30_000)
})

onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<template>
  <div class="admin-shell">
    <aside class="admin-aside">
      <div class="brand">
        <strong>智能问答系统</strong>
        <span>运维控制台</span>
      </div>
      <nav>
        <RouterLink
          v-for="item in menus"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :class="{ active: activePath === item.path }"
        >
          {{ item.label }}
        </RouterLink>
      </nav>
      <div class="aside-foot">
        <RouterLink to="/chat" class="nav-item">返回问答</RouterLink>
      </div>
    </aside>

    <div class="admin-main">
      <header class="admin-header">
        <div class="header-title">{{ (route.meta.title as string) ?? '管理后台' }}</div>
        <div class="header-right">
          <el-tag v-if="maintenance.active" type="warning" effect="dark" size="small">
            知识库更新中（问答暂停）
          </el-tag>
          <span class="who">{{ auth.displayName || auth.username }}</span>
          <el-tag size="small" type="info">{{ auth.role }}</el-tag>
          <el-button text size="small" @click="handleLogout">退出</el-button>
        </div>
      </header>

      <el-alert
        v-if="maintenance.active"
        class="maint-alert"
        type="warning"
        :closable="false"
        show-icon
        title="知识库更新中"
        :description="`任务 ${maintenance.task_id ?? '-'} 自 ${maintenance.since ?? '-'} 起运行，期间员工提问将返回 503，请耐心等待完成。`"
      />

      <main class="admin-content">
        <RouterView />
      </main>
    </div>
  </div>
</template>

<style scoped>
.admin-shell {
  display: flex;
  min-height: 100vh;
  background: var(--color-bg, #f4f7f5);
}

.admin-aside {
  width: 200px;
  flex: 0 0 200px;
  display: flex;
  flex-direction: column;
  padding: 18px 12px;
  background: #14332a;
  color: #d9e8e1;
}

.brand {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 4px 8px 18px;
}

.brand strong {
  font-size: 16px;
  color: #fff;
}

.brand span {
  font-size: 12px;
  opacity: 0.7;
}

nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.nav-item {
  padding: 9px 10px;
  border-radius: 8px;
  color: #d9e8e1;
  text-decoration: none;
  font-size: 14px;
}

.nav-item:hover {
  background: rgba(255, 255, 255, 0.08);
}

.nav-item.active {
  background: #2f7d63;
  color: #fff;
}

.aside-foot {
  margin-top: auto;
}

.admin-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.admin-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 24px;
  background: #fff;
  border-bottom: 1px solid #e3ebe7;
}

.header-title {
  font-weight: 600;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.who {
  font-size: 13px;
  color: #5a6b64;
}

.maint-alert {
  margin: 12px 24px 0;
}

.admin-content {
  padding: 20px 24px 32px;
}

@media (max-width: 900px) {
  .admin-aside {
    display: none;
  }
}
</style>
