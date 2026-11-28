'''上下文工程回归：工具标签 / 人格注入 / 技术细节不串味'''
import pytest

from evals.cases.context_cases import CONTEXT_CASES
from evals.runners.graph_runner import assert_expect, run_case


@pytest.mark.parametrize("case", CONTEXT_CASES, ids=[case["id"] for case in CONTEXT_CASES])
def test_context_case(case):
    result = run_case(case)
    assert_expect(result, case["expect"])
