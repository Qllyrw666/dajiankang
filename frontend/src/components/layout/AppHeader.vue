<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'

import { USE_MOCK } from '@/api/client'
import type { HealthResponse } from '@/api/types'
import BrandMark from '@/components/brand/BrandMark.vue'
import { roleLabel } from '@/config/demoAccounts'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useMetaStore } from '@/stores/meta'

const props = defineProps<{
  health: HealthResponse | null
  healthError: string | null
}>()

const auth = useAuthStore()
const chat = useChatStore()
const router = useRouter()

const meta = useMetaStore()

const DEP_LABELS: Record<string, string> = {
  knowledge_graph: '知识图谱',
  documents: '医学文献',
  llm: '大模型',
  cache: '缓存',
}

/** 哪些依赖算「非关键」由后端 /meta 决定，前端不再硬编码集合 */
const optionalKeys = computed(() => new Set(meta.optionalDependencies))

const optionalDownLabels = computed(() => {
  const deps = props.health?.dependencies ?? {}
  return Object.keys(deps)
    .filter((key) => optionalKeys.value.has(key) && deps[key] === false)
    .map((key) => DEP_LABELS[key] ?? key)
})

const criticalOk = computed(() => {
  const deps = props.health?.dependencies ?? {}
  return Object.entries(deps).every(([key, ok]) => optionalKeys.value.has(key) || ok !== false)
})

const healthTone = computed(() => {
  if (props.healthError) return 'down'
  if (!props.health) return 'idle'
  if (props.health.status === 'degraded' && criticalOk.value) return 'ok'
  return props.health.status
})

const healthLabel = computed(() => {
  if (props.healthError) return '服务不可达'
  if (!props.health) return '检查中'
  if (props.health.status === 'degraded' && criticalOk.value) {
    return `${optionalDownLabels.value.join('、') || '非关键依赖'}未启用`
  }
  const labels = { ok: '依赖正常', degraded: '部分降级', unavailable: '依赖不可用' } as const
  return labels[props.health.status]
})

/** 悬浮说明里直接给出接口原始状态，避免「UI 说绿、API 说 degraded」的口径分歧 */
const healthTitle = computed(() => {
  if (!props.health) return '正在检查依赖状态'
  return `接口状态：${props.health.status}${optionalDownLabels.value.length ? `；${optionalDownLabels.value.join('、')}为非关键依赖` : ''}`
})

const dependencyItems = computed(() => {
  const deps = props.health?.dependencies ?? {}
  return Object.keys(deps).map((key) => ({
    key,
    label: DEP_LABELS[key] ?? key,
    critical: !optionalKeys.value.has(key),
    ok: deps[key],
  }))
})

