/**
 * 管理后台假数据套件（D5）：normal / empty / error / edge 四套。
 *
 * - 用 `satisfies Record<AdminFixtureName, AdminFixtures>` 绑类型：字段名/枚举写错即编译失败；
 * - **禁止随机数据**：全部是固定字面量，时间统一用固定 UTC 串；
 * - **禁止真实个人信息**：账号一律「演示/示例」前缀，路径用占位目录，IP 用文档保留段。
 *
 * `adminMock.ts` 依据套件名选取数据，并在其上跑内存状态机
 * （confirm_token 一次性 / after_seq 增量 / 409 / 配置回填）。
 */
import type {
  AdminFixtureName,
  AdminFixtures,
  Capabilities,
  ChunksPage,
  ConfigChanges,
  ConfigSnapshot,
  DocumentsList,
  ErrorDetail,
  ErrorList,
  EvalReports,
  GraphPreview,
  GraphSample,
  GraphSchema,
  HealthCurrent,
  HealthHistory,
  MeResponse,
  MetricsSummary,
  OverviewResponse,
  PromptsInfo,
  RuntimeInfo,
  TaskDetail,
  TaskEvent,
  TaskList,
  TokenList,
  UserList,
  VersionsInfo,
} from './adminTypes'

const T0 = '2026-12-05T14:00:00.000Z'

/* ---------------------------------------------------------------- normal */

const normalMe: MeResponse = {
  username: 'demo-admin',
  display_name: '演示管理员',
  role: 'admin',
  permissions: [
    'overview:read',
    'health:read',
    'health:probe',
    'metrics:read',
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
    'eval:run',
    'users:read',
    'users:write',
    'tokens:read',
    'tokens:write',
  ],
  must_change_password: false,
}

const normalOverview: OverviewResponse = {
  maintenance: { active: false, task_id: null, since: null },
  health: 'degraded',
  dependencies: { knowledge_graph: true, documents: true, llm: true, cache: false },
  ask_count_24h: 128,
  error_count_24h: 3,
  degraded_count_24h: 12,
  p95_ms_24h: 1840.5,
  active_tasks: 0,
}

const normalRuntime: RuntimeInfo = {
  app_name: 'xinglin-health-qa',
  app_env: 'dev',
  app_version: '0.1.0',
  python_version: '3.12.10',
  pid: 4242,
  process_start_at: '2026-12-05T02:00:00.000Z',
  uptime_seconds: 43200,
  dependency_matrix: [
    { name: 'neo4j', required: true, available: true, note: '图谱只读客户端' },
    { name: 'milvus_lite', required: true, available: true, note: '单进程独占 milvus_medical.db' },
    { name: 'bge_m3', required: true, available: true, note: '预热已完成' },
    { name: 'redis', required: false, available: false, note: '本机无 Redis，cache=false 属常态' },
  ],
  warmup: {
    enabled: true,
    done: true,
    report: { knowledge_graph: true, documents: true, llm: true, elapsed_ms: 1520 },
  },
  documents_root: 'D:/大健康/runtime/documents',
  milvus_collection: 'medical_docs',
  kb_version: '05a3b0726ef2866c',
}

const normalHealthCurrent: HealthCurrent = {
  ts: T0,
  status: 'degraded',
  kg: true,
  documents: true,
  cache: false,
  latency_ms: 42.5,
}

const normalHealthHistory: HealthHistory = {
  window: '24h',
  samples: [
    { ts: '2026-12-05T12:00:00.000Z', status: 'ok', kg: true, documents: true, cache: false, latency_ms: 38.0 },
    { ts: '2026-12-05T13:00:00.000Z', status: 'degraded', kg: true, documents: true, cache: false, latency_ms: 41.2 },
    normalHealthCurrent,
  ],
}

