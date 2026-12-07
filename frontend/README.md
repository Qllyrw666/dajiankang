# 智能问答系统 · 前端

内部员工专用的智能问答前端 + 运维管理后台（A1~A6）。两套界面共用同一套 API 层与鉴权：
员工走 `/chat`，`admin` / `maintainer` 走 `/admin`。

技术栈：Vue 3.5 + Vite 6 + TypeScript + Element Plus + Pinia + Vue Router + markdown-it。

## 一、启动

```powershell
cd frontend
npm install
npm run dev                 # http://127.0.0.1:5173，默认 Mock 模式（.env.development）
npm run build               # 产物 dist/，纯静态，交给 Nginx
npm run typecheck           # vue-tsc
npm test                    # vitest
```

连真实后端：把 `.env.example` 复制为 `.env.real`，将 `VITE_USE_MOCK` 改为 `false`，再
`npm run dev -- --mode real`（后端需在 `127.0.0.1:8000`，或设 `VITE_PROXY_TARGET` 指向别的实例）。

演示账号（**仅 Mock 模式**，前端硬编码，不是安全边界）：

| 账号 | 密码 | 角色 | 进入 |
|---|---|---|---|
| `demo-employee` | `Demo2026ab` | 员工 | `/chat` 智能问答 |
| `demo-maintainer` | `Demo2026ab` | 系统维护员 | `/admin`（只读观测 + 图谱校验 + 评测 + 配置申请） |
| `demo-admin` | `Demo2026ab` | 系统管理员 | `/admin`（全部后台权限） |
| `demo-empty` | `Demo2026ab` | 员工 | `/chat`；登录后自动切到空数据套件（用于验证空态） |

> - 密码区分大小写，账号前后空格会被去掉、密码不会；
> - `demo-maintainer` 的假数据带「首次登录必须改密」，登录后会先跳 `/password`，改完自动进后台（正常流程，不是登录失败）；
> - 同一页面内连续输错 5 次会锁定 15 分钟（内存态），重启 `npm run dev` 即重置。

> 本机 Windows 若 `%TEMP%` 被安全软件锁住，esbuild 会报 `remove ...: Access is denied`；
> `vite.config.ts` 已把临时目录固定到项目内 `.cache/tmp`，无需手动设置环境变量。

## 二、Mock / 真实后端

| 文件 | 用途 |
|---|---|
| `.env.development` | `VITE_USE_MOCK=true`，无后端也能完整预览员工端与后台 |
| `.env.real` | `VITE_USE_MOCK=false`，供 `npm run dev -- --mode real` 使用（由 `.env.example` 复制） |
| `VITE_PROXY_TARGET` | 可选，把 `/api` 代理到非 8000 的实例（如 8001） |

鉴权与会话：

- 真实模式一律 `withCredentials: true`，会话是后端下发的 HttpOnly Cookie `xinglin_sid`，
  前端不存任何凭证；
- 首次导航用 `GET /me` 确认一次会话，失败降级匿名；强制改密账号除 `/password` 外一律拦回；
- 权限只认后端返回的 `permissions`，前端不复制角色策略（菜单按 `permission` 过滤）。

员工端接口：

| 用途 | 接口 | 说明 |
|---|---|---|
| 问答 | `POST /api/v1/ask?include_evidence=1` | 默认 9 字段；带参时多返回 `evidence`（≤8 条、每条 ≤200 字） |
| 标签 | `GET /api/v1/meta` | 22 个问题类型 / 4 个来源 / 4 个可靠度的中文口径与长度上限 |
| 健康 | `GET /api/v1/health` | 页头依赖胶囊，60 秒轮询 |
| 会话 | `POST/DELETE /api/v1/sessions` | 仅 `/meta.conversation_memory=true` 时调用，否则按单轮处理 |

后台接口（`/api/v1/admin/*`，共 42 条，全部声明在 `contexts/ops_console/interfaces/routes.py`）：

| 阶段 | 覆盖 |
|---|---|
| A1 | `POST /auth/login`、`POST /auth/logout`、`POST /auth/password`、`GET /me` |
| A2 观测 | overview、runtime/info、health/current、health/history、health/probe、metrics/summary、versions |
| A3 知识/资料/任务 | graph/schema、graph/catalog、graph/catalog/check、graph/preview、graph/sample；documents、register、preflight、ingest、reindex、chunks、archive-candidates；tasks、task 详情、events、cancel |
| A4 配置 | config、config/changes、config/requests、requests/{id}/applied、config PUT、cache/clear |
| A5 异常 | errors、errors/{request_id} |
| A6 能力/账号 | capabilities、prompts、eval/run、eval/reports；users、users/{id}、reset-password；tokens、tokens/{id} |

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
- 后台错误流水只收真异常，详情只展示白名单字段：**不展示堆栈、异常文本、问题原文与连接串**

## 四、目录

```text
src/
├── api/            # client(错误归一化/取消/超时) · qa(员工端) · admin/adminMock/adminFixtures/adminTypes(后台)
├── components/
│   ├── brand/      # BrandMark
│   ├── chat/       # SessionRail / MessageBubble / ChatComposer / EvidencePanel / StatusTag
│   └── layout/     # AppHeader（依赖分级、角色、退出）
├── config/         # adminMenu（后台菜单唯一真源） · demoAccounts（仅 Mock 账号）
├── layouts/        # AdminLayout（侧边菜单、维护态提示、退出）
├── router/         # 路由、角色/权限守卫、后台子路由
├── stores/         # auth / chat（会话、停止、冷却、中断恢复）/ meta（标签驱动）
├── styles/         # 设计变量（墨绿主色）与全局基座
├── utils/          # markdown / storage / 时间格式化 / clipboard
└── views/
    ├── LoginView / ChatView / PasswordView / AdminForbiddenView
    └── admin/      # Dashboard / Runtime / Knowledge / Documents / Tasks
                    # Config / Errors / Capabilities / Users / Tokens
```

