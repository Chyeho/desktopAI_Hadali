'''评测门控判定（纯函数，便于单测）

门控规则（执行文档 D5）：
- 硬条件：确定性用例必须全绿（live / judge 软类别除外）；
- 软条件：非确定性用例（live 冒烟等）失败只告警，不阻断合入；
- 不稳定用例：``retry_count`` 超过阈值时告警，绝不靠调低 temperature 或删用例「变绿」。
'''
from __future__ import annotations

# 软类别：失败只告警，不阻断（默认不参与确定性回归）
SOFT_CATEGORIES = {"live", "judge"}


def evaluate_report(report: dict, max_retry_warn: int = 0) -> dict:
    '''根据评测报告判定门控结果

    返回字段：
        exit_code   : 0 通过 / 1 不通过
        hard_failed : 确定性失败用例（阻断）
        soft_failed : 软类别失败用例（告警）
        retried     : retry_count 超过阈值的用例（告警）
        skipped     : 跳过的用例（默认 live / judge）
        summary     : 人类可读摘要
    '''
    cases = report.get("cases", []) or []
    failed = [case for case in cases if case.get("outcome") == "failed"]
    hard_failed = [case for case in failed if case.get("category") not in SOFT_CATEGORIES]
    soft_failed = [case for case in failed if case.get("category") in SOFT_CATEGORIES]
    retried = [
        case for case in cases
        if int(case.get("retry_count") or 0) > max_retry_warn
    ]
    skipped = [case for case in cases if case.get("outcome") == "skipped"]

    exit_code = 1 if hard_failed else 0
    summary_lines = [
        f"total={report.get('total', len(cases))} passed={report.get('passed', 0)} "
        f"failed={report.get('failed', 0)} skipped={report.get('skipped', 0)} "
        f"pass_rate={report.get('pass_rate', 0.0)}%",
    ]
    if hard_failed:
        summary_lines.append(f"硬失败（阻断）：{', '.join(c['id'] for c in hard_failed)}")
    if soft_failed:
        summary_lines.append(f"软失败（告警）：{', '.join(c['id'] for c in soft_failed)}")
    if retried:
        summary_lines.append(f"不稳定用例（retry_count>{max_retry_warn}）：{', '.join(c['id'] for c in retried)}")
    if skipped:
        summary_lines.append(f"跳过：{len(skipped)} 条（live / judge 默认跳过）")
    if not hard_failed:
        summary_lines.append("门控结论：通过")

    return {
        "exit_code": exit_code,
        "hard_failed": hard_failed,
        "soft_failed": soft_failed,
        "retried": retried,
        "skipped": skipped,
        "summary": "\n".join(summary_lines),
    }


def render_markdown(result: dict) -> str:
    '''把门控结果渲染成便于粘贴到 CI 日志 / 开发记录的 Markdown'''
    status = "PASS" if result["exit_code"] == 0 else "FAIL"
    return f"### 评测门控：{status}\n\n```text\n{result['summary']}\n```\n"