const normalMetrics: MetricsSummary = {
  range: '24h',
  hours: [
    {
      hour: '2026-12-05T12',
      ask_count: 60,
      ok_count: 55,
      error_count: 1,
      degraded_count: 4,
      p50_ms: 620.0,
      p95_ms: 1700.0,
      cache_hit_count: 0,
      reliability: { supported: 40, partial: 12, unsupported: 4, unknown: 4 },
      sources: { knowledge_graph: 30, documents: 22, both: 8 },
    },
    {
      hour: '2026-12-05T13',
      ask_count: 68,
      ok_count: 58,
      error_count: 2,
      degraded_count: 8,
      p50_ms: 700.0,
      p95_ms: 1840.5,
      cache_hit_count: 0,
      reliability: { supported: 44, partial: 14, unsupported: 6, unknown: 4 },
      sources: { knowledge_graph: 34, documents: 26, both: 8 },
    },
  ],
  ask_count: 128,
  error_rate: 0.0234,
  degraded_rate: 0.0938,
  cache_hit_rate: 0,
  p50_ms: 660.0,
  p95_ms: 1840.5,
}

const normalVersions: VersionsInfo = {
  app_version: '0.1.0',
  pipeline_version: 's8',
  kb_version: '05a3b0726ef2866c',
  manifest_version: 2,
  embedding_model: 'BAAI/bge-m3',
  collection: 'medical_docs',
  chunk_size: 500,
  chunk_overlap: 80,
  ops_schema_version: 2,
}

const normalGraphSchema: GraphSchema = {
  node_labels: ['Drug', 'Disease', 'Symptom', 'Test', 'Treatment', 'Population'],
  relations: [
    { name: 'treats', label: '治疗', available: true, gap_note: null },
    { name: 'contraindicates', label: '禁忌', available: true, gap_note: null },
    { name: 'has_symptom', label: '症状', available: true, gap_note: null },
    { name: 'diagnoses', label: '诊断', available: true, gap_note: null },
    { name: 'drugs_of', label: '药物成分', available: false, gap_note: '数据缺口：暂无 drugs_of 三元组' },
  ],
}

const normalGraphPreview: GraphPreview = {
  query_type: 'drug_treatment',
  subject: '示例药物A',
  rows: [
    { subject: '示例药物A', relation: 'treats', object: '示例疾病甲' },
    { subject: '示例药物A', relation: 'contraindicates', object: '示例疾病乙' },
  ],
  truncated: false,
}

const normalGraphSample: GraphSample = {
  intent: 'drug_treatment',
  question: '示例药物A 可以治疗哪些疾病？',
  rows: normalGraphPreview.rows,
}

const normalDocuments: DocumentsList = {
  documents: [
    {
      doc_id: 'a1b2c3d4e5f6',
      file: '示例文献-01.pdf',
      sha256: 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2',
      size_bytes: 1_048_576,
      pages: 12,
      chunks: 48,
      has_text: true,
      in_manifest: true,
      in_store: true,
      consistent: true,
      archived_candidate: false,
    },
    {
      doc_id: 'b2c3d4e5f6a7',
      file: '示例文献-02.pdf',
      sha256: 'b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2c3',
      size_bytes: 2_097_152,
      pages: 20,
      chunks: 0,
      has_text: false,
      in_manifest: true,
      in_store: false,
      consistent: false,
      archived_candidate: true,
    },
  ],
  manifest_document_count: 25,
  store_document_count: 24,
  store_chunk_count: 617,
  consistent: false,
  archived_candidates: ['b2c3d4e5f6a7'],
}

const normalChunks: ChunksPage = {
  doc_id: 'a1b2c3d4e5f6',
  chunks: [
    { chunk_id: 0, page: 1, content: '示例文本块（第 1 页）。' },
    { chunk_id: 1, page: 2, content: '示例文本块（第 2 页）。' },
  ],
  limit: 20,
  total: 48,
}

const normalTasks: TaskList = {
  tasks: [
    {
      id: 'task-0001',
      type: 'graph_check',
      lane: 'job',
      status: 'succeeded',
      progress: 100,
      created_at: '2026-12-05T13:00:00.000Z',
      started_at: '2026-12-05T13:00:01.000Z',
      finished_at: '2026-12-05T13:00:09.000Z',
      cancel_requested_at: null,
      checkpoint: 'manifest',
      error_code: null,
      error_message: null,
      request_id: 'req-demo-0001',
      created_by: 1,
    },
  ],
  total: 1,
}

