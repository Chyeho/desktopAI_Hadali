'''评测门控判定：硬 / 软失败、重试告警、退出码'''
from evals.gate import evaluate_report, render_markdown


def _report(*cases):
    items = []
    for case_id, category, outcome, retry in cases:
        items.append({
            "id": case_id,
            "category": category,
            "outcome": outcome,
            "retry_count": retry,
        })
    return {
        "total": len(items),
        "passed": sum(1 for item in items if item["outcome"] == "passed"),
        "failed": sum(1 for item in items if item["outcome"] == "failed"),
        "skipped": sum(1 for item in items if item["outcome"] == "skipped"),
        "pass_rate": 100.0 if all(item["outcome"] == "passed" for item in items) else 0.0,
        "cases": items,
    }


def test_all_green_passes():
    result = evaluate_report(_report(
        ("routing_confide_02", "routing", "passed", 0),
        ("live_weather_01", "live", "skipped", 0),
    ))
    assert result["exit_code"] == 0
    assert "通过" in result["summary"]


def test_deterministic_failure_blocks():
    result = evaluate_report(_report(
        ("routing_confide_02", "routing", "failed", 0),
        ("memory_restore_01", "memory", "passed", 0),
    ))
    assert result["exit_code"] == 1
    assert [case["id"] for case in result["hard_failed"]] == ["routing_confide_02"]


def test_live_failure_is_soft():
    result = evaluate_report(_report(
        ("routing_confide_02", "routing", "passed", 0),
        ("live_weather_01", "live", "failed", 0),
    ))
    assert result["exit_code"] == 0
    assert [case["id"] for case in result["soft_failed"]] == ["live_weather_01"]


def test_retry_count_warns_but_not_blocks():
    result = evaluate_report(_report(
        ("context_label_01", "context", "passed", 2),
    ))
    assert result["exit_code"] == 0
    assert [case["id"] for case in result["retried"]] == ["context_label_01"]


def test_render_markdown_contains_status():
    result = evaluate_report(_report(("x", "memory", "passed", 0)))
    markdown = render_markdown(result)
    assert "评测门控：PASS" in markdown
    assert "x" not in markdown or "total=" in markdown
