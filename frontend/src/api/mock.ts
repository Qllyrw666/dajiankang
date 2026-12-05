/**
 * Mock 数据源：与真实接口同签名，仅用于无后端环境预览 UI。
 *
 * 重要：这里的枚举值必须与后端一致（`medical_document` / `partially_supported` /
 * `knowledge_graph`）。上一版 mock 用 `documents` / `partial` 这类虚构值，
 * 掩盖了前端标签映射错误，真实联调才暴露——不要再回退。
 */
import rawLabels from './labels.json'
import { ApiError } from './client'
import type { AskResponse, EvidenceItem, HealthResponse, MetaResponse } from './types'

const DISCLAIMER =
  '本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生。涉及用药、诊疗决策请咨询专业医师。'

/** 支持取消的等待：用户点「停止」时立即结束，不留下悬挂 Promise */
function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError('CANCELED', '已停止本次请求。'))
      return
    }
    const onAbort = (): void => {
      window.clearTimeout(timer)
      reject(new ApiError('CANCELED', '已停止本次请求。'))
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

const ANSWER_MARKDOWN = `资料显示：难产（异常分娩）的常见表现包括**产程异常延长、宫缩乏力或过强、胎头下降停滞**，以及胎心监护出现异常图形。

常见相关因素：

- 骨盆狭窄或头盆不称
- 胎位异常（如臀位、横位）
- 胎儿过大或多胎妊娠
- 产妇精神紧张、体力消耗过度

需要提醒的是，上述表现提示存在风险，不能据此自行判断，应由产科医生结合产程图、超声与胎心监护综合评估。若出现产程停滞、阴道异常出血或胎动明显减少，应及时就医。`

function evidence(): EvidenceItem[] {
  return [
    {
      source_type: 'knowledge_graph',
      source_name: '知识图谱/疾病症状',
      excerpt: '难产 临床表现 产程异常延长、宫缩乏力、胎头下降停滞',
      score: 1,
    },
    {
      source_type: 'medical_document',
      source_name: '妊娠期并发症诊疗进展.pdf',
      excerpt:
        '产程异常延长是异常分娩的常见表现之一，需结合产程图与胎心监护综合判断，必要时及时终止妊娠。',
      score: 0.72,
    },
    {
      source_type: 'medical_document',
      source_name: '产科急症处理规范.pdf',
      excerpt: '出现宫缩乏力、胎头下降停滞时，应评估头盆关系并排除胎位异常。',
      score: 0.61,
    },
  ]
}

interface MockRule {
  keywords: string[]
  build: () => AskResponse
  delayMs?: number
}

function baseAnswer(overrides: Partial<AskResponse> = {}): AskResponse {
  return {
    answer: `${ANSWER_MARKDOWN}\n\n${DISCLAIMER}`,
    status: 'ok',
    reliability: 'supported',
    notices: [],
    query_type: 'disease_symptoms',
    evidence_count: 3,
    sources: ['knowledge_graph', 'medical_document'],
    degraded: false,
    request_id: Math.random().toString(16).slice(2, 18),
    evidence: evidence(),
    ...overrides,
  }
}

const RULES: MockRule[] = [
  {
    keywords: ['限流', '太快'],
    delayMs: 400,
    build: () => {
      throw new ApiError('RATE_LIMITED', '请求过于频繁，请稍后再试。', '', 429, 8)
    },
  },
  {
    keywords: ['拒绝', '删除', '删掉', '管理员'],
    delayMs: 500,
    build: () => {
      throw new ApiError(
        'QUERY_REJECTED',
        '该问题包含不被允许的操作请求，系统已拒绝执行。',
        '',
        400,
      )
    },
  },
  {
    keywords: ['超时', '卡住'],
    delayMs: 1200,
    build: () => {
      throw new ApiError('GATEWAY_TIMEOUT', '服务暂时不可用，请稍后重试或联系系统维护人员。', '', 504)
    },
  },
  {
    keywords: ['不可用', '故障'],
    delayMs: 900,
    build: () => {
      throw new ApiError(
        'SERVICE_UNAVAILABLE',
        '服务暂时不可用，请稍后重试或联系系统维护人员。',
        '',
        503,
      )
    },
  },
  {
    keywords: ['降级', 'fallback'],
    delayMs: 1000,
    build: () =>
      baseAnswer({
        status: 'fallback',
        reliability: 'unknown',
        degraded: true,
        evidence_count: 0,
        sources: [],
        evidence: [],
        query_type: null,
        notices: [],
        answer: `当前检索服务暂时不可用，无法给出有依据的回答。\n\n通用建议：保持规律作息与均衡饮食，出现持续不适请及时就医。\n\n${DISCLAIMER}`,
      }),
  },
  {
    keywords: ['依据不足', '依据'],
    delayMs: 1100,
    build: () =>
      baseAnswer({
        status: 'insufficient_evidence',
        reliability: 'partially_supported',
        evidence_count: 1,
        sources: ['medical_document'],
        evidence: evidence().slice(1, 2),
        notices: ['现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。'],
        answer: `资料显示：\n\n- 现有文献提示该问题与多种因素相关\n- 样本量有限，结论尚不统一\n\n提示：现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。\n\n${DISCLAIMER}`,
      }),
  },
  {
    keywords: ['无结果', '不存在', '没有资料'],
    delayMs: 800,
    build: () =>
      baseAnswer({
        status: 'no_result',
        reliability: 'unsupported',
        evidence_count: 0,
        sources: [],
        evidence: [],
        query_type: null,
        answer: `当前知识库中未检索到与您问题直接相关的信息，暂无足够依据作答。\n\n提示：现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。\n\n${DISCLAIMER}`,
      }),
  },
  {
    // 分段复制的演示样例：引导句+列表（R3）、列表后的收尾段（R4）、加粗小标题
    keywords: ['可以先做', '护理', '产程'],
    delayMs: 900,
    build: () =>
      baseAnswer({
        query_type: 'disease_prevention',
        answer: `资料显示：难产的常见表现包括**产程异常延长、宫缩乏力或过强、胎头下降停滞**。

你可以先做的事：

- 记录宫缩开始时间、间隔与持续时间
- 留意胎动次数的变化
- 出现异常时及时联系产科医生

**需要提醒的是**，上述表现提示存在风险，不能据此自行判断，应由产科医生结合产程图与胎心监护综合评估。若出现产程停滞、阴道异常出血或胎动明显减少，应及时就医。

${DISCLAIMER}`,
      }),
  },
  {
    keywords: ['感冒', '吃什么药'],
    delayMs: 700,
    build: () =>
      baseAnswer({
        query_type: 'disease_treatment',
        answer: `普通感冒以**休息、补液和对症处理**为主，多数 7~10 天可自行缓解。\n\n不建议自行常规使用抗生素；解热镇痛药需按说明书剂量使用，避免多种复方感冒药叠加导致同一成分过量。\n\n若出现持续高热超过 3 天、呼吸困难、意识改变，应及时就医。\n\n${DISCLAIMER}`,
      }),
  },
]

export async function mockAsk(
  question: string,
  options: { signal?: AbortSignal } = {},
): Promise<AskResponse> {
  const rule = RULES.find((item) => item.keywords.some((keyword) => question.includes(keyword)))
  await delay(rule?.delayMs ?? 700 + Math.round(Math.random() * 900), options.signal)
  if (rule) return rule.build()

  return baseAnswer({
    answer: `${ANSWER_MARKDOWN}\n\n（本次回答来自本地 Mock 数据，仅用于界面预览。接入真实后端后，回答由知识图谱与医学文献检索生成。）\n\n${DISCLAIMER}`,
  })
}

export async function mockMeta(): Promise<MetaResponse> {
  await delay(120)
  return {
    query_types: Object.entries(rawLabels.query_types).map(([value, label]) => ({ value, label })),
    sources: Object.entries(rawLabels.sources).map(([value, label]) => ({ value, label })),
    reliability_levels: Object.entries(rawLabels.reliability_levels).map(([value, label]) => ({
      value,
      label,
    })),
    max_question_length: 200,
    disclaimer: DISCLAIMER,
    conversation_memory: true,
    optional_dependencies: ['cache'],
  }
}

export async function mockHealth(): Promise<HealthResponse> {
  await delay(260)
  return {
    status: 'degraded',
    service: '杏林大健康 AI 问答系统',
    env: 'dev',
    dependencies: {
      knowledge_graph: true,
      documents: true,
      llm: true,
      cache: false,
    },
    request_id: 'mock-health-0001',
  }
}

export async function mockCreateSession(): Promise<string> {
  await delay(180)
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4)
}
