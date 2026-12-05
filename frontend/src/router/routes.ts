/**
 * 路由表（不含 history / 守卫）。
 *
 * 单独成文件的原因：`createWebHistory()` 会在模块加载时访问 `window`，
 * 单测需要复用同一份路由表在内存路由里解析目标（`router.resolve`），
 * 不能在 node 环境下加载 `router/index.ts`。
 */
import type { RouteRecordRaw } from 'vue-router'

import { ADMIN_MENU } from '@/config/adminMenu'

/** 可以进入管理后台的角色（employee 无任何后台权限） */
export const ADMIN_ROLES = ['admin', 'maintainer']

/**
 * 路由 meta 由菜单目录派生：标题、权限只写一份。
 * 缺失条目直接抛错（构建期/首屏即可发现漏配，而不是静默降级）。
 */
export function adminMeta(path: string): { title: string; permission: string; roles: string[] } {
  const item = ADMIN_MENU.find((menu) => menu.path === path)
  if (!item) throw new Error(`管理后台菜单缺少条目：${path}`)
  return { title: item.label, permission: item.permission, roles: ADMIN_ROLES }
}

export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    redirect: '/chat',
  },
  {
    path: '/chat',
    name: 'chat',
    component: () => import('@/views/ChatView.vue'),
    meta: { title: '智能问答' },
  },
  {
    path: '/admin',
    component: () => import('@/layouts/AdminLayout.vue'),
    redirect: '/admin/dashboard',
    meta: { title: '管理后台', roles: ADMIN_ROLES },
    children: [
      {
        path: 'dashboard',
        name: 'admin-dashboard',
        component: () => import('@/views/admin/AdminDashboardView.vue'),
        meta: adminMeta('/admin/dashboard'),
      },
      {
        path: 'runtime',
        name: 'admin-runtime',
        component: () => import('@/views/admin/AdminRuntimeView.vue'),
        meta: adminMeta('/admin/runtime'),
      },
      {
        path: 'knowledge',
        name: 'admin-knowledge',
        component: () => import('@/views/admin/AdminKnowledgeView.vue'),
        meta: adminMeta('/admin/knowledge'),
      },
      {
        path: 'documents',
        name: 'admin-documents',
        component: () => import('@/views/admin/AdminDocumentsView.vue'),
        meta: adminMeta('/admin/documents'),
      },
      {
        path: 'tasks',
        name: 'admin-tasks',
        component: () => import('@/views/admin/AdminTasksView.vue'),
        meta: adminMeta('/admin/tasks'),
      },
      {
        path: 'config',
        name: 'admin-config',
        component: () => import('@/views/admin/AdminConfigView.vue'),
        meta: adminMeta('/admin/config'),
      },
      {
        path: 'errors',
        name: 'admin-errors',
        component: () => import('@/views/admin/AdminErrorsView.vue'),
        meta: adminMeta('/admin/errors'),
      },
      {
        path: 'capabilities',
        name: 'admin-capabilities',
        component: () => import('@/views/admin/AdminCapabilitiesView.vue'),
        meta: adminMeta('/admin/capabilities'),
      },
      {
        path: 'users',
        name: 'admin-users',
        component: () => import('@/views/admin/AdminUsersView.vue'),
        meta: adminMeta('/admin/users'),
      },
      {
        path: 'tokens',
        name: 'admin-tokens',
        component: () => import('@/views/admin/AdminTokensView.vue'),
        meta: adminMeta('/admin/tokens'),
      },
    ],
  },
  {
    path: '/admin/403',
    name: 'admin-forbidden',
    component: () => import('@/views/AdminForbiddenView.vue'),
    meta: { title: '无权限', roles: ADMIN_ROLES },
  },
  {
    path: '/password',
    name: 'password',
    component: () => import('@/views/PasswordView.vue'),
    meta: { title: '修改密码' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/chat',
  },
]
