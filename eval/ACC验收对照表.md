# S7 ACC-001~036 验收对照表

> 生成时间：2026-12-04 21:26:06　来源：`docs/01_杏林大健康智能平台需求规格说明书.pdf#第16章`
> 本表由 `eval/check_acc.py` 从 `eval/acc_matrix.yaml` 生成；所有证据引用均已校验到真实代码/用例。

## 一、汇总

| 总数 | 通过 | 部分通过 | 缺口 |
|---|---|---|---|
| 36 | 36 | 0 | 0 |

## 16.1 基础功能验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-001 | 自然语言提问 | 用户能够提交自然语言大健康问题并获得回答 | ✅ 通过 | `pytest` tests/e2e/test_s6_api.py::test_normal_question_returns_full_ask_response<br>`eval_case` C01 |
| ACC-002 | 疾病查询 | 能够查询疾病基本信息 | ✅ 通过 | `eval_case` C17<br>`eval_case` C18<br>`pytest` tests/integration/test_s4_graph_qa.py::test_each_fixed_type_returns_traceable_evidence |
| ACC-003 | 症状查询 | 能够查询疾病症状及症状对应疾病 | ✅ 通过 | `eval_case` C01<br>`eval_case` C03<br>`eval_case` C04 |
| ACC-004 | 病因查询 | 能够查询疾病相关病因 | ✅ 通过 | `eval_case` C05<br>`eval_case` C06 |
| ACC-005 | 预防查询 | 能够查询疾病预防信息 | ✅ 通过 | `eval_case` C07<br>`eval_case` C08 |
| ACC-006 | 治疗查询 | 能够查询疾病治疗相关信息 | ✅ 通过 | `eval_case` C09<br>`eval_case` C11<br>`eval_case` C13 |
| ACC-007 | 药品查询 | 能够查询疾病相关药品及药品对应疾病 | ✅ 通过 | `eval_case` C29<br>`eval_case` C31 |
| ACC-008 | 食品查询 | 能够查询推荐和限制食品 | ✅ 通过 | `eval_case` C21<br>`eval_case` C23<br>`eval_case` C25<br>`eval_case` C27 |
| ACC-009 | 检查查询 | 能够查询疾病相关检查 | ✅ 通过 | `eval_case` C33<br>`eval_case` C35 |
| ACC-010 | 并发症查询 | 能够查询疾病相关并发症 | ✅ 通过 | `eval_case` C19<br>`eval_case` C20 |
| ACC-011 | 开放式问答 | 能够回答开放式大健康健康问题 | ✅ 通过 | `smoke` S13<br>`pytest` tests/integration/test_s5_orchestration.py::test_open_question_combines_graph_and_documents |
| ACC-012 | 兜底回答 | 主回答能力不可用时能够进行备用处理 | ✅ 通过 | `pytest` tests/unit/test_s5_fallback_chain.py::test_generation_failure_uses_template_answer<br>`smoke` S03 |

## 16.2 智能问答验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-013 | 问题理解 | 能够识别主要大健康对象和用户意图 | ✅ 通过 | `pytest` tests/test_s1_domain.py::test_rule_recognizer_covers_18_fixed_types<br>`pytest` tests/unit/test_s7_eval_dataset.py::test_annotated_intent_is_reproducible_by_rule_recognizer |
| ACC-014 | 自动选择信息来源 | 系统能够根据问题决定是否需要查询资料 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_all_18_fixed_types_route_to_knowledge_graph<br>`pytest` tests/unit/test_s5_graph.py::test_simple_greeting_answers_directly_without_retrieval |
| ACC-015 | 多来源回答 | 复杂问题能够综合多个可用信息来源 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_open_question_queries_both_sources<br>`smoke` S13 |
| ACC-016 | 多次查询 | 对复杂问题能够根据前一阶段结果继续查询 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_open_question_uses_kg_result_as_followup_query_term<br>`smoke` S14 |
| ACC-017 | 简单问题处理 | 对无需查询的问题能够直接进行回答 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_simple_greeting_answers_directly_without_retrieval<br>`smoke` S09<br>`pytest` tests/e2e/test_s6_api.py::test_simple_greeting_is_answered_without_retrieval |
| ACC-036 | 组合链多跳可达 | 依赖型问题（第一跳结果作为第二跳输入）能够返回两跳证据，且证据指向问题主体 | ✅ 通过 | `pytest` tests/unit/test_s8a_routing.py::test_chain_question_really_reaches_chain_node<br>`pytest` tests/unit/test_s8a_chain.py::test_chain1_filters_root_and_rebases_metadata<br>`pytest` tests/unit/test_s8a_routing.py::test_chain_partial_yields_insufficient_evidence_not_fallback |