async function handleLogout(): Promise<void> {
  try {
    await ElMessageBox.confirm('退出后需要重新登录。', '退出登录', {
      confirmButtonText: '退出',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  chat.resetAll()
  await auth.logout()
  await router.push('/login')
}
</script>

<template>
  <header class="topbar">
    <div class="brand">
      <BrandMark :size="32" />
      <div class="brand-text">
        <strong>智能问答系统</strong>
        <span>智能问答 · 员工端</span>
      </div>
    </div>

    <div class="topbar-center">
      <span v-if="USE_MOCK" class="mode-badge">Mock 模式</span>
    </div>

    <div class="topbar-right">
      <el-popover placement="bottom-end" :width="230" trigger="click">
        <template #reference>
          <button class="health-pill" type="button" :class="healthTone" :title="healthTitle">
            <i class="dot" />
            {{ healthLabel }}
          </button>
        </template>
        <div class="health-pop">
          <p class="pop-title">依赖状态</p>
          <ul>
            <li v-for="item in dependencyItems" :key="item.key">
              <span>
                {{ item.label }}
                <em v-if="!item.critical" class="optional">非关键</em>
              </span>
              <span class="state" :class="{ ok: item.ok }">
                {{ item.ok ? '可用' : item.critical ? '不可用' : '未启用' }}
              </span>
            </li>
            <li v-if="!dependencyItems.length" class="muted">暂无探测结果</li>
          </ul>
          <p v-if="healthError" class="pop-error">{{ healthError }}</p>
          <p class="pop-hint">缓存为非关键依赖：未启用只影响重复问题的命中速度，不影响问答。</p>
          <p v-if="meta.source === 'fallback'" class="pop-warn">
            未取到 /meta，标签暂用本地兜底口径。
          </p>
        </div>
      </el-popover>

      <router-link v-if="auth.canAccessAdmin()" to="/admin" class="nav-link">管理后台</router-link>

      <el-dropdown trigger="click" @command="(cmd: string) => (cmd === 'logout' ? handleLogout() : null)">
        <button class="user-btn" type="button">
          <span class="avatar">{{ auth.displayName.slice(0, 1) || '员' }}</span>
          <span class="user-meta">
            <strong>{{ auth.displayName }}</strong>
            <small>{{ roleLabel(auth.role) }}</small>
          </span>
          <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
            <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>{{ auth.username || '未登录' }}</el-dropdown-item>
            <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>

<style scoped>
.topbar {
  height: var(--topbar-h);
  flex: none;
  background: #fff;
  border-bottom: 1px solid var(--line-200);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  gap: 16px;
  position: relative;
  z-index: 10;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}

.brand-text strong {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
  letter-spacing: 0.01em;
}

.brand-text span {
  font-size: 11px;
  color: var(--ink-400);
}

.topbar-center {
  flex: 1;
  display: flex;
  justify-content: center;
}

.mode-badge {
  font-size: 11px;
  color: var(--warn-700);
  background: var(--warn-100);
  border: 1px solid var(--warn-300);
  padding: 2px 10px;
  border-radius: 999px;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.health-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--line-200);
  background: #fff;
  border-radius: 999px;
  padding: 5px 11px;
  font-size: 11.5px;
  color: var(--ink-500);
  transition: border-color 0.16s ease;
}

.health-pill:hover {
  border-color: var(--brand-200);
}

.health-pill .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ink-300);
}

.health-pill.ok .dot {
  background: var(--brand-500);
}

.health-pill.degraded .dot {
  background: #d69a2d;
}

.health-pill.unavailable .dot,
.health-pill.down .dot {
  background: var(--danger-700);
}

.health-pill.idle .dot {
  background: var(--ink-300);
}

.nav-link {
  font-size: 12.5px;
  color: var(--ink-500);
  padding: 5px 10px;
  border-radius: 8px;
  transition: all 0.16s ease;
}

.nav-link:hover {
  color: var(--brand-700);
  background: var(--brand-50);
}

.user-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 10px;
  padding: 4px 6px;
  color: var(--ink-500);
  transition: background 0.16s ease;
}

.user-btn:hover {
  background: #f6f8f7;
}

.avatar {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  background: var(--brand-100);
  color: var(--brand-700);
  font-size: 11px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
}

.user-meta {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
  text-align: left;
}

.user-meta strong {
  font-size: 12px;
  color: var(--ink-900);
  font-weight: 500;
}

.user-meta small {
  font-size: 10.5px;
  color: var(--ink-400);
}

.health-pop {
  font-size: 12px;
}

.pop-title {
  margin: 0 0 8px;
  font-weight: 600;
  color: var(--ink-900);
}

.health-pop ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.health-pop li {
  display: flex;
  justify-content: space-between;
  padding: 5px 0;
  border-bottom: 1px dashed var(--line-100);
  color: var(--ink-500);
}

.health-pop li:last-child {
  border-bottom: none;
}

.optional {
  font-style: normal;
  font-size: 9.5px;
  color: var(--ink-300);
  border: 1px solid var(--line-200);
  border-radius: 4px;
  padding: 0 4px;
  margin-left: 4px;
}

.state {
  color: var(--danger-700);
  font-size: 11.5px;
}

.state.ok {
  color: var(--brand-700);
}

.pop-hint {
  margin: 8px 0 0;
  font-size: 10.5px;
  color: var(--ink-300);
  line-height: 1.6;
}

.pop-error {
  margin: 8px 0 0;
  font-size: 11px;
  color: var(--danger-700);
}

.pop-warn {
  margin: 8px 0 0;
  font-size: 10.5px;
  line-height: 1.6;
  color: var(--warn-700);
}

.muted {
  color: var(--ink-300);
}
</style>