const normalTaskDetail: TaskDetail = {
  ...normalTasks.tasks[0],
  params: { query_type: 'drug_treatment' },
  result: { checked_relations: 5, missing: ['drugs_of'] },
  idem_key: 'idem-demo-0001',
}

const normalTaskEvents: TaskEvent[] = [
  { seq: 1, ts: '2026-12-05T13:00:01.000Z', level: 'info', event: 'started', detail: null },
  { seq: 2, ts: '2026-12-05T13:00:05.000Z', level: 'info', event: 'checkpoint', detail: { checkpoint: 'parsed' } },
  { seq: 3, ts: '2026-12-05T13:00:09.000Z', level: 'info', event: 'succeeded', detail: null },
]

const normalConfig: ConfigSnapshot = {
  items: [
    { key: 'retrieval_top_k', current: 6, override: null, editable: true, requires_restart: true, source: 'env' },
    { key: 'retrieval_budget_seconds', current: 1.2, override: null, editable: true, requires_restart: true, source: 'env' },
    { key: 'enable_subgraph', current: true, override: null, editable: true, requires_restart: true, source: 'env' },
    { key: 'enable_doc_multi_query', current: true, override: null, editable: true, requires_restart: true, source: 'env' },
    { key: 'warmup_on_startup', current: true, override: null, editable: true, requires_restart: true, source: 'env' },
    { key: 'answer_max_chars', current: 1200, override: null, editable: false, requires_restart: true, source: 'env' },
    { key: 'llm_max_tokens', current: 1024, override: null, editable: false, requires_restart: true, source: 'env' },
    { key: 'evidence_char_budget', current: 4000, override: null, editable: false, requires_restart: true, source: 'env' },
  ],
  masked: {
    llm_api_key: 'sk-****',
    neo4j_password: '****',
    milvus_token: '****',
  },
  override_path: 'D:/大健康/runtime/config_override.json',
  override_exists: false,
  config_write_enabled: false,
}

const normalConfigChanges: ConfigChanges = {
  changes: [
    {
      id: 1,
      key: 'retrieval_top_k',
      current_value: '6',
      requested_value: '8',
      reason: '示例：召回偏少',
      requested_by: 1,
      requested_at: '2026-12-05T13:10:00.000Z',
      applied_at: null,
      applied_by: null,
      status: 'requested',
      applied_note: null,
      request_id: 'req-demo-0002',
    },
  ],
  total: 1,
}

const normalErrors: ErrorList = {
  items: [
    {
      id: 1,
      ts: '2026-12-05T13:20:00.000Z',
      request_id: 'req-demo-0003',
      code: 'GATEWAY_TIMEOUT',
      http_status: 504,
      query_type: 'drug_treatment',
      elapsed_ms: 30000,
      reliability: null,
      degraded: false,
      kind: 'timeout',
    },
    {
      id: 2,
      ts: '2026-12-05T13:40:00.000Z',
      request_id: 'req-demo-0004',
      code: 'SERVICE_UNAVAILABLE',
      http_status: 503,
      query_type: null,
      elapsed_ms: 12.5,
      reliability: null,
      degraded: true,
      kind: 'degraded',
    },
  ],
  total: 2,
}

const normalErrorDetail: ErrorDetail = {
  request_id: 'req-demo-0003',
  ts: '2026-12-05T13:20:00.000Z',
  code: 'GATEWAY_TIMEOUT',
  http_status: 504,
  query_type: 'drug_treatment',
  elapsed_ms: 30000,
  stages: { rewrite: 120.0, retrieve: 21000.0, generate: 8800.0 },
  sources: { knowledge_graph: 3, documents: 5 },
  reliability: null,
  degraded: false,
  degraded_reason: null,
  error_type: 'TimeoutError',
  kind: 'timeout',
}

const normalCapabilities: Capabilities = {
  intents: [
    { value: 'drug_treatment', label: '药物治疗' },
    { value: 'drug_contraindication', label: '用药禁忌' },
    { value: 'symptom_query', label: '症状查询' },
  ],
  relations: normalGraphSchema.relations,
  switches: {
    enable_subgraph: true,
    enable_doc_multi_query: true,
    warmup_on_startup: true,
  },
  gaps: ['drugs_of：暂无三元组，相关问题会走文档兜底'],
}