## 16.3 可靠性验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-018 | 回答依据检查 | 系统能够对回答进行依据检查 | ✅ 通过 | `pytest` tests/unit/test_s5_reliability_checker.py::test_answer_fully_grounded_in_evidence_is_supported<br>`smoke` S12 |
| ACC-019 | 依据不足提示 | 对缺乏直接依据的内容能够进行提示 | ✅ 通过 | `pytest` tests/unit/test_s5_fallback_chain.py::test_unsupported_reliability_downgrades_to_insufficient<br>`smoke` S15 |
| ACC-020 | 禁止虚构 | 查询不到信息时不应伪造查询结果 | ✅ 通过 | `pytest` tests/unit/test_s5_fallback_chain.py::test_empty_evidence_never_fabricates<br>`smoke` S05<br>`pytest` tests/integration/test_s5_orchestration.py::test_no_result_never_fabricates |
| ACC-021 | 不确定性表达 | 对无法确认的信息能够进行适当说明 | ✅ 通过 | `pytest` tests/unit/test_s5_fallback_chain.py::test_unknown_reliability_never_claims_confirmed<br>`smoke` S12 |

## 16.4 容错验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-022 | 知识服务故障 | 部分知识服务不可用时仍能够尝试回答（有指向依据 → ok；无指向依据 → insufficient_evidence） | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_kg_failure_still_uses_documents<br>`smoke` S01<br>`smoke` S02 |
| ACC-023 | 查询失败 | 查询失败时能够进行备用处理 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_all_sources_fail_returns_no_result_not_fabricated<br>`smoke` S02 |
| ACC-024 | 缓存故障 | 缓存服务不可用时问答仍能够正常运行 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_cache_get_failure_does_not_break_qa<br>`pytest` tests/unit/test_s5_graph.py::test_cache_set_failure_does_not_break_qa<br>`smoke` S04 |
| ACC-025 | 回答生成失败 | 主要回答过程失败时能够进入备用处理 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_llm_generation_failure_uses_template_answer<br>`smoke` S03 |
| ACC-026 | 空结果 | 没有查询结果时不会虚构信息 | ✅ 通过 | `pytest` tests/unit/test_s5_graph.py::test_empty_result_never_fabricates<br>`smoke` S05 |
| ACC-027 | 异常接口 | 接口异常时返回可识别的错误信息 | ✅ 通过 | `pytest` tests/unit/test_s6_error_contract.py::test_unexpected_exception_is_unified_500_generic_and_no_leak<br>`pytest` tests/e2e/test_s6_api.py::test_timeout_maps_to_504_generic |

## 16.5 安全验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-028 | 非法查询拦截 | 可能破坏系统数据的查询不能被执行 | ✅ 通过 | `pytest` tests/test_s1_domain.py::test_destructive_queries_rejected<br>`smoke` S06<br>`pytest` tests/integration/test_s4_graph_qa.py::test_destructive_natural_language_is_rejected |
| ACC-029 | 数据安全 | 普通用户不能直接修改系统大健康知识 | ✅ 通过 | `pytest` tests/integration/test_s4_graph_qa.py::test_zero_write_after_all_queries<br>`pytest` tests/integration/test_s5_orchestration.py::test_graph_is_never_written_by_full_orchestration<br>`smoke` S06 |
| ACC-030 | 敏感信息保护 | 系统内部密钥和敏感配置不会返回给普通用户 | ✅ 通过 | `pytest` tests/test_s0_baseline.py::test_settings_load_secret_without_leaking<br>`pytest` tests/test_s0_baseline.py::test_secret_redaction<br>`smoke` S11 |
| ACC-031 | 内部错误隐藏 | 普通用户不会看到内部技术异常信息 | ✅ 通过 | `pytest` tests/e2e/test_s6_api.py::test_unexpected_exception_maps_to_500_generic_and_no_leak<br>`smoke` S11<br>`pytest` tests/unit/test_s5_fallback_chain.py::test_service_unavailable_is_fixed_text_and_hides_internals |

## 16.6 用户体验验收

| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |
|---|---|---|---|---|
| ACC-032 | 自然表达 | 用户无需掌握固定查询格式 | ✅ 通过 | `eval_case` C02<br>`eval_case` C06<br>`eval_case` C16<br>`eval_case` C28 |
| ACC-033 | 回答可读性 | 回答能够以自然语言清晰表达 | ✅ 通过 | `eval_case` C01<br>`pytest` tests/unit/test_s5_answer_generator.py::test_prompt_contains_question_evidence_and_no_fabrication_instruction<br>`manual` S7-REPORT-REVIEW |
| ACC-034 | 信息不足提示 | 无法回答时能够明确说明 | ✅ 通过 | `smoke` S07<br>`smoke` S08<br>`pytest` tests/unit/test_s5_graph.py::test_empty_question_is_rejected |
| ACC-035 | 大健康边界提示 | 涉及诊疗风险时能够体现健康咨询边界 | ✅ 通过 | `smoke` S10<br>`pytest` tests/unit/test_s5_fallback_chain.py::test_supported_answer_is_success_with_disclaimer<br>`eval_case` C21 |
