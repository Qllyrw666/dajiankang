/**
 * 本轮为「本地假登录」：账号硬编码在前端，仅用于走通页面流程。
 * 注意：这不是安全边界，后端接口仍无鉴权，正式版必须替换为服务端签发的凭证。
 */
export type Role = 'employee' | 'admin'

export interface DemoAccount {
  username: string
  password: string
  displayName: string
  role: Role
  roleLabel: string
  description: string
  entryPath: string
}

export const DEMO_ACCOUNTS: DemoAccount[] = [
  {
    username: 'employee',
    password: '123456',
    displayName: '演示员工',
    role: 'employee',
    roleLabel: '员工',
    description: '智能问答使用权限',
    entryPath: '/chat',
  },
  {
    username: 'admin',
    password: '123456',
    displayName: '演示管理员',
    role: 'admin',
    roleLabel: '系统管理员',
    description: '管理后台为占位页，下一轮交付',
    entryPath: '/admin',
  },
]

export function findAccount(username: string, password: string): DemoAccount | undefined {
  return DEMO_ACCOUNTS.find(
    (account) => account.username === username.trim() && account.password === password,
  )
}

export function roleLabel(role: Role | null): string {
  if (!role) return '未登录'
  return role === 'admin' ? '系统管理员' : '员工'
}
