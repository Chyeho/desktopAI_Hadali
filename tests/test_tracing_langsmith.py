'''可选 LangSmith 追踪：默认降级、上报失败不抛异常、本地 JSONL 不受影响'''
import json

import pytest

from backend.core import tracing


class _StubReporter:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.turns = []
        self.spans = []

    def report_turn(self, record):
        if self.fail:
            raise RuntimeError("langsmith down")
        self.turns.append(record)

    def report_span(self, name, run_type="chain", inputs=None, outputs=None,
                    started_at=None, error=None):
        if self.fail:
            raise RuntimeError("langsmith down")
        self.spans.append((name, outputs or {}))


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv(tracing.TRACE_ENV_V2, raising=False)
    monkeypatch.delenv(tracing.TRACE_API_KEY_ENV, raising=False)
    tracing.reset_reporter()
    yield
    tracing.reset_reporter()


def test_disabled_without_env():
    assert tracing.langsmith_enabled() is False
    assert tracing.get_reporter() is None
    # 未配置时所有上报都是 no-op，不抛异常
    tracing.report_span_now("x", value=1)
    with tracing.trace_span("x", value=1):
        pass


def test_enabled_requires_api_key(monkeypatch):
    monkeypatch.setenv(tracing.TRACE_ENV_V2, "true")
    assert tracing.langsmith_enabled() is False
    monkeypatch.setenv(tracing.TRACE_API_KEY_ENV, "test-key")
    assert tracing.langsmith_enabled() is True


def test_reporter_swallows_client_errors(monkeypatch):
    monkeypatch.setenv(tracing.TRACE_ENV_V2, "true")
    monkeypatch.setenv(tracing.TRACE_API_KEY_ENV, "test-key")

    class _BrokenClient:
        def create_run(self, **kwargs):
            raise RuntimeError("network")

    reporter = tracing.LangSmithReporter(project_name="p")
    reporter._client = _BrokenClient()
    # 不抛异常
    reporter.report_turn({"session_id": "s", "text_len": 3})
    reporter.report_span("memory.facts", outputs={"written": 1})


def test_turn_tracer_reports_but_keeps_local_jsonl(tmp_path, monkeypatch):
    monkeypatch.setenv(tracing.TRACE_ENV_V2, "true")
    monkeypatch.setenv(tracing.TRACE_API_KEY_ENV, "test-key")
    stub = _StubReporter()
    turns_file = tmp_path / "turns.jsonl"

    tracer = tracing.TurnTracer(
        "t1", "s1", mode="chat", user_text="你好", turns_file=str(turns_file), reporter=stub
    )
    record = tracer.finish_success({"emotion": "happy", "reply": "嗨", "steps": 1, "tool_calls": []})

    assert record["ok"] is True
    assert stub.turns and stub.turns[0]["turn_id"] == "t1"
    lines = turns_file.read_text(encoding="utf-8").strip().splitlines()
    assert json.loads(lines[0])["turn_id"] == "t1"


def test_reporter_failure_does_not_break_local_write(tmp_path):
    turns_file = tmp_path / "turns.jsonl"
    tracer = tracing.TurnTracer(
        "t2", "s1", user_text="hi", turns_file=str(turns_file), reporter=_StubReporter(fail=True)
    )
    record = tracer.finish_error("E", "boom")
    assert record["ok"] is False
    assert turns_file.exists()
    assert json.loads(turns_file.read_text(encoding="utf-8").strip())["error_code"] == "E"


def test_trace_span_uses_reporter(monkeypatch):
    monkeypatch.setenv(tracing.TRACE_ENV_V2, "true")
    monkeypatch.setenv(tracing.TRACE_API_KEY_ENV, "test-key")
    stub = _StubReporter()
    monkeypatch.setattr(tracing, "_REPORTER", stub)

    with tracing.trace_span("agent.llm", tool_count=2):
        pass
    tracing.report_span_now("memory.facts", written=1)

    names = [name for name, _ in stub.spans]
    assert "agent.llm" in names
    assert "memory.facts" in names
