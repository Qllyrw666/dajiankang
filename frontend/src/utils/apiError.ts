/**
 * 后台请求错误的统一收口（A2~A6）。
 *
 * 方案要求「视图层按 code 分支」：401 跳登录、403 跳 `/admin/403`、409 提示冲突。
 * 放在 composable 而不是 axios 拦截器，是因为跳转依赖 router / auth，
 * 而 `client.ts` 必须保持与路由无关（否则 router → store → api → client 成环）。
 *
 * 403 分两种，避免把用户从还能用的页面踢走：
 * - 页面级：当前路由 `meta.permission` 已不在会话权限里（权限被收回/会话降级）→ `/admin/403`；
 * - 动作级：有页面读权限但缺写权限（如 maintainer 点「重建索引」）→ 只提示，不跳转。
 */
import { ElMessage } from 'element-plus'
import { useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

export type ApiErrorHandler = (exc: unknown, fallback?: string) => void

export function useApiError(): ApiErrorHandler {
  const router = useRouter()
  const auth = useAuthStore()

  return (exc, fallback = '请求未能完成，请稍后重试') => {
    if (!(exc instanceof ApiError)) {
      ElMessage.error(exc instanceof Error ? exc.message : fallback)
      return
    }

    // 401：会话失效 → 回登录页并记住来路（登录页会消费 redirect）
    if (exc.httpStatus === 401 || exc.code === 'UNAUTHORIZED') {
      const current = router.currentRoute.value
      if (current.path !== '/login') {
        void router.replace({ path: '/login', query: { redirect: current.fullPath } })
      }
      return
    }

    // 403：见文件头注释的两种分支
    if (exc.httpStatus === 403 || exc.code === 'FORBIDDEN') {
      const required = router.currentRoute.value.meta.permission as string | undefined
      if (required && !auth.has(required)) {
        void router.replace('/admin/403')
        return
      }
      ElMessage.error(exc.message || '没有执行该操作的权限')
      return
    }

    // 409：状态冲突（重复登记、取消失败、停用最后一个管理员等）
    if (exc.httpStatus === 409 || exc.code === 'CONFLICT') {
      ElMessage.warning(exc.message || '当前状态不允许该操作')
      return
    }

    // 维护态：入库期间问答 503，后台只读接口不受影响，提示即可
    if (exc.code === 'SERVICE_MAINTENANCE') {
      ElMessage.warning(exc.message || '知识库更新中，请稍后再试')
      return
    }

    ElMessage.error(exc.message || fallback)
  }
}
