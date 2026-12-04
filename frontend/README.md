# 杏林大健康 · 员工端前端

内部员工专用的智能问答前端。当前轮次交付**员工问答端**；管理后台为占位页（下一轮）。

技术栈：Vue 3.5 + Vite 6 + TypeScript + Element Plus + Pinia + Vue Router + markdown-it。

## 一、启动

```powershell
cd frontend
npm install
npm run dev                 # http://127.0.0.1:5173，默认 Mock 模式
npm run dev -- --mode real  # 连真实后端（127.0.0.1:8000，读 .env.real）
npm run build               # 产物 dist/，纯静态，交给 Nginx
npm run typecheck
```

演示账号（前端硬编码，仅用于走通流程，**不是安全边界**）：

| 账号 | 密码 | 角色 | 进入 |
|---|---|---|---|
| `employee` | `123456` | 员工 | `/chat` 智能问答 |
| `admin` | `123456` | 系统管理员 | `/admin` 管理后台占位页 |

> 本机 Windows 若 `%TEMP%` 被安全软件锁住，esbuild 会报 `remove ...: Access is denied`；
> `vite.config.ts` 已把临时目录固定到项目内 `.cache/tmp`，无需手动设置环境变量。

## 二、Mock / 真实后端

| 文件 | 用途 |
|---|---|
| `.env.development` | `VITE_USE_MOCK=true`，无后端也能完整预览 |
| `.env.real` | `VITE_USE_MOCK=false`，`npm run dev -- --mode real` 使用 |
| `VITE_PROXY_TARGET` | 可选，把 `/api` 代理到非 8000 的实例（如 8001） |

真实接口：

| 用途 | 接口 | 说明 |
|---|---|---|
| 问答 | `POST /api/v1/ask?include_evidence=1` | 默认 9 字段；带参时多返回 `evidence`（≤8 条、每条 ≤200 字） |
| 标签 | `GET /api/v1/meta` | 22 个问题类型 / 4 个来源 / 4 个可靠度的中文口径与长度上限 |
| 健康 | `GET /api/v1/health` | 页头依赖胶囊，60 秒轮询 |
| 会话 | `POST/DELETE /api/v1/sessions` | 仅 `/meta.conversation_memory=true` 时调用，否则按单轮处理 |

## 三、已实现能力

**渲染与文案**

- 回答按 Markdown 渲染（`markdown-it`，`html:false` / `linkify:false` / 禁用 image、link、html 规则），
  `**加粗**`、列表、表格、代码块正常显示；原始 HTML 被转义，不执行脚本、不加载远程图片
- 标签全部来自 `/meta`，本地 `labels.json` 仅作兜底；`partially_supported`→「部分依据」、
  `unknown`→「未校验」、`query_type=null` 且有依据→「开放式检索」
- 气泡只渲染后端 `answer`（其中已含「提示：…」与免责声明），页面不再叠加提示块与固定免责文案，
  任一回答页免责声明只出现 1 次；复制回答时剥离 Markdown 记号

**交互与容错**

- 检索中可停止（`AbortController`）：气泡显示「已停止生成」，可重新提问；
  删除会话会中止其在途请求。注意：HTTP 中断后后端线程仍会跑完（已知代价）
- 429 冷却：按 `Retry-After` 倒计时，期间发送与重试按钮均禁用
- 刷新中断：`pending` 消息恢复为「本次请求已中断」，不会永久转圈
- 错误态完整展示 `code` / `message` / `request_id`，可复制、可重试
- 超时 35s（后端 `ask_timeout` 默认 30s + 5s 余量），与后端预算对齐
- 字数按 NFKC 计算（与后端校验同口径），超限只禁用发送、不硬截断；200 个全角字符可正常提交
- 页头依赖分级：缓存不可用时显示「缓存未启用」（绿色），不再误报「部分降级」

**隐私**

- 会话正文只写 `sessionStorage`：刷新本标签可回看，关闭标签即清除；
  退出登录清空内存会话并清理旧版本 `localStorage` 残留
- 输入框下固定提示「请勿录入患者身份信息等敏感数据」，不再重复免责声明

## 四、目录

```text
src/
├── api/            # client(错误归一化/取消/超时) · qa(接口) · mock · labels.json · types
├── components/
│   ├── brand/      # BrandMark
│   ├── chat/       # SessionRail / MessageBubble / ChatComposer / EvidencePanel / StatusTag
│   └── layout/     # AppHeader（依赖分级、角色、退出）
├── config/         # demoAccounts（本地假登录账号）
├── router/         # 路由与角色守卫
├── stores/         # auth / chat（会话、停止、冷却、中断恢复）/ meta（标签驱动）
├── styles/         # 设计变量（墨绿主色）与全局基座
├── utils/          # markdown / storage / 时间格式化
└── views/          # LoginView / ChatView / AdminPlaceholderView
```

## 五、契约测试

前端标签表与后端枚举的一致性由 Python 测试锁定，不需要 Node：

```powershell
py -3.12 -m pytest -q tests/unit/test_frontend_labels.py tests/unit/test_p1_meta_and_evidence.py
```

覆盖：22 个 `query_type`、4 个 `source`、4 个 `reliability` 与 `domain/enums.py` 逐项一致；
`/meta` 覆盖全部枚举且不含密钥；`/ask` 默认 9 字段、带参才有 `evidence`；依据片段剥离 `locator` 与目录。

## 六、已知限制

1. **假登录没有安全边界**：账号在 `src/config/demoAccounts.ts`，后端接口仍无鉴权；
2. **会话不是长期记忆**：只在本标签页有效，关闭即清除，与后端能力边界一致；
3. **附件上传为禁用态**：后端尚无上传与入库接口；
4. **Element Plus 全量引入**：产物约 355 KB gzip，内网一次性加载可接受，后续可改按需引入；
5. **管理后台仅占位页**：依赖 `POST /auth/login`、`/admin/*` 等接口，下一轮补齐。

## 七、管理后台（下一轮）

管理员：运行环境 / 大健康知识 / 医学资料 / 系统配置 / 异常处理；
维护人员：功能维护 / 问答能力扩展 / 大健康知识 / 问题排查 / 版本迭代；
共享知识维护，管理员额外拥有配置写入与告警配置权限。
