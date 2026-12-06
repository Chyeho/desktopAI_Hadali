'''回合指标：每轮对话结束后追加一行 JSON 到 logs/turns.jsonl

记录原则：不落用户对话全文，只保留长度与截断摘要；不记录任何密钥。
可选 LangSmith 上报（D3）：
- 仅在 ``LANGCHAIN_TRACING_V2`` 为非假值且 ``LANGSMITH_API_KEY`` 非空时启用；
- 未配置时行为与基线完全一致，本地 JSONL 是唯一真源；
- 上报失败只告警、不抛异常，不影响主流程。
'''
import datetime
import json
import os
import time
import uuid
from contextlib import contextmanager
from typing import Any

from backend.agent.turn import TurnResult
from utils.logger_handler import logger
from utils.path_tool import get_abs_path

TURNS_FILE = get_abs_path("logs/turns.jsonl")
# 用户输入摘要的最大字符数（超出以 … 结尾）
SUMMARY_MAX_LEN = 30

# LangSmith 开关与项目名（官方 SDK 同名环境变量）
TRACE_ENV_V2 = "LANGCHAIN_TRACING_V2"
TRACE_API_KEY_ENV = "LANGSMITH_API_KEY"
TRACE_PROJECT_ENV = "LANGSMITH_PROJECT"
DEFAULT_TRACE_PROJECT = "hadali"
_DISABLED_VALUES = {"", "0", "false", "off", "no"}


def langsmith_enabled() -> bool:
    '''是否满足 LangSmith 上报条件（显式开启 + 有 Key）'''
    mode = (os.getenv(TRACE_ENV_V2) or "").strip().lower()
    if mode in _DISABLED_VALUES:
        return False
    return bool((os.getenv(TRACE_API_KEY_ENV) or "").strip())


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


class LangSmithReporter:
    '''可选 LangSmith 上报器：单条 run 承载一轮指标或一个追踪点

    - 失败只告警一次，不抛异常；
    - 未配置环境变量时完全不实例化 Client（默认零网络）。
    '''

    def __init__(self, project_name: str | None = None):
        self.project_name = (
            project_name or os.getenv(TRACE_PROJECT_ENV) or DEFAULT_TRACE_PROJECT
        )
        self._client = None
        self._warned = False

    def _get_client(self):
        if not langsmith_enabled():
            return None
        if self._client is None:
            from langsmith import Client

            self._client = Client()
        return self._client

    def _warn(self, message: str) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(f"[LangSmith]上报降级：{message}")

    def _submit(self, name: str, run_type: str, inputs: dict,
                outputs: dict | None, started_at: datetime.datetime,
                error: str | None = None) -> None:
        client = self._get_client()
        if client is None:
            return
        try:
            client.create_run(
                id=uuid.uuid4(),
                name=name,
                run_type=run_type,
                project_name=self.project_name,
                inputs=inputs,
                outputs=outputs or {},
                start_time=started_at,
                end_time=_utcnow(),
                error=error,
            )
        except Exception as exc:
            self._warn(str(exc))

    def report_turn(self, record: dict) -> None:
        '''上报一轮对话指标（只含长度 / 摘要 / 工具名，不含对话全文）'''
        self._submit(
            name="hadali.turn",
            run_type="chain",
            inputs={
                "session_id": record.get("session_id", ""),
                "mode": record.get("mode", ""),
                "text_len": record.get("text_len", 0),
            },
            outputs=record,
            started_at=_utcnow(),
        )

    def report_span(self, name: str, run_type: str = "chain",
                    inputs: dict | None = None, outputs: dict | None = None,
                    started_at: datetime.datetime | None = None,
                    error: str | None = None) -> None:
        '''上报一个追踪点（工具链 / 记忆读写 / 上下文裁剪 / 子图流转）'''
        self._submit(
            name=name,
            run_type=run_type,
            inputs=inputs or {},
            outputs=outputs,
            started_at=started_at or _utcnow(),
            error=error,
        )


_REPORTER: LangSmithReporter | None = None


