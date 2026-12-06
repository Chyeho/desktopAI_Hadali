'''评测版本对比：同一 dataset 上两次报告（baseline / candidate）的对照表

典型用法（改 prompt / 换模型 / 加工具前后各跑一次确定性回归集）：
    uv run pytest evals/ -q            # 生成 evals/reports/latest.json
    copy evals\\reports\\latest.json evals\\reports\\baseline.json
    # ... 修改配置后重跑 ...
    uv run python scripts/eval_experiment.py --baseline evals/reports/baseline.json

输出 Markdown 对照表（默认写 evals/reports/experiment_diff.md，已被 .gitignore 覆盖），
并打印新增失败 / 修复用例，便于把结论抄进开发记录。
'''
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT / "evals" / "reports" / "baseline.json"
DEFAULT_CANDIDATE = ROOT / "evals" / "reports" / "latest.json"
DEFAULT_OUTPUT = ROOT / "evals" / "reports" / "experiment_diff.md"


def load_report(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"报告不存在：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _case_map(report: dict) -> dict[str, dict]:
    return {case["id"]: case for case in report.get("cases", [])}


def compare(baseline: dict, candidate: dict) -> dict:
    before = _case_map(baseline)
    after = _case_map(candidate)
    regressions = sorted(
        case_id for case_id in before.keys() & after.keys()
        if before[case_id]["outcome"] == "passed" and after[case_id]["outcome"] != "passed"
    )
    fixes = sorted(
        case_id for case_id in before.keys() & after.keys()
        if before[case_id]["outcome"] != "passed" and after[case_id]["outcome"] == "passed"
    )
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    return {
        "regressions": regressions,
        "fixes": fixes,
        "added": added,
        "removed": removed,
        "baseline_total": baseline.get("total", len(before)),
        "candidate_total": candidate.get("total", len(after)),
        "baseline_pass_rate": baseline.get("pass_rate", 0.0),
        "candidate_pass_rate": candidate.get("pass_rate", 0.0),
        "baseline_retries": baseline.get("total_retries", 0),
        "candidate_retries": candidate.get("total_retries", 0),
        "baseline_categories": Counter(before[c]["category"] for c in before),
        "candidate_categories": Counter(after[c]["category"] for c in after),
    }


def render_markdown(diff: dict) -> str:
    lines = [
        "# 评测版本对比",
        "",
        "| 指标 | baseline | candidate |",
        "| --- | --- | --- |",
        f"| 用例数 | {diff['baseline_total']} | {diff['candidate_total']} |",
        f"| 通过率 | {diff['baseline_pass_rate']}% | {diff['candidate_pass_rate']}% |",
        f"| 重试总数 | {diff['baseline_retries']} | {diff['candidate_retries']} |",
        "",
        f"- 新增失败：{', '.join(diff['regressions']) or '无'}",
        f"- 修复：{', '.join(diff['fixes']) or '无'}",
        f"- 新增用例：{', '.join(diff['added']) or '无'}",
        f"- 移除用例：{', '.join(diff['removed']) or '无'}",
        "",
        "## 分类对比",
        "",
        "| category | baseline | candidate |",
        "| --- | --- | --- |",
    ]
    categories = sorted(diff["baseline_categories"].keys() | diff["candidate_categories"].keys())
    for category in categories:
        lines.append(
            f"| {category} | {diff['baseline_categories'].get(category, 0)} "
            f"| {diff['candidate_categories'].get(category, 0)} |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="对比两次评测报告")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--candidate", default=str(DEFAULT_CANDIDATE))
    parser.add_argument("--out", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    diff = compare(load_report(Path(args.baseline)), load_report(Path(args.candidate)))
    markdown = render_markdown(diff)
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"written: {output}")
    # 有新增失败返回非 0，便于脚本化门控
    return 1 if diff["regressions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
