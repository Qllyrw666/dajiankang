/**
 * 管理后台导航目录（**唯一真源**）。
 *
 * - 侧边菜单（`AdminLayout`）、路由 meta、守卫回退共用本表，
 *   避免出现「菜单隐藏但 URL 可进」或「有权限却无入口」的漂移；
 * - `permission` 一律取后端 `MeResponse.permissions`，前端不自造权限名；
 * - 顺序即菜单顺序，新增页面须同时补齐 `views/admin/` 下的视图与路由记录。
 */
export interface AdminMenuItem {
  /** 完整路径（同时作为菜单高亮键） */
  path: string
  label: string
  permission: string
}

export const ADMIN_MENU: AdminMenuItem[] = [
  { path: '/admin/dashboard', label: '总览', permission: 'overview:read' },
  { path: '/admin/runtime', label: '运行环境', permission: 'runtime:read' },
  { path: '/admin/knowledge', label: '知识维护', permission: 'graph:read' },
  { path: '/admin/documents', label: '医学资料', permission: 'documents:read' },
  { path: '/admin/tasks', label: '任务中心', permission: 'tasks:read' },
  { path: '/admin/config', label: '系统配置', permission: 'config:read' },
  { path: '/admin/errors', label: '异常排查', permission: 'errors:read' },
  { path: '/admin/capabilities', label: '能力与评测', permission: 'capabilities:read' },
  { path: '/admin/users', label: '账号管理', permission: 'users:read' },
  { path: '/admin/tokens', label: 'API 令牌', permission: 'tokens:read' },
]