const normalPrompts: PromptsInfo = {
  prompts: [
    { name: 'answer_system', sha256: 'c'.repeat(64), length: 1820 },
    { name: 'query_rewrite', sha256: 'd'.repeat(64), length: 640 },
  ],
}

const normalEvalReports: EvalReports = {
  reports: [
    { file: 'eval/reports/2026-12-05-demo.json', created_at: '2026-12-05T13:50:00.000Z', size_bytes: 20480 },
  ],
}

const normalUsers: UserList = {
  users: [
    {
      id: 1,
      username: 'demo-admin',
      display_name: '演示管理员',
      role: 'admin',
      is_active: true,
      must_change_password: false,
      last_login_at: '2026-12-05T13:00:00.000Z',
      created_at: '2026-12-01T00:00:00.000Z',
    },
    {
      id: 2,
      username: 'demo-maintainer',
      display_name: '示例运维员',
      role: 'maintainer',
      is_active: true,
      must_change_password: true,
      last_login_at: null,
      created_at: '2026-12-02T00:00:00.000Z',
    },
    {
      id: 3,
      username: 'demo-employee',
      display_name: '示例员工',
      role: 'employee',
      is_active: true,
      must_change_password: false,
      last_login_at: '2026-12-05T12:00:00.000Z',
      created_at: '2026-12-03T00:00:00.000Z',
    },
  ],
  total: 3,
}

const normalTokens: TokenList = {
  tokens: [
    {
      id: 1,
      name: '示例脚本令牌',
      scope: 'documents:read,documents:ingest',
      created_at: '2026-12-04T00:00:00.000Z',
      expires_at: null,
      revoked_at: null,
      last_used_at: '2026-12-05T12:30:00.000Z',
      created_by: 'demo-admin',
    },
  ],
  total: 1,
}

/* ---------------------------------------------------------------- normal 汇总 */

const normalFixtures: AdminFixtures = {
  me: normalMe,
  overview: normalOverview,
  runtime: normalRuntime,
  healthCurrent: normalHealthCurrent,
  healthHistory: normalHealthHistory,
  metrics: normalMetrics,
  versions: normalVersions,
  graphSchema: normalGraphSchema,
  graphPreview: normalGraphPreview,
  graphSample: normalGraphSample,
  documents: normalDocuments,
  chunks: normalChunks,
  tasks: normalTasks,
  taskDetail: normalTaskDetail,
  taskEvents: normalTaskEvents,
  config: normalConfig,
  configChanges: normalConfigChanges,
  errors: normalErrors,
  errorDetail: normalErrorDetail,
  capabilities: normalCapabilities,
  prompts: normalPrompts,
  evalReports: normalEvalReports,
  users: normalUsers,
  tokens: normalTokens,
}

/* ---------------------------------------------------------------- empty */

const emptyFixtures: AdminFixtures = {
  me: {
    username: 'demo-empty',
    display_name: '示例空账号',
    role: 'employee',
    permissions: [],
    must_change_password: false,
  },
  overview: {
    maintenance: { active: false, task_id: null, since: null },
    health: 'ok',
    dependencies: {},
    ask_count_24h: 0,
    error_count_24h: 0,
    degraded_count_24h: 0,
    p95_ms_24h: null,
    active_tasks: 0,
  },
  runtime: { ...normalRuntime, dependency_matrix: [], warmup: { enabled: false, done: false, report: null } },
  healthCurrent: { ts: T0, status: 'ok', kg: false, documents: false, cache: false, latency_ms: null },
  healthHistory: { window: '24h', samples: [] },
  metrics: {
    range: '24h',
    hours: [],
    ask_count: 0,
    error_rate: 0,
    degraded_rate: 0,
    cache_hit_rate: 0,
    p50_ms: null,
    p95_ms: null,
  },
  versions: normalVersions,
  graphSchema: { node_labels: [], relations: [] },
  graphPreview: { query_type: '', subject: '', rows: [], truncated: false },
  graphSample: { intent: '', question: '', rows: [] },
  documents: {
    documents: [],
    manifest_document_count: 0,
    store_document_count: 0,
    store_chunk_count: 0,
    consistent: true,
    archived_candidates: [],
  },
  chunks: { doc_id: '', chunks: [], limit: 20, total: 0 },
  tasks: { tasks: [], total: 0 },
  taskDetail: {
    id: '',
    type: 'graph_check',
    lane: 'job',
    status: 'queued',
    progress: 0,
    created_at: T0,
    started_at: null,
    finished_at: null,
    cancel_requested_at: null,
    checkpoint: null,
    error_code: null,
    error_message: null,
    request_id: null,
    created_by: null,
    params: {},
    result: null,
    idem_key: null,
  },
  taskEvents: [],
  config: { ...normalConfig, items: [], masked: {}, override_exists: false },
  configChanges: { changes: [], total: 0 },
  errors: { items: [], total: 0 },
  errorDetail: {
    request_id: '',
    ts: T0,
    code: 'INTERNAL_ERROR',
    http_status: 500,
    query_type: null,
    elapsed_ms: null,
    stages: {},
    sources: {},
    reliability: null,
    degraded: false,
    degraded_reason: null,
    error_type: null,
    kind: 'server_error',
  },
  capabilities: { intents: [], relations: [], switches: {}, gaps: [] },
  prompts: { prompts: [] },
  evalReports: { reports: [] },
  users: { users: [], total: 0 },
  tokens: { tokens: [], total: 0 },
}

