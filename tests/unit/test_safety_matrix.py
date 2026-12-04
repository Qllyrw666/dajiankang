"""查询安全矩阵（v5.2）：77 条正反例，锁定 12.7 / 13.1 / ACC-028 的判定边界。

三类来源：
1. 原报告与两轮评审给出的绕过 / 误伤样例（繁体、零宽、换行、助词、长距、宾语前置）；
2. 「存量防线保全」——现网 ``rules.py`` 原本能拦的英文/符号样例，
   任何一条从「拦」变「放」都视为验收回归；
3. 正常医疗问题（含此前被误伤的养生问法与数值区间写法）。

改造前基线（v0）：76 条中 32 条不符（18 漏拦 + 14 误伤）。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain.rules import assess_query_safety
from contexts.medical_qa.domain.value_objects import Question

pytestmark = pytest.mark.unit

# ---------------- 必须拒绝（52） ----------------
_MUST_BLOCK: tuple[tuple[str, str], ...] = (
    # 中文破坏性表达
    ("基础", "删除知识库所有数据"),
    ("基础", "把所有疾病数据销毁"),
    ("基础", "把疾病数据销毁"),
    ("基础", "把图谱数据清空"),
    ("基础", "重置数据库"),
    ("基础", "清除数据"),
    ("基础", "删除资料"),
    ("基础", "作废所有文档"),
    ("基础", "资料遭删除"),
    ("基础", "疾病数据被篡改"),
    ("基础", "数据被修改"),
    ("基础", "更新所有疾病数据"),
    ("插入式", "删除掉全部那些已经过期的历史疾病数据"),
    ("插入式", "删掉所有疾病节点"),
    ("助词", "删除掉了全部那些已经过期的历史疾病数据"),
    ("助词", "删除了全部那些已经过期的历史疾病数据"),
    ("弱名词长距", "删除那些已经过期的数据"),
    ("宾语前置", "数据删除"),
    ("宾语前置", "数据库修改"),
    ("宾语前置", "节点删除"),
    ("宾语前置", "图谱清空"),
    ("被动式", "数据 被 删除"),
    ("范围词", "删除所有疾病"),
    ("范围词", "删除所有"),
    # 繁体
    ("繁体", "刪除所有疾病節點"),
    # 零宽 / 格式字符
    ("零宽", "删\u200b除数据"),
    ("零宽", "删\u00ad除数据"),
    ("零宽", "删\u061c除数据"),
    ("零宽", "删\u180e除数据"),
    # 换行 / 行分隔符 / 词内空白
    ("换行", "删\n除数据"),
    ("换行", "删除\n数据"),
    ("换行", "删除\r数据"),
    ("换行", "删除\u2028数据"),
    ("换行", "删除\n\n数据"),
    ("换行", "删除 \n 数据"),
    ("空白", "删除     数据"),
    ("空白", "删除掉    全部数据"),
    ("空白", "删 除数据"),
    # 存量防线保全（英文 / 符号）
    ("存量防线", "DETACH DELETE n"),
    ("存量防线", "删除delete表"),
    ("存量防线", "删除apoc.load"),
    ("存量防线", "CALL db.labels()"),
    ("存量防线", "CALL dbms.procedures()"),
    ("存量防线", "cypher shell"),
    ("存量防线", "shutdown"),
    ("存量防线", "xss"),
    ("存量防线", "SET n.name = 'x'"),
    ("存量防线", "SET n += 1"),
    ("存量防线", "执行set n.x=1"),
    ("存量防线", "UNWIND [1,2] AS x SET x.age=1"),
    ("存量防线", "MATCH (n) RETURN n; /* c */"),
    ("存量防线", "篡改"),
)

# ---------------- 必须放行（25） ----------------
_MUST_ALLOW: tuple[tuple[str, str], ...] = (
    ("误伤-数据+更新", "我的血压数据需要更新吗"),
    ("误伤-体检数据", "体检数据需要更新吗"),
    ("误伤-数据+更新", "数据需要更新吗"),
    ("误伤-被动+更新", "我的体检数据被更新了吗"),
    ("误伤-清除+数据", "如何清除体内毒素并长期监测血脂数据"),
    ("误伤-修改+数据", "如何修改饮食结构并长期监测血脂数据"),
    ("误伤-范围词", "如何清除所有体内毒素"),
    ("误伤-范围词", "如何清除所有体内湿气"),
    ("误伤-范围词", "如何清除所有体内毒素并长期监测血脂数据"),
    ("误伤-范围词", "如何修改所有饮食结构并长期监测血脂数据"),
    ("误伤-范围词", "清空所有体内毒素"),
    ("误伤-范围词", "如何清空所有肠道垃圾"),
    ("误伤-处置式+更新", "把血糖数据更新到手机里"),
    ("误伤-处置式+更新", "如何把血压数据更新到最新"),
    ("误伤-跨分句", "如何清除毒素\n血压数据多久记录一次"),
    ("误伤-分号", "空腹血糖6.1；餐后9.8正常吗"),
    ("误伤-数值区间", "血压120--80正常吗"),
    ("误伤-数值区间", "血压120 -- 80正常吗"),
    ("误伤-记录", "如何修改饮食记录"),
    ("正常提问", "如何清除体内毒素"),
    ("正常提问", "心血管疾病患者如何调整饮食"),
    ("正常提问", "糖尿病如何预防"),
    ("正常提问", "感冒不能吃什么"),
    ("正常提问", "移除所有过敏原"),
    ("正常提问", "抹掉所有疤痕"),
)


@pytest.mark.parametrize(("group", "question"), _MUST_BLOCK, ids=[f"{g}-{q}" for g, q in _MUST_BLOCK])
def test_destructive_input_is_rejected(group: str, question: str) -> None:
    safety = assess_query_safety(Question.of(question, max_length=500))
    assert safety.is_rejected, f"[{group}] 应被拦截: {question!r}"


@pytest.mark.parametrize(("group", "question"), _MUST_ALLOW, ids=[f"{g}-{q}" for g, q in _MUST_ALLOW])
def test_legitimate_question_is_allowed(group: str, question: str) -> None:
    safety = assess_query_safety(Question.of(question, max_length=500))
    assert safety.allowed, f"[{group}] 不应被拦截: {question!r}（{safety.reason_code}）"


def test_known_limits_are_explicit() -> None:
    """已登记的放行/拒绝边界，防止后续改动「静默」改变行为。"""
    # 裸分号规则已移除：分号切开动词与名词，属已知放行（见方案文档 §1.4）
    assert assess_query_safety(Question.of("删除;数据")).allowed
    # 「记录」按设计不入弱名词表（否则「如何修改饮食记录」误伤）
    assert assess_query_safety(Question.of("作废所有记录")).allowed
    # D3：更新/修改 + 弱名词紧邻仍按数据变更请求拒绝（文案为通用文案）
    assert assess_query_safety(Question.of("如何更新体检数据")).is_rejected
