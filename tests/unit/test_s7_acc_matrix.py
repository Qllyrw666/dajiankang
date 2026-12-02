"""S7 批次 7.2 单测：ACC-001~035 可执行验收矩阵。

锁定：
- 35 条不缺不重、分组正确、结论均为 pass；
- 所有证据引用都能解析到真实对象（pytest 函数 / 评估用例 / 横向 smoke）；
- 证据失效、数量不符、缺自动化证据时校验必须报错；
- 对照表包含 35 条且按 16.1~16.6 分组；CLI 严格模式退出码为 0。
"""

from __future__ import annotations

import copy

import pytest

from eval.check_acc import (
    EXPECTED_IDS,
    VALID_CONCLUSIONS,
    load_matrix,
    main,
    render_table,
    validate_matrix,
)

pytestmark = pytest.mark.unit


def test_matrix_has_exactly_35_items_in_order() -> None:
    items = load_matrix()["items"]
    assert [item["id"] for item in items] == list(EXPECTED_IDS)


def test_matrix_evidence_is_all_resolvable() -> None:
    problems = validate_matrix(load_matrix())
    assert problems == [], "矩阵校验失败:\n" + "\n".join(str(p) for p in problems)


def test_all_items_conclusion_is_pass() -> None:
    items = load_matrix()["items"]
    assert {item["conclusion"] for item in items} == {"pass"}


def test_every_item_has_automated_evidence() -> None:
    automated = {"pytest", "eval_case", "smoke"}
    for item in load_matrix()["items"]:
        kinds = {entry["type"] for entry in item["evidence"]}
        assert kinds & automated, f"{item['id']} 缺少自动化证据"
        assert kinds <= automated | {"manual"}, f"{item['id']} 含未知证据类型"


def test_every_item_declares_implementation_paths_that_exist() -> None:
    from config.settings import PROJECT_ROOT

    for item in load_matrix()["items"]:
        assert item["implementation"], f"{item['id']} 缺少实现位置"
        for rel in item["implementation"]:
            assert (PROJECT_ROOT / rel).is_file(), f"{item['id']} 实现路径不存在: {rel}"


def test_missing_item_is_reported() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"] = matrix["items"][:-1]
    problems = validate_matrix(matrix)
    assert any("条目数" in p.message for p in problems)


def test_bad_pytest_reference_is_reported() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"][0]["evidence"] = [
        {"type": "pytest", "ref": "tests/unit/test_s7_acc_matrix.py::not_exist"}
    ]
    problems = validate_matrix(matrix)
    assert any("不存在函数" in p.message for p in problems)


def test_bad_eval_case_reference_is_reported() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"][0]["evidence"] = [{"type": "eval_case", "ref": "C99"}]
    problems = validate_matrix(matrix)
    assert any("评估用例不存在" in p.message for p in problems)


def test_bad_smoke_reference_is_reported() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"][0]["evidence"] = [{"type": "smoke", "ref": "S99"}]
    problems = validate_matrix(matrix)
    assert any("未注册" in p.message for p in problems)


def test_manual_only_evidence_is_rejected() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"][0]["evidence"] = [{"type": "manual", "ref": "REVIEW"}]
    problems = validate_matrix(matrix)
    assert any("自动化证据" in p.message for p in problems)


def test_invalid_conclusion_is_rejected() -> None:
    matrix = copy.deepcopy(load_matrix())
    matrix["items"][0]["conclusion"] = "done"
    problems = validate_matrix(matrix)
    assert any("conclusion 非法" in p.message for p in problems)
    assert "done" not in VALID_CONCLUSIONS


def test_render_table_covers_all_sections_and_ids() -> None:
    table = render_table(load_matrix())
    for acc_id in EXPECTED_IDS:
        assert acc_id in table
    for section in ("16.1 基础功能验收", "16.2 智能问答验收", "16.3 可靠性验收",
                    "16.4 容错验收", "16.5 安全验收", "16.6 用户体验验收"):
        assert section in table


def test_cli_strict_mode_passes_without_writing() -> None:
    assert main(["--no-write", "--strict"]) == 0