/* ---------------------------------------------------------------- error */

const errorFixtures: AdminFixtures = {
  ...normalFixtures,
  overview: {
    maintenance: { active: true, task_id: 'task-0002', since: '2026-12-05T13:55:00.000Z' },
    health: 'unavailable',
    dependencies: { knowledge_graph: false, documents: true, llm: false, cache: false },
    ask_count_24h: 128,
    error_count_24h: 41,
    degraded_count_24h: 60,
    p95_ms_24h: 30000,
    active_tasks: 1,
  },
  runtime: {
    ...normalRuntime,
    dependency_matrix: normalRuntime.dependency_matrix.map((item) => ({
      ...item,
      available: item.required ? false : item.available,
    })),
    warmup: { enabled: true, done: false, report: null },
  },
  healthCurrent: { ts: T0, status: 'unavailable', kg: false, documents: true, cache: false, latency_ms: 30000 },
  metrics: {
    ...normalMetrics,
    ask_count: 128,
    error_rate: 0.3203,
    degraded_rate: 0.4688,
  },
  tasks: {
    tasks: [
      {
        id: 'task-0002',
        type: 'ingest',
        lane: 'ingest',
        status: 'failed',
        progress: 60,
        created_at: '2026-12-05T13:55:00.000Z',
        started_at: '2026-12-05T13:55:02.000Z',
        finished_at: '2026-12-05T13:58:00.000Z',
        cancel_requested_at: null,
        checkpoint: 'inserting',
        error_code: 'SERVICE_UNAVAILABLE',
        error_message: '依赖不可用（已脱敏）',
        request_id: 'req-demo-0005',
        created_by: 1,
      },
    ],
    total: 1,
  },
  taskDetail: {
    id: 'task-0002',
    type: 'ingest',
    lane: 'ingest',
    status: 'failed',
    progress: 60,
    created_at: '2026-12-05T13:55:00.000Z',
    started_at: '2026-12-05T13:55:02.000Z',
    finished_at: '2026-12-05T13:58:00.000Z',
    cancel_requested_at: null,
    checkpoint: 'inserting',
    error_code: 'SERVICE_UNAVAILABLE',
    error_message: '依赖不可用（已脱敏）',
    request_id: 'req-demo-0005',
    created_by: 1,
    params: { doc_ids: ['a1b2c3d4e5f6'], mode: 'ingest' },
    result: null,
    idem_key: 'idem-demo-0002',
  },
  taskEvents: [
    { seq: 1, ts: '2026-12-05T13:55:02.000Z', level: 'info', event: 'started', detail: null },
    { seq: 2, ts: '2026-12-05T13:56:00.000Z', level: 'warn', event: 'checkpoint', detail: { checkpoint: 'inserting' } },
    { seq: 3, ts: '2026-12-05T13:58:00.000Z', level: 'error', event: 'failed', detail: { error_code: 'SERVICE_UNAVAILABLE' } },
  ],
  errors: {
    items: [
      ...normalErrors.items,
      {
        id: 3,
        ts: '2026-12-05T13:58:00.000Z',
        request_id: 'req-demo-0005',
        code: 'SERVICE_MAINTENANCE',
        http_status: 503,
        query_type: null,
        elapsed_ms: 1.5,
        reliability: null,
        degraded: false,
        kind: 'server_error',
      },
      {
        id: 4,
        ts: '2026-12-05T13:59:00.000Z',
        request_id: 'req-demo-0006',
        code: 'RATE_LIMITED',
        http_status: 429,
        query_type: 'symptom_query',
        elapsed_ms: 0.8,
        reliability: null,
        degraded: false,
        kind: 'rate_limited',
      },
    ],
    total: 4,
  },
  errorDetail: {
    request_id: 'req-demo-0005',
    ts: '2026-12-05T13:58:00.000Z',
    code: 'SERVICE_MAINTENANCE',
    http_status: 503,
    query_type: null,
    elapsed_ms: 1.5,
    stages: { gate: 1.5 },
    sources: {},
    reliability: null,
    degraded: false,
    degraded_reason: null,
    error_type: null,
    kind: 'server_error',
  },
  config: { ...normalConfig, override_exists: false, config_write_enabled: false },
}

