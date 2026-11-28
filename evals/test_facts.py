'''事实提取 / 覆盖回归：pytest 入口'''
import pytest

from evals.cases.fact_cases import FACT_CASES
from evals.runners.graph_runner import assert_expect, run_fact_case


@pytest.mark.parametrize("case", FACT_CASES, ids=[case["id"] for case in FACT_CASES])
def test_fact_case(case, tmp_path):
    result = run_fact_case(case, str(tmp_path / "history.json"))
    assert_expect(result, case["expect"])
