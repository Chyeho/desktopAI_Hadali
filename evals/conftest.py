'''评测全局配置：隔离 MCP、收集报告、默认跳过 judge'''
import os

import pytest

from evals.reporting import record_report, write_report


@pytest.fixture(autouse=True)
def isolate_mcp(monkeypatch, tmp_path):
    '''确定性评测不加载真实 MCP 配置，避免网络与外部进程'''
    monkeypatch.setenv("MCP_CONFIG_PATH", str(tmp_path / "missing_mcp.json"))
    monkeypatch.setenv("MCP_CATALOG_PATH", str(tmp_path / "missing_catalog.json"))
    yield


@pytest.fixture(autouse=True)
def isolate_vector_recall(monkeypatch, tmp_path):
    '''默认关闭自动 L0 回查，保证既有确定性用例（M6 / M8）行为与基线一致

    L0 用例通过 ``run_recall_case`` 注入固定召回结果，不依赖真实索引；
    需要验证真实索引的用例可显式构造 ``VectorStore(tmp_path)``。
    '''
    monkeypatch.setenv("VECTOR_RECALL_ENABLED", "0")
    monkeypatch.setenv("VECTOR_INDEX_PATH", str(tmp_path / "vector_index"))
    yield


def pytest_collection_modifyitems(config, items):
    '''judge 类用例默认跳过，避免破坏「默认无 API Key、无网络」基线（D8）'''
    if os.getenv("RUN_JUDGE_EVALS") == "1":
        return
    skip_judge = pytest.mark.skip(reason="judge 用例默认跳过（设置 RUN_JUDGE_EVALS=1 启用）")
    for item in items:
        if "judge" in item.keywords:
            item.add_marker(skip_judge)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when not in ("setup", "call"):
        return

    case = getattr(getattr(item, "callspec", None), "params", {}).get("case")
    if not isinstance(case, dict):
        return
    if report.when == "setup" and not (report.failed or report.skipped):
        return

    record_report(item.nodeid, case, report)


def pytest_sessionfinish(session, exitstatus):
    write_report()