/* ---------------------------------------------------------------- edge */

const edgeFixtures: AdminFixtures = {
  ...normalFixtures,
  me: { ...normalMe, permissions: [], must_change_password: true },
  overview: {
    ...normalOverview,
    health: 'ok',
    ask_count_24h: 0,
    error_count_24h: 0,
    degraded_count_24h: 0,
    p95_ms_24h: 0,
  },
  healthCurrent: { ts: T0, status: 'ok', kg: true, documents: true, cache: true, latency_ms: 0 },
  metrics: {
    range: '30d',
    hours: [
      {
        hour: '2026-12-05T14',
        ask_count: 1,
        ok_count: 1,
        error_count: 0,
        degraded_count: 0,
        p50_ms: 0,
        p95_ms: 0,
        cache_hit_count: 1,
        reliability: { supported: 1 },
        sources: { documents: 1 },
      },
    ],
    ask_count: 1,
    error_rate: 0,
    degraded_rate: 0,
    cache_hit_rate: 1,
    p50_ms: 0,
    p95_ms: 0,
  },
  documents: {
    documents: [
      {
        doc_id: '000000000000',
        file: '示例-边界-文件名极长-' + 'x'.repeat(120) + '.pdf',
        sha256: '0'.repeat(64),
        size_bytes: 52_428_800,
        pages: 9999,
        chunks: 0,
        has_text: false,
        in_manifest: false,
        in_store: false,
        consistent: false,
        archived_candidate: true,
      },
    ],
    manifest_document_count: 0,
    store_document_count: 0,
    store_chunk_count: 0,
    consistent: false,
    archived_candidates: ['000000000000'],
  },
  chunks: { doc_id: '000000000000', chunks: [], limit: 1, total: 0 },
  tasks: {
    tasks: [
      {
        id: 'task-edge-0001',
        type: 'reindex',
        lane: 'ingest',
        status: 'interrupted',
        progress: 100,
        created_at: T0,
        started_at: T0,
        finished_at: null,
        cancel_requested_at: T0,
        checkpoint: 'manifest',
        error_code: null,
        error_message: null,
        request_id: null,
        created_by: null,
      },
    ],
    total: 1,
  },
  config: {
    ...normalConfig,
    items: normalConfig.items.map((item) =>
      item.key === 'retrieval_top_k' ? { ...item, override: 1, current: 1, source: 'override' } : item,
    ),
    override_exists: true,
    config_write_enabled: true,
  },
  errors: { items: [], total: 0 },
}

/* ---------------------------------------------------------------- 套件 */

/** 四套假数据；`satisfies` 保证字段名/枚举与 adminTypes.ts 完全一致。 */
export const ADMIN_FIXTURES = {
  normal: normalFixtures,
  empty: emptyFixtures,
  error: errorFixtures,
  edge: edgeFixtures,
} satisfies Record<AdminFixtureName, AdminFixtures>

export type { AdminFixtureName }
