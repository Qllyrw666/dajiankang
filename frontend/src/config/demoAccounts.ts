/**
 * 演示账号表 —— **仅 Mock 模式（`VITE_USE_MOCK=true`）使用**。
 *
 * - 真实模式下登录走 `POST /api/v1/auth/login`，本表不参与任何鉴权判断；
 * - 角色取值与权限清单与后端 `contexts/ops_console/domain/policy.py` 逐项一致，
 *   由 `tests/unit/test_admin_frontend_contract.py` 锁死（漂移即红）；
 * - 密码满足后端规则（≥10 位、含字母与数字、不含用户名），仅用于演示，**不是**安全边界；
 * - 禁止真实个人信息：账号一律 `demo-` 前缀，昵称一律「演示/示例」。
 */
import type { AdminRole } from '@/api/adminTypes'

export type Role = AdminRole

export interface DemoAccount {
  username: string
  password: string
  displayName: string
  role: Role
  roleLabel: string
  description: string
  entryPath: string
}

/** 权限目录（顺序与后端 `PERMISSIONS` 完全一致，前端不得自造权限名）。 */
export const PERMISSION_CATALOG: string[] = [
  'overview:read',
  'runtime:read',
  'health:read',
  'health:probe',
  'metrics:read',
  'versions:read',
  'graph:read',
  'graph:check',
  'documents:read',
  'documents:register',
  'documents:ingest',
  'documents:reindex',
  'tasks:read',
  'tasks:cancel',
  'config:read',
  'config:request',
  'config:write',
  'cache:clear',
  'errors:read',
  'capabilities:read',
  'prompts:read',
  'eval:run',
  'eval:read',
  'users:read',
  'users:write',
  'tokens:read',
  'tokens:write',
]

/** maintainer 的授权子集（与后端 `_MAINTAINER_PERMISSIONS` 一致）。 */
const MAINTAINER_GRANTS = new Set([
  'overview:read',
  'runtime:read',
  'health:read',
  'health:probe',
  'metrics:read',
  'versions:read',
  'graph:read',
  'graph:check',
  'documents:read',
  'tasks:read',
  'config:read',
  'config:request',
  'errors:read',
  'capabilities:read',
  'prompts:read',
  'eval:run',
  'eval:read',
])

/** 角色 → 权限（按目录顺序输出，与后端 `permissions_of` 同序）。 */
export function permissionsOf(role: Role | null | undefined): string[] {
  if (role === 'admin') return [...PERMISSION_CATALOG]
  if (role === 'maintainer') return PERMISSION_CATALOG.filter((item) => MAINTAINER_GRANTS.has(item))
  return []
}

/** 登录后的默认落地页：后台角色进 `/admin`，员工进 `/chat`。 */
export function entryPathOf(role: Role | null | undefined): string {
  return role === 'admin' || role === 'maintainer' ? '/admin' : '/chat'
}

export const DEMO_ACCOUNTS: DemoAccount[] = [
  {
    username: 'demo-employee',
    password: 'Demo2026ab',
    displayName: '示例员工',
    role: 'employee',
    roleLabel: '员工',
    description: '仅智能问答，无任何后台权限',
    entryPath: '/chat',
  },
  {
    username: 'demo-maintainer',
    password: 'Demo2026ab',
    displayName: '示例运维员',
    role: 'maintainer',
    roleLabel: '系统维护员',
    description: '只读观测 + 图谱校验 + 离线评测 + 配置申请',
    entryPath: '/admin',
  },
  {
    username: 'demo-admin',
    password: 'Demo2026ab',
    displayName: '演示管理员',
    role: 'admin',
    roleLabel: '系统管理员',
    description: '全部后台权限（含配置写入与用户/令牌）',
    entryPath: '/admin',
  },
  {
    username: 'demo-empty',
    password: 'Demo2026ab',
    displayName: '示例空账号',
    role: 'employee',
    roleLabel: '员工',
    description: '空数据套件账号（用于验证空态）',
    entryPath: '/chat',
  },
]

export function findAccount(username: string, password: string): DemoAccount | undefined {
  return DEMO_ACCOUNTS.find(
    (account) => account.username === username.trim() && account.password === password,
  )
}

export function roleLabel(role: Role | null | undefined): string {
  if (role === 'admin') return '系统管理员'
  if (role === 'maintainer') return '系统维护员'
  if (role === 'employee') return '员工'
  return '未登录'
}
