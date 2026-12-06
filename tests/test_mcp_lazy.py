"""单元测试：MCP 目录缓存与异步懒加载（T4-B / D11、D12）

覆盖：目录缓存不启动进程、桩工具未加载返回可重试错误、就绪后转发真实工具、
单服务只加载一次、致命错误标记不可用、建图不再同步加载。
"""
import json
import threading

import pytest
from langchain_core.tools import tool

from backend.agent.graph import tooling


@pytest.fixture(autouse=True)
def _reset_mcp(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_CONFIG_PATH", str(tmp_path / "missing_mcp.json"))
    monkeypatch.setenv("MCP_CATALOG_PATH", str(tmp_path / "catalog.json"))
    monkeypatch.setattr(tooling, "_mcp_states", {})
    monkeypatch.setattr(tooling, "_mcp_catalog", None)
    monkeypatch.setattr(tooling, "_agent_tools", None)
    yield


def _write_catalog(tmp_path, servers: dict):
    (tmp_path / "catalog.json").write_text(
        json.dumps({"servers": servers}, ensure_ascii=False), encoding="utf-8"
    )


class TestCatalog:
    def test_read_catalog_without_starting_process(self, tmp_path):
        _write_catalog(tmp_path, {"demo": ["demo_tool"]})
        catalog = tooling.load_mcp_catalog(force=True)

        assert catalog == {"demo": ["demo_tool"]}
        assert tooling._mcp_states == {}   # 只读文件，不建连接


class TestStubTool:
    def test_stub_returns_retryable_loading_error(self, tmp_path, monkeypatch):
        _write_catalog(tmp_path, {"demo": ["demo_tool"]})
        monkeypatch.setattr(tooling, "ensure_mcp_server", lambda name: "loading")

        tools = {t.name: t for t in tooling.get_agent_tools()}
        assert "demo_tool" in tools   # 目录生成了桩工具

        result = json.loads(tools["demo_tool"].invoke({}))
        assert result["error_type"] == tooling.MCP_LOADING_ERROR_TYPE
        assert result["retryable"] is True

    def test_stub_forwards_after_ready(self, tmp_path):
        calls: list = []

        @tool
        def demo_tool(x: int = 0) -> str:
            """demo"""
            calls.append(x)
            return f"ok:{x}"

        _write_catalog(tmp_path, {"demo": ["demo_tool"]})
        tooling._mcp_states["demo"] = {
            "status": "ready", "tools": [demo_tool], "error": "",
        }

        tools = {t.name: t for t in tooling.get_agent_tools()}
        assert tools["demo_tool"].invoke({"x": 5}) == "ok:5"
        assert calls == [5]


class TestEnsureOnce:
    def test_only_loads_once(self, tmp_path, monkeypatch):
        calls = {"count": 0}
        gate = threading.Event()

        def fake_loader(name):
            calls["count"] += 1
            gate.wait(timeout=2)

        monkeypatch.setattr(tooling, "_configured_servers", lambda: {"demo": {}})
        monkeypatch.setattr(tooling, "_load_mcp_server_bg", fake_loader)

        assert tooling.ensure_mcp_server("demo") == "loading"
        assert tooling.ensure_mcp_server("demo") == "loading"   # 加载中：不重复拉起
        assert calls["count"] == 1
        gate.set()

    def test_fatal_error_marks_unavailable(self):
        tooling._mcp_states["demo"] = {
            "status": "unavailable", "tools": [], "error": "auth failed",
        }
        assert tooling.ensure_mcp_server("demo") == "unavailable"
        assert tooling.mcp_status_snapshot()["demo"] == "unavailable"

    def test_is_fatal_error_detection(self):
        assert tooling._is_fatal_mcp_error(RuntimeError("401 Unauthorized"))
        assert not tooling._is_fatal_mcp_error(RuntimeError("timeout"))


class TestNoSyncLoad:
    def test_get_agent_tools_does_not_call_load(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise AssertionError("启动阶段不应同步加载 MCP")

        monkeypatch.setattr(tooling, "load_mcp_tools", _boom)
        tools = tooling.get_agent_tools()
        assert {t.name for t in tools} >= {"get_weather", "web_search"}
