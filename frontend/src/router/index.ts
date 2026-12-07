import { createRouter, createWebHistory } from 'vue-router'

import { navigationGuard } from './guard'
import { routes } from './routes'

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => navigationGuard(to))

router.afterEach((to) => {
  const title = (to.meta.title as string | undefined) ?? '智能问答'
  document.title = `${title} · 智能问答系统`
})

// 对外保留这些导出，避免调用方被迫改动；实现分别在 routes.ts / guard.ts
export { ADMIN_ROLES, adminMeta, routes } from './routes'
export { navigationGuard } from './guard'

export default router
