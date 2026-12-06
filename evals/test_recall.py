'''L0 深度回查回归：固定召回 → [Scope: history] 注入 / 空召回不注入'''
import pytest

from evals.cases.recall_cases import RECALL_CASES
from evals.runners.graph_runner import assert_expect, run_recall_case


@pytest.mark.parametrize("case", RECALL_CASES, ids=[case["id"] for case in RECALL_CASES])
def test_recall_case(case):
    result = run_recall_case(case)
    assert_expect(result, case["expect"])
