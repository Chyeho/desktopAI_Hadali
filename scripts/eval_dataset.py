'''导出稳定回归集为 dataset（JSONL），可选上传 LangSmith

- 默认只写本地文件，不联网：``evals/reports/dataset_<version>.jsonl``（已被 .gitignore 覆盖）
- 显式 ``--upload`` 且配置 ``LANGSMITH_API_KEY`` 时才上传 dataset
- 30~50 条稳定回归集来自 ``evals/cases/`` 的确定性用例（live / judge 不入 dataset）

用法：
    uv run python scripts/eval_dataset.py
    uv run python scripts/eval_dataset.py --upload --dataset-name hadali-regression-v1
'''
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.cases.context_cases import CONTEXT_CASES
from evals.cases.fact_cases import FACT_CASES
from evals.cases.memory_cases import MEMORY_CASES
from evals.cases.memory_reliability_cases import MEMORY_RELIABILITY_CASES
from evals.cases.recall_cases import RECALL_CASES
from evals.cases.resilience_cases import RESILIENCE_CASES
from evals.cases.resume_cases import RESUME_CASES
from evals.cases.routing_cases import ROUTING_CASES
from evals.cases.stream_cases import STREAM_CASES
from evals.cases.time_cases import TIME_CASES
from evals.cases.tool_cases import TOOL_CASES

# 回归集版本：用例增删或语义变更时递增，便于 experiment 对照可复现
DATASET_VERSION = "v1"
DEFAULT_OUTPUT = ROOT / "evals" / "reports" / f"dataset_{DATASET_VERSION}.jsonl"

_CASE_GROUPS = {
    "routing": ROUTING_CASES,
    "time": TIME_CASES,
    "tool": TOOL_CASES,
    "resilience": RESILIENCE_CASES,
    "stream": STREAM_CASES,
    "memory": MEMORY_CASES,
    "memory_reliability": MEMORY_RELIABILITY_CASES,
    "fact": FACT_CASES,
    "context": CONTEXT_CASES,
    "resume": RESUME_CASES,
    "history_recall": RECALL_CASES,
}


def collect_cases() -> list[dict]:
    '''收集确定性用例的轻量描述（id / category / input / description）'''
    cases: list[dict] = []
    seen: set[str] = set()
    for group, items in _CASE_GROUPS.items():
        for case in items:
            case_id = case.get("id")
            if not case_id or case_id in seen:
                continue
            seen.add(case_id)
            cases.append({
                "id": case_id,
                "category": case.get("category", group),
                "input": case.get("input", ""),
                "description": case.get("description", ""),
            })
    return sorted(cases, key=lambda item: item["id"])


def export(cases: list[dict], output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as file:
        for case in cases:
            file.write(json.dumps(case, ensure_ascii=False) + "\n")
    return output


def upload(cases: list[dict], dataset_name: str) -> str:
    '''上传 dataset 到 LangSmith；需要显式配置 Key（默认不执行）'''
    if not (os.getenv("LANGSMITH_API_KEY") or "").strip():
        raise RuntimeError("未配置 LANGSMITH_API_KEY，无法上传 dataset")
    from langsmith import Client

    client = Client()
    dataset = client.create_dataset(
        dataset_name=dataset_name,
        description=f"Hadali deterministic regression set {DATASET_VERSION}",
    )
    client.create_examples(
        dataset_id=dataset.id,
        inputs=[{"input": case["input"], "category": case["category"]} for case in cases],
        outputs=[{"case_id": case["id"]} for case in cases],
    )
    return str(getattr(dataset, "id", dataset_name))


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 / 上传 Hadali 稳定回归集")
    parser.add_argument("--out", default=str(DEFAULT_OUTPUT), help="本地 JSONL 输出路径")
    parser.add_argument("--upload", action="store_true", help="上传到 LangSmith（需 Key）")
    parser.add_argument("--dataset-name", default=f"hadali-regression-{DATASET_VERSION}")
    args = parser.parse_args()

    cases = collect_cases()
    output = export(cases, Path(args.out))
    print(f"dataset {DATASET_VERSION}: {len(cases)} cases -> {output}")
    if args.upload:
        dataset_id = upload(cases, args.dataset_name)
        print(f"uploaded: dataset={args.dataset_name} id={dataset_id}")
    else:
        print("skip upload (默认不联网；需要时加 --upload)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
