'''M7 打断恢复探针（`category=resume`）

阶段二收口新增；确定性、离线。断言挂起/恢复、已完成的工具不重放、最终回复人格段仍在。
'''
import pytest

from evals.cases.resume_cases import RESUME_CASES
from evals.probes.resume import run_resume_case


@pytest.mark.parametrize("case", RESUME_CASES, ids=[c["id"] for c in RESUME_CASES])
def test_resume_case(case):
    result = run_resume_case(case)
    expect = case["expect"]

    assert result["interrupted"] is expect["interrupted"]
    assert result["tool_a_calls"] == expect["tool_a_calls"]
    assert result["tool_b_calls"] == expect["tool_b_calls"]
    assert any(word in result["final_reply"] for word in expect["final_contains_any"])
