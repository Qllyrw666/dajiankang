/**
 * 分段规则的推演表：文档 §三 的三张表就长在这里，测试直接遍历本文件。
 *
 * 为什么把用例单独成文件：规则表与验收表必须同源。改规则必须改这里，
 * 反之亦然，避免再次出现「实现按规则切 3 段、用例期望 4 段」的脱钩。
 *
 * 声明文案与实际后端保持一致：`Answer.render()` 把正文 + `提示：{notice}` + 声明
 * 用 `\n\n` 拼成 `answer` 字段，所以这里的所有样例都必须把声明算在正文里。
 */
import type { SegmentCtx, SegmentFallback, SegmentKind } from './answerSegments'

export const DISCLAIMER =
  '本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生。涉及用药、诊疗决策请咨询专业医师。'

/** 与 `api/mock.ts` 的 `ANSWER_MARKDOWN` 一致（改动需两边同步） */
export const ANSWER_MARKDOWN = `资料显示：难产（异常分娩）的常见表现包括**产程异常延长、宫缩乏力或过强、胎头下降停滞**，以及胎心监护出现异常图形。

常见相关因素：

- 骨盆狭窄或头盆不称
- 胎位异常（如臀位、横位）
- 胎儿过大或多胎妊娠
- 产妇精神紧张、体力消耗过度

需要提醒的是，上述表现提示存在风险，不能据此自行判断，应由产科医生结合产程图、超声与胎心监护综合评估。若出现产程停滞、阴道异常出血或胎动明显减少，应及时就医。`

export interface SegmentCase {
  name: string
  markdown: string
  ctx?: SegmentCtx
  expected: { kinds: SegmentKind[]; labels: string[] }
  fallbackReason?: SegmentFallback
}

export const SEGMENT_CASES: SegmentCase[] = [
  {
    name: '主样例：结论 + 引导句列表 + 列表后段落 + 声明（4 段）',
    markdown: `${ANSWER_MARKDOWN}\n\n${DISCLAIMER}`,
    ctx: { disclaimer: DISCLAIMER, notices: [], status: 'ok' },
    expected: {
      kinds: ['lead', 'section', 'plain', 'disclaimer'],
      labels: ['概述', '常见相关因素', '需要提醒的是', '免责声明'],
    },
  },
  {
    name: '降级回答：可用性说明 + 通用建议 + 声明（2 段）',
    markdown: `当前检索服务暂时不可用，无法给出有依据的回答。

通用建议：保持规律作息与均衡饮食，出现持续不适请及时就医。

${DISCLAIMER}`,
    ctx: { disclaimer: DISCLAIMER, notices: [], status: 'fallback' },
    expected: { kinds: ['lead', 'disclaimer'], labels: ['说明', '免责声明'] },
  },
  {
    name: '依据不足：提示段必须独立且可被「复制正文」排除（3 段）',
    markdown: `资料显示：

- 现有文献提示该问题与多种因素相关
- 样本量有限，结论尚不统一

提示：现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。

${DISCLAIMER}`,
    ctx: {
      disclaimer: DISCLAIMER,
      notices: ['现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。'],
      status: 'insufficient_evidence',
    },
    expected: {
      kinds: ['section', 'notice', 'disclaimer'],
      labels: ['资料显示', '提示', '免责声明'],
    },
  },
  {
    name: '加粗小标题 + 列表（1 段，copy 文本保留列表符号）',
    markdown: `**你可以先做的事**

- 多休息
- 多补水`,
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['你可以先做的事'] },
  },
  {
    name: '加粗标题后接冒号同行（1 段）',
    markdown: '**结论**：感冒多为自限性，多数 7~10 天自行缓解。',
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['结论'] },
  },
  {
    name: '句中加粗是强调，不是标题（1 段）',
    markdown: '普通感冒以**休息、补液和对症处理**为主，多数 7~10 天可自行缓解。',
    ctx: { status: 'ok' },
    expected: { kinds: ['lead'], labels: ['概述'] },
  },
  {
    name: '加粗标题后仅换行（breaks: true 下同一段落）',
    markdown: '**你可以先做的事**\n建议先卧床休息，再观察宫缩间隔变化。',
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['你可以先做的事'] },
  },
  {
    name: '加粗标题后空格接正文（1 段）',
    markdown: '**需要提醒的是** 出现持续高热应及时就医。',
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['需要提醒的是'] },
  },
  {
    name: '真实排版：`**先给结论：**` 标题去掉尾冒号（1 段）',
    markdown: `**先给结论：**

现有资料只收录了难产的治疗方式大类，没有收录具体护理操作。`,
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['先给结论'] },
  },
  {
    name: 'R4 闸 2：列表后的回指短句不切（1 段）',
    markdown: `**注意事项**

- 规律饮食
- 适量饮水

以上都要注意。`,
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['注意事项'] },
  },
  {
    name: 'R4：列表后的「因此…」是新话题，要切（2 段）',
    markdown: `**注意事项**

- 规律饮食
- 适量饮水

因此，出现下列情况应立即就医：持续高热超过 3 天、呼吸困难或出现意识改变。`,
    ctx: { status: 'ok' },
    expected: {
      kinds: ['section', 'plain'],
      labels: ['注意事项', '因此，出现下列情况应立即就医'],
    },
  },
  {
    name: 'R3 下边界：3 字引导句不作标题，段内有列表时叫「要点」',
    markdown: `资料显示：该病的日常处理以休息为主，具体可参考下列内容。

如下：

- 多休息
- 多补水`,
    ctx: { status: 'ok' },
    expected: { kinds: ['lead', 'plain'], labels: ['概述', '要点'] },
  },
  {
    name: 'R4 闸 2：「以上腹部疼痛…」被回指词拦下（安全侧，1 段）',
    markdown: `**注意事项**

- 规律饮食

以上腹部疼痛为主要表现，伴恶心呕吐，需警惕胆囊炎可能。`,
    ctx: { status: 'ok' },
    expected: { kinds: ['section'], labels: ['注意事项'] },
  },
  {
    name: '表格与代码块：不因内部空行误切',
    markdown: `资料显示：检查结果如下。

| 项目 | 参考值 |
| --- | --- |
| 血压 | 90-140 |

\`\`\`text
记录要点
  - 时间
\`\`\``,
    ctx: { status: 'ok' },
    expected: { kinds: ['lead'], labels: ['概述'] },
  },
  {
    name: '未拿到 disclaimer 时，仅一段正文仍可正常分段',
    markdown: '资料显示：规律作息有助于改善睡眠质量。',
    ctx: { disclaimer: '', status: 'ok' },
    expected: { kinds: ['lead'], labels: ['概述'] },
  },
  {
    name: '未拿到 disclaimer 时，末段仍按正则识别为声明（首帧场景）',
    markdown: `资料显示：规律作息有助于改善睡眠质量。

${DISCLAIMER}`,
    ctx: { disclaimer: '', status: 'ok' },
    expected: { kinds: ['lead', 'disclaimer'], labels: ['概述', '免责声明'] },
  },
]
