# 运维库 schema（终版）

> 唯一真源：`contexts/ops_console/infrastructure/schema_contract.py`
> （`EXPECTED_SCHEMA` / `EXPECTED_INDEXES`）。
> 迁移：`contexts/ops_console/infrastructure/ops_migrations.py`
> （`M001` 建 10 表，`M002` 补 7 列 + 3 索引，**M001 不得修改**）。
> 守护：`tests/unit/test_ops_schema_contract.py`（列集合全等 + 索引存在 + user_version 单调 + 时间格式）。
> 库文件：`runtime/ops.db`（`Settings.ops_db_path`），journal_mode=WAL / busy_timeout=5000 / synchronous=NORMAL。

## 一、命名映射与通用约定

| 约定 | 规则 |
|---|---|
| 列名 ↔ API/前端字段 | **同名**（snake_case），不做 camelCase 转换；前端类型真源是 `frontend/src/api/adminTypes.ts` |
| 时间列 | `ts`（事件/采样/审计发生时刻）、`*_at`（状态时间点）；统一由 `contexts.ops_console.domain.clock.now_iso()` 产出，格式 **UTC ISO8601 毫秒 + `Z`**（`2026-12-05T14:10:25.123Z`）；**全库禁止裸 `datetime.now()` / `datetime.utcnow()`** |
| JSON 列 | `*_json`，TEXT 存 JSON 字符串（由应用层序列化，不在 SQL 里拼） |
| 布尔 | INTEGER `0/1`（SQLite 无原生布尔） |
| 业务主键 | `ops_tasks.id`、`ops_sessions.jti` 为 TEXT；其余表 `id INTEGER PRIMARY KEY AUTOINCREMENT` |
| 外键 | `user_id` → `ops_users(id)`；连接开启 `PRAGMA foreign_keys=ON` |
| 写操作 | 一律经 `OpsDatabase.with_tx()`（`BEGIN IMMEDIATE`）；账号 / 会话 / 任务 / 审计 / 配置四类写操作不得绕过 |
| 敏感信息 | 任何列都**不得**存密码明文、令牌明文、连接串、问题原文；令牌只存 `sha256` |

## 二、字段表（M001 + M002 终版）

### ops_users（账号）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 自增 |
| username | TEXT UNIQUE | 登录名 |
| display_name | TEXT | 展示名 |
| role | TEXT | `admin` / `maintainer` / `employee` |
| password_hash | TEXT | PBKDF2-HMAC-SHA256 派生值（base64/hex），**非明文** |
| password_salt | TEXT | 每用户 salt |
| pwd_iterations | INTEGER | 迭代轮数（600000） |
| must_change_password | INTEGER | 0/1；首登强制改密 |
| is_active | INTEGER | 0/1；停用即不可登录 |
| failed_attempts | INTEGER | 连续失败次数 |
| locked_until | TEXT | 锁定截止时间（username+IP 5 次/15 分钟） |
| last_login_at | TEXT | 最近登录成功时间 |
| created_at / updated_at | TEXT | `now_iso()` |
| created_by | TEXT | 创建者用户名 |

### ops_sessions（会话，权威可吊销）

| 列 | 类型 | 说明 |
|---|---|---|
| jti | TEXT PK | 会话 id（Cookie `xinglin_sid` 内签名载荷的 jti） |
| user_id | INTEGER | → ops_users.id |
| role | TEXT | 签发时的角色快照 |
| created_at / last_seen_at | TEXT | 签发 / 最近活动（滑动续期依据） |
| expires_at | TEXT | **绝对**过期（24h） |
| revoked_at | TEXT | 非空即已吊销（改密后吊销除当前会话外全部） |
| ip / ua | TEXT | 审计用，不含敏感头 |

索引：`idx_ops_sessions_user(user_id)`、`idx_ops_sessions_expires(expires_at)`（M002）

### ops_api_tokens（脚本用 Bearer 令牌）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| user_id | INTEGER | 归属账号 |
| name | TEXT | 令牌名 |
| token_sha256 | TEXT UNIQUE | **只存 sha256**；明文仅创建响应返回一次 |
| scope | TEXT | 逗号分隔的权限 scope |
| created_at / expires_at / revoked_at | TEXT | 过期可为空 |
| created_by | TEXT | 仅 admin 可签发 |
| last_used_at | TEXT | **M002**：最近一次使用时间 |

