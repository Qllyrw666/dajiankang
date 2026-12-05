/**
 * 前端单测只覆盖纯函数（`src/utils`），不需要 jsdom，也不加载 Vue 插件。
 *
 * 注意：这里必须独立于 `vite.config.ts`——那份配置会加载 `@vitejs/plugin-vue`、
 * 建临时目录、读 `.env`，对纯函数测试全是噪音。
 *
 * A1 起额外覆盖 `src/stores/auth.ts`（pinia 在 node 环境下可用，API 层用 `vi.mock` 替身）。
 * A2~A6 起覆盖 `src/router/guard.ts`（真实路由表 + 内存 history，`router.resolve` 不加载组件）
 * 与 `src/utils/apiError.ts`（`app.runWithContext` 建立 router/pinia 上下文，ElMessage 用替身）。
 */
import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vitest/config'

export default defineConfig({
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
  },
})