## 五、管理后台

菜单与路由权限由 `src/config/adminMenu.ts` 单一维护，路由 `meta` 与侧边菜单都从它派生，
避免「菜单隐藏但 URL 可进」。

| 页面 | 主要能力 | 关键口径 |
|---|---|---|
| 总览 | 健康/依赖/指标（24h·7d·30d）/可靠性·来源分布/健康采样 | 降级与错误互斥口径：`ok + degraded + error = ask` |
| 运行环境 | 当前健康、进程与版本、依赖矩阵、预热、手动探测 | 探测 10s 冷却，返回上次结果时标注 cached |
| 知识维护 | 关系目录、只读预览、抽样、目录自检 | 预览的 `query_type` 取 `/admin/capabilities.intents`，非关系名 |
| 医学资料 | 路径登记、预检、入库、重建、chunk、待删清单 | 只登记 `documents_root` 下 PDF；入库前必须 preflight |
| 任务中心 | 双车道任务、详情、事件轮询、取消 | ingest 1 worker / job 1 worker；进入写入阶段取消返回 409 |
| 系统配置 | 快照、脱敏值、变更申请、回填、直写、清缓存 | 回填才落盘；直写受 `config_write_enabled` 控制且走弹窗表单 |
| 异常排查 | 错误流水（时间范围 + 分页）、详情抽屉 | 只收 5xx/429/504/未捕获异常；无结果/依据不足不进流水 |
| 能力与评测 | 能力开关、意图、关系缺口、Prompt 指纹、评测报告 | Prompt 只回传 sha256 + 长度；评测走 job 车道 |
| 账号管理 | 新建、改角色、启停、重置密码 | 首次登录强制改密；不得停用最后一个管理员 |
| API 令牌 | 签发、吊销 | 明文只返回一次，库内只存 sha256 |

## 六、契约测试

不需要 Node 的静态锁死：

```powershell
py -3.12 -m pytest -q tests/unit/test_admin_frontend_contract.py
py -3.12 -m pytest -q tests/unit/test_frontend_labels.py tests/unit/test_p1_meta_and_evidence.py
```

- `test_admin_frontend_contract.py` 正则解析 `adminTypes.ts`，与后端 `ops_console` 的
  Pydantic DTO / `Literal` / 领域枚举逐项比对：字段一个不能少、顺序一致、枚举含顺序完全相等；
  继承链（`TaskDetail extends TaskItem`）会展开，字段名按 `Field.alias` 取线上真名；
- 白名单只允许收缩：后端已实现的字段/类型不能再被豁免；
- 另锁 `adminFixtures` 的 `satisfies` 绑定、四套数据齐备、`admin.ts` 与 `adminMock.ts` 函数集合一致、
  演示账号权限与 `domain.policy` 一致；
- **Mock 写契约只锁 3 条**：`ingestDocuments` / `createConfigRequest` / `createToken`，
  由 `AdminMockContract` 声明 + `adminMock.ts` 末尾 `satisfies` 编译期校验 + Python 逐字比对签名；
  其余读接口仍靠「导出集合一致 + typecheck + 真实模式联调」，不再逐条扩（收益递减）。

员工端覆盖：22 个 `query_type`、4 个 `source`、4 个 `reliability` 与 `domain/enums.py` 逐项一致；
`/meta` 覆盖全部枚举且不含密钥；`/ask` 默认 9 字段、带参才有 `evidence`；依据片段剥离 `locator` 与目录。

前端运行时行为用 vitest（node 环境，无需 jsdom）：

```powershell
cd frontend; npm test        # 4 files / 60 tests
```

- `src/router/guard.test.ts`：用真实路由表 + 内存 history 的 `router.resolve` 直接调守卫，
  覆盖会话确认、公开页、未登录回跳、强制改密、角色拦截、权限回退、403 放行，并逐项校验
  菜单目录与路由 meta 对齐（防「菜单与路由漂移」）；
- `src/utils/apiError.test.ts`：覆盖 401 跳登录（含 redirect）、403 页面级/动作级分流、
  409 冲突、维护态、其余 ApiError 与非 ApiError 的兜底提示。

## 七、已知限制

1. **Mock 账号硬编码**：仅 `VITE_USE_MOCK=true` 时生效；真实模式会话与权限全部由后端决定；
2. **会话不是长期记忆**：只在本标签页有效，关闭即清除，与后端能力边界一致；
3. **附件上传为禁用态**：后端只接受服务端路径登记，没有浏览器直传；
4. **Element Plus 全量引入**：产物约 380 KB gzip，内网一次性加载可接受，后续可改按需引入；
5. **后台测试口径**：已覆盖路由守卫判定与错误分类（纯函数层）；未覆盖组件挂载渲染与交互点击，
   需要验证「按钮点了会发生什么」时再单独决策引入 `@vue/test-utils` + `happy-dom`（两个 devDependency）；
6. 指标与分布以表格 + 标签呈现，不引入图表库；如确需趋势可视化，用 CSS 横条实现，不新增依赖。