### ops_audit_log（审计，同步事务）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| ts | TEXT | `now_iso()` |
| actor_id / actor_username | INTEGER / TEXT | 操作者（匿名时为空） |
| auth_method | TEXT | `cookie` / `bearer` / `anonymous` |
| action / resource / target | TEXT | 操作 / 资源 / 目标标识 |
| before_json / after_json | TEXT | 变更前后快照（**不含**密码、令牌明文、连接串、问题原文） |
| reason | TEXT | 申请/变更理由 |
| ip / ua / request_id | TEXT | 链路信息 |
| result | TEXT | `ok` / `denied` / `failed` |
| role | TEXT | **M002**：操作者当时的角色 |

索引：`idx_ops_audit_ts(ts)`

### ops_tasks（任务）

| 列 | 类型 | 说明 |
|---|---|---|
| id | TEXT PK | 任务 id |
| type | TEXT | `ingest` / `reindex` / `eval_offline` / `graph_check` |
| lane | TEXT | `ingest`（1 worker）/ `job`（1 worker） |
| status | TEXT | `queued` / `running` / `succeeded` / `failed` / `canceled` / `interrupted` |
| params_json | TEXT | 任务参数（canonical 化后参与幂等键） |
| idem_key | TEXT | `hash(type + canonical(params))`；5 分钟窗口 |
| created_by | INTEGER | 发起人 |
| created_at / started_at / finished_at | TEXT | |
| cancel_requested_at | TEXT | cancel 只写这里，检查点生效 |
| checkpoint | TEXT | `parsed` / `embedded` / `inserting` / `manifest` |
| error_code / error_message | TEXT | 已脱敏，**无堆栈、无异常文本、无模块名** |
| result_json | TEXT | 结果摘要 |
| request_id | TEXT | **M002**：发起请求的 request_id |
| progress | INTEGER | **M002**：0~100 进度百分比 |

索引：`idx_ops_tasks_status(status)`、`idx_ops_tasks_idem(idem_key, created_at)`、`idx_ops_tasks_request(request_id)`（M002）

### ops_task_events（任务事件，只追加）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| task_id | TEXT | |
| seq | INTEGER | 任务内递增；`UNIQUE(task_id, seq)` |
| ts | TEXT | |
| level | TEXT | `info` / `warn` / `error` |
| event | TEXT | 事件名 |
| detail_json | TEXT | 详情（已脱敏） |

读侧：`GET /tasks/{id}/events?after_seq=`（增量轮询）

### ops_health_samples（健康采样）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| ts | TEXT | 采样时刻（60s 单例 daemon 线程） |
| kg / documents / cache | INTEGER | 0/1；**禁止** LLM ping |
| status | TEXT | `ok` / `degraded` / `unavailable`（与 `/api/v1/health` 同口径） |
| latency_ms | REAL | 本次探测耗时 |

索引：`idx_ops_health_ts(ts)`

### ops_metrics_hour（小时聚合）

| 列 | 类型 | 说明 |
|---|---|---|
| hour | TEXT PK | 小时桶（UTC，`YYYY-MM-DDTHH`） |
| ask_count | INTEGER | 该小时问答总量 |
| ok_count | INTEGER | **M002**：正常回答数 |
| error_count | INTEGER | 错误数 |
| degraded_count | INTEGER | 降级数 |
| p50_ms / p95_ms | REAL | 分位耗时 |
| cache_hit_count | INTEGER | 缓存命中数 |
| reliability_json / source_json | TEXT | 可靠性分布 / 来源分布 |
| updated_at | TEXT | 聚合刷新时间 |

**口径（互斥，定死）**：`ok_count + degraded_count + error_count = ask_count`
（常量见 `schema_contract.METRICS_HOUR_INVARIANT`）。

