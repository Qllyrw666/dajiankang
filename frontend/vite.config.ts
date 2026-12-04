import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig, loadEnv } from 'vite'

// 本机 Windows 的 %TEMP% 下 esbuild 临时文件会被安全软件锁住，
// 构建时报 `remove ...\esbuild-xxx: Access is denied`。
// 在加载配置时把临时目录固定到项目内，esbuild 子进程会继承该环境变量。
const localTmp = join(process.cwd(), '.cache', 'tmp')
mkdirSync(localTmp, { recursive: true })
process.env.TMP = localTmp
process.env.TEMP = localTmp

// 开发期把 /api 代理到本地 FastAPI（默认 127.0.0.1:8000）。
// 需要指向别的实例时，用模式文件或环境变量指定 VITE_PROXY_TARGET，
// 例如 `npm run dev -- --mode real` + `.env.real`。
// 生产部署时由 Nginx 把 /api 反代到后端，前端产物为纯静态文件。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const proxyTarget = env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [vue()],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      host: '127.0.0.1',
      port: 5173,
      proxy: {
        '/api': {
          target: proxyTarget,
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: 'dist',
      chunkSizeWarningLimit: 1200,
    },
  }
})