def get_reporter() -> LangSmithReporter | None:
    '''获取全局上报器；未配置时返回 None（零开销、零网络）'''
    global _REPORTER
    if not langsmith_enabled():
        return None
    if _REPORTER is None:
        _REPORTER = LangSmithReporter()
    return _REPORTER


def reset_reporter() -> None:
    '''重置全局上报器（测试用）'''
    global _REPORTER
    _REPORTER = None


def report_span_now(name: str, run_type: str = "chain", **data: Any) -> None:
    '''点事件上报：异常一律吞掉，不影响主流程'''
    reporter = get_reporter()
    if reporter is None:
        return
    try:
        reporter.report_span(name=name, run_type=run_type, outputs=data)
    except Exception as exc:  # pragma: no cover - 双保险
        logger.warning(f"[LangSmith]{name} 上报失败：{exc}")


@contextmanager
def trace_span(name: str, run_type: str = "chain", **inputs: Any):
    '''上下文追踪：记录耗时与异常；未配置时是纯 no-op'''
    reporter = get_reporter()
    if reporter is None:
        yield
        return
    started_at = _utcnow()
    started_perf = time.perf_counter()
    error = None
    try:
        yield
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        try:
            reporter.report_span(
                name=name,
                run_type=run_type,
                inputs=inputs,
                outputs={"elapsed_ms": round((time.perf_counter() - started_perf) * 1000, 2)},
                started_at=started_at,
                error=error,
            )
        except Exception as exc:  # pragma: no cover - 双保险
            logger.warning(f"[LangSmith]{name} 上报失败：{exc}")



class TurnTracer:
    '''一轮对话的指标记录器：成功 / 失败各写一行 JSONL'''

    def __init__(self, turn_id: str, session_id: str, mode: str = "",
                 user_text: str = "", turns_file: str = None,
                 reporter: LangSmithReporter | None = None):
        self.turn_id = turn_id
        self.session_id = session_id
        self.mode = mode
        self.user_text = user_text or ""
        self.turns_file = turns_file or TURNS_FILE
        self.started_at = time.perf_counter()
        # 可选 LangSmith 上报：显式注入优先；未配置时 get_reporter() 返回 None
        self.reporter = reporter if reporter is not None else get_reporter()

    def finish_success(self, result: TurnResult) -> dict:
        '''记录成功回合，返回写入的字典（便于测试断言）'''
        record = self._base()
        record.update({
            "ok": True,
            "emotion": result.get("emotion", ""),
            "reply_len": len(result.get("reply", "")),
            "steps": result.get("steps", 0),
            "tool_calls": [
                {
                    "name": tc.get("name", ""),
                    "ok": tc.get("ok", False),
                    "duration_ms": tc.get("duration_ms", 0.0),
                }
                for tc in result.get("tool_calls", [])
            ],
        })
        self._append(record)
        return record

    def finish_error(self, code: str, message: str) -> dict:
        '''记录失败回合'''
        record = self._base()
        record.update({
            "ok": False,
            "error_code": code,
            "error_message": (message or "")[:200],
        })
        self._append(record)
        return record

    def _base(self) -> dict:
        return {
            "ts": int(time.time() * 1000),
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "mode": self.mode,
            "text_len": len(self.user_text),
            "text_summary": self._summary(),
            "latency_ms": round((time.perf_counter() - self.started_at) * 1000, 2),
        }

    def _summary(self) -> str:
        text = self.user_text.strip().replace("\n", " ")
        return text[:SUMMARY_MAX_LEN] + ("…" if len(text) > SUMMARY_MAX_LEN else "")

    def _append(self, record: dict) -> None:
        '''追加写入；指标写入失败不影响主流程'''
        try:
            os.makedirs(os.path.dirname(self.turns_file), exist_ok=True)
            with open(self.turns_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning(f"[TurnTracer]指标写入失败：{e}")
        # 可选 LangSmith 上报：本地 JSONL 已写入，外部平台失败不影响结果（D3）
        if self.reporter is not None:
            try:
                self.reporter.report_turn(record)
            except Exception as e:
                logger.warning(f"[TurnTracer]LangSmith 上报失败：{e}")
