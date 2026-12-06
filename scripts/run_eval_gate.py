'''评测门控入口：跑确定性回归集并按门控规则返回退出码

用法：
    uv run python scripts/run_eval_gate.py            # 先跑 evals/ 再判定
    uv run python scripts/run_eval_gate.py --skip-tests  # 只解析现有报告
    uv run python scripts/run_eval_gate.py --max-retry-warn 0

退出码：0 = 通过（确定性用例全绿）；1 = 存在确定性失败 / 报告缺失。
默认无 API Key、无网络；LangSmith 上报需显式设置环境变量。
'''
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.gate import evaluate_report, render_markdown

REPORT_PATH = ROOT / "evals" / "reports" / "latest.json"


def run_evals() -> int:
    '''执行 evals/ 回归集（当前解释器 + pytest，无需额外平台）'''
    command = [sys.executable, "-m", "pytest", "evals/", "-q"]
    process = subprocess.run(command, cwd=str(ROOT), text=True)
    return process.returncode


def load_report(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"评测报告不存在：{path}（先运行 uv run pytest evals/ -q）")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Hadali 评测门控")
    parser.add_argument("--skip-tests", action="store_true", help="不运行 pytest，只解析现有报告")
    parser.add_argument("--report", default=str(REPORT_PATH), help="评测报告路径")
    parser.add_argument("--max-retry-warn", type=int, default=0,
                        help="retry_count 超过该值时告警（默认 0，任何重试都暴露）")
    args = parser.parse_args()

    if not args.skip_tests:
        pytest_code = run_evals()
        if pytest_code != 0:
            print(f"[gate] pytest 退出码 {pytest_code}，继续解析报告以区分硬 / 软失败")

    try:
        report = load_report(Path(args.report))
    except FileNotFoundError as exc:
        print(f"[gate] {exc}")
        return 1

    result = evaluate_report(report, max_retry_warn=args.max_retry_warn)
    print(render_markdown(result))
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