### ops_error_events（错误流水）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| ts | TEXT | |
| request_id | TEXT | 与响应体/X-Request-ID 同一个值 |
| code | TEXT | 业务错误码 |
| http_status | INTEGER | |
| query_type | TEXT | 22 类意图之一或空 |
| elapsed_ms | REAL | 总耗时 |
| stages_json | TEXT | 分段耗时 |
| sources_json | TEXT | 来源分布 |
| reliability | TEXT | 可靠性等级 |
| degraded | INTEGER | 0/1 |
| degraded_reason | TEXT | 降级原因（枚举，不含内部异常文本） |
| error_type | TEXT | 仅异常**类型名**（无堆栈、无 message） |
| kind | TEXT | **M002**：`server_error`(5xx) / `timeout`(504) / `rate_limited`(429) / `degraded`(degraded=true) / `unhandled`(未捕获异常) |

只收 5xx / 504 / 429 / degraded=true / 未捕获异常；`no_result` / `insufficient_evidence` /
`unsupported` **不进**错误流水，只进指标。

索引：`idx_ops_error_ts(ts)`、`idx_ops_error_rid(request_id)`、`idx_ops_error_kind_ts(kind, ts)`（M002）

### ops_config_requests（配置变更申请）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| key | TEXT | 仅白名单 5 个 key |
| current_value / requested_value | TEXT | 变更前 / 申请值（序列化后的字符串） |
| reason | TEXT | 申请理由 |
| requested_by / requested_at | INTEGER / TEXT | |
| applied_at / applied_by | TEXT / INTEGER | **未回填 applied_at 时不得生成 `runtime/config_override.json`** |
| status | TEXT | `requested` / `applied`（首期无审批状态机） |
| request_id | TEXT | |
| applied_note | TEXT | **M002**：回填备注 |

索引：`idx_ops_config_key(key, requested_at)`

## 三、枚举取值（与 `contexts/ops_console/domain/enums.py` 一致）

| 枚举 | 取值 |
|---|---|
| `Role` | `admin` / `maintainer` / `employee` |
| `TaskStatus` | `queued` / `running` / `succeeded` / `failed` / `canceled` / `interrupted` |
| `TaskLane` | `ingest` / `job` |
| `TaskType` | `ingest` / `reindex` / `eval_offline` / `graph_check` |
| `auth_method` | `cookie` / `bearer` / `anonymous` |
| 审计 `result` | `ok` / `denied` / `failed` |
| 任务 `checkpoint` | `parsed` / `embedded` / `inserting` / `manifest` |
| 错误 `kind` | `server_error` / `timeout` / `rate_limited` / `degraded` / `unhandled` |
| 配置 `status` | `requested` / `applied` |
| 健康 `status` | `ok` / `degraded` / `unavailable` |

## 四、保留策略

| 对象 | 保留 | 常量 |
|---|---|---|
| `runtime/logs/app.jsonl`（RotatingFileHandler 20MB×5） | 7 天 | `RETENTION_DAYS["runtime/logs/app.jsonl"]` |
| `ops_health_samples` | 7 天 | `RETENTION_DAYS["ops_health_samples"]` |
| `ops_error_events` | 30 天 | `RETENTION_DAYS["ops_error_events"]` |
| `ops_metrics_hour` | 90 天 | `RETENTION_DAYS["ops_metrics_hour"]` |
| `ops_audit_log` / `ops_sessions` / `ops_api_tokens` / `ops_task_events` | **方案未规定，暂不清理（待裁决）** | `RETENTION_DAYS[...] = None` |

## 五、迁移历史

| 版本 | 内容 |
|---|---|
| 1 | 建 10 张表 + 8 个索引（`M001`，**不得修改**） |
| 2 | 补 7 列（`ops_api_tokens.last_used_at` / `ops_audit_log.role` / `ops_tasks.request_id` / `ops_tasks.progress` / `ops_metrics_hour.ok_count` / `ops_error_events.kind` / `ops_config_requests.applied_note`）+ 3 索引（`idx_ops_sessions_expires` / `idx_ops_tasks_request` / `idx_ops_error_kind_ts`） |

迁移后 `PRAGMA user_version = 2`；版本只增不减（`apply_migrations` 不会回退版本，
遇到更高版本直接跳过）。
