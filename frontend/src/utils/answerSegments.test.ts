/**
 * 分段规则回归：锁住三件最容易改坏的事
 * 1. 加粗「强调」被误判成小标题（R2 正向白名单）；
 * 2. 声明 / 提示段被并进上一段（R7 先于 R3/R4）；
 * 3. 解析异常导致回答变空白（fail-safe 降级单段）。
 */
import { describe, expect, it } from 'vitest'

import { parseAnswerSegments } from './answerSegments'
import { ANSWER_MARKDOWN, DISCLAIMER, SEGMENT_CASES } from './answerSegments.cases'
import { ANSWER_FIXTURES } from './__fixtures__/answers.sample'
import { parseMarkdown, toAnswerText } from './markdown'

/** 断言前的空白归一化：只抹掉排版差异，不抹掉换行结构 */
function normalize(text: string): string {
  return text.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim()
}

describe('规则推演表（文档 §三 同源数据）', () => {
  for (const testCase of SEGMENT_CASES) {
    it(testCase.name, () => {
      const result = parseAnswerSegments(testCase.markdown, testCase.ctx)
      expect(result.fallbackReason).toBeNull()
      expect(result.segments.map((segment) => segment.kind)).toEqual(testCase.expected.kinds)
      expect(result.segments.map((segment) => segment.label)).toEqual(testCase.expected.labels)
      expect(result.segments.every((segment) => segment.html.trim().length > 0)).toBe(true)
    })
  }
})

describe('复制文本', () => {
  it('加粗标题段保留列表符号且不残留 ** 记号', () => {
    const result = parseAnswerSegments('**你可以先做的事**\n\n- 多休息\n- 多喝水', { status: 'ok' })
    const text = result.segments[0].text
    expect(text).toContain('你可以先做的事')
    expect(text).toContain('· 多休息')
    expect(text).not.toContain('**')
  })

  it('表格按单元格连线，代码块内容原样保留', () => {
    const markdown = [
      '资料显示：参考范围见下表。',
      '',
      '| 项目 | 参考值 |',
      '| --- | --- |',
      '| 血压 | 90-140 |',
      '',
      '```text',
      '记录要点',
      '  - 时间',
      '```',
    ].join('\n')
    const result = parseAnswerSegments(markdown)
    expect(result.segments).toHaveLength(1)
    expect(result.segments[0].text).toContain('项目 | 参考值')
    expect(result.segments[0].text).toContain('血压 | 90-140')
    expect(result.segments[0].text).toContain('记录要点')
  })

  it('全文口径 = 各段文本拼接（两个复制入口不会出现两种格式）', () => {
    const markdown = `${ANSWER_MARKDOWN}\n\n${DISCLAIMER}`
    const result = parseAnswerSegments(markdown, { disclaimer: DISCLAIMER, status: 'ok' })
    const joined = result.segments.map((segment) => segment.text).join('\n\n')
    expect(normalize(joined)).toBe(normalize(toAnswerText(parseMarkdown(markdown))))
  })

  it('「复制正文」排除提示段与声明段', () => {
    const result = parseAnswerSegments(
      `资料显示：结论尚不统一。

- 部分研究提示与作息相关

提示：现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。

${DISCLAIMER}`,
      { disclaimer: DISCLAIMER, status: 'insufficient_evidence' },
    )
    const body = result.segments.filter(
      (segment) => segment.kind !== 'notice' && segment.kind !== 'disclaimer',
    )
    expect(body).toHaveLength(1)
    expect(body[0].text).toContain('结论尚不统一')
    expect(body[0].text).not.toContain('现有资料中未找到充分依据')
  })
})

describe('fail-safe：解析异常绝不允许回答变空白', () => {
  it('空输入不产出段', () => {
    const result = parseAnswerSegments('   ')
    expect(result.segments).toHaveLength(0)
    expect(result.fallbackReason).toBe('empty')
  })

  it('段数超过上限时降级为单段（保留全文）', () => {
    const markdown = Array.from(
      { length: 14 },
      (_, index) => `## 第 ${index + 1} 部分\n\n这一部分用于验证段数上限，内容长度足够触发切段。`,
    ).join('\n\n')
    const result = parseAnswerSegments(markdown)
    expect(result.fallbackReason).toBe('too-many')
    expect(result.segments).toHaveLength(1)
    expect(result.segments[0].text).toContain('第 14 部分')
    expect(result.segments[0].html.trim().length).toBeGreaterThan(0)
  })

  it('parse 抛异常时降级为单段且仍有 HTML', () => {
    const result = parseAnswerSegments(
      `${ANSWER_MARKDOWN}\n\n${DISCLAIMER}`,
      { disclaimer: DISCLAIMER, status: 'ok' },
      {
        parse: () => {
          throw new Error('boom')
        },
      },
    )
    expect(result.fallbackReason).toBe('parse-error')
    expect(result.segments).toHaveLength(1)
    expect(result.segments[0].label).toBe('回答')
    expect(result.segments[0].html.trim().length).toBeGreaterThan(0)
  })
})

describe('语料快照：段数区间与 label 序列', () => {
  for (const fixture of ANSWER_FIXTURES) {
    it(fixture.name, () => {
      const result = parseAnswerSegments(fixture.markdown, {
        disclaimer: DISCLAIMER,
        status: fixture.status ?? 'ok',
      })
      expect(result.fallbackReason).toBeNull()
      expect(result.segments.map((segment) => segment.label)).toEqual(fixture.expectedLabels)
      expect(result.segments.length).toBeGreaterThanOrEqual(2)
      expect(result.segments.length).toBeLessThanOrEqual(8)
      // 声明段恰好一个、且必须落在末尾
      const disclaimerIndexes = result.segments
        .map((segment, index) => (segment.kind === 'disclaimer' ? index : -1))
        .filter((index) => index >= 0)
      expect(disclaimerIndexes).toEqual([result.segments.length - 1])
    })
  }
})
