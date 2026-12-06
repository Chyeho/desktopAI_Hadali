'''图引擎的工具装配

- 通用工具：天气、搜索，由主图自持注册表加载（时间能力已迁至 utils，不在注册表）
- MCP 工具：按 config/mcp_servers.json 生成工具目录，进入工具节点后异步加载、进程内常驻
- 工具分组：general 默认挂载；office 只读工具组命中办公关键词时追加
'''
import asyncio
import json
import os
import threading
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from backend.agent.tools.notes import build_office_tools
from backend.agent.tools.weather import get_weather
from backend.agent.tools.web_search import web_search
from utils.logger_handler import logger
from utils.path_tool import get_abs_path

try:
    from langchain_mcp_adapters.client import MultiServerMCPClient
except Exception:  # 适配器缺失时不阻断启动，MCP 直接降级
    MultiServerMCPClient = None

# 通用工具白名单（名称与 tools/ 下 @tool 函数名一致）
BASE_TOOL_NAMES = ("get_weather", "web_search")
# 主图自持的基础工具注册表：不再依赖 legacy ToolManager
BASE_TOOL_MAP: dict[str, BaseTool] = {
    get_weather.name: get_weather,
    web_search.name: web_search,
}
# 已迁出的时间工具名：若后续误注册，构造时剔除
TIME_TOOL_NAME = "get_current_time"
# 办公工具组：只读、本地、临时目录隔离的轻量工具，按需挂载（D5）
OFFICE_TOOLS: list[BaseTool] = build_office_tools()
# 命中这些关键词时才考虑挂载 office 工具组
OFFICE_KEYWORDS = ("文档", "表格", "excel", "word", "ppt", "文件", "整理", "报告", "周报")

# MCP 配置：环境变量可覆盖默认路径；真实配置不入库，示例见 config/mcp_servers.example.json
MCP_CONFIG_ENV = "MCP_CONFIG_PATH"
DEFAULT_MCP_CONFIG_PATH = "config/mcp_servers.json"
MCP_LOAD_TIMEOUT = 30.0
MCP_TOOL_TIMEOUT = 30.0
# 单个 MCP 服务加载超时可用环境变量覆盖（npx 首次冷启动可能较慢）
MCP_TIMEOUT_ENV = "MCP_LOAD_TIMEOUT"

# MCP 工具目录缓存：记录已发现的服务工具名，供桩工具在未加载时暴露 schema
# （进程启动只读缓存，不启动子进程；首次成功加载后回写）
MCP_CATALOG_ENV = "MCP_CATALOG_PATH"
DEFAULT_MCP_CATALOG_PATH = "config/mcp_catalog.json"

# 进程内 MCP 运行态：server -> {"status", "tools", "error"}
# status: idle / loading / ready / error / unavailable
_mcp_lock = threading.RLock()
_mcp_states: dict[str, dict] = {}
_mcp_catalog: dict[str, list[str]] | None = None

# 未就绪时桩工具返回的结构化可重试错误（复用 T2 的有限重试）
MCP_LOADING_ERROR_TYPE = "tool_loading"

_agent_tools: list[BaseTool] | None = None


def mcp_config_path() -> str:
    '''MCP 配置文件绝对路径：MCP_CONFIG_PATH > config/mcp_servers.json'''
    raw = os.getenv(MCP_CONFIG_ENV) or DEFAULT_MCP_CONFIG_PATH
    return raw if os.path.isabs(raw) else get_abs_path(raw)


def _read_mcp_connections(path: str) -> dict:
    '''解析 MCP 配置：兼容 {"mcpServers": {...}} 与直接 connections 两种写法'''
    # utf-8-sig：兼容 Windows PowerShell/记事本保存的带 BOM 文件
    with open(path, "r", encoding="utf-8-sig") as f:
        config = json.load(f)
    if not isinstance(config, dict):
        raise ValueError("根节点必须是 JSON 对象")
    connections = config.get("mcpServers", config)
    if not isinstance(connections, dict):
        raise ValueError("mcpServers 必须是 JSON 对象")
    return connections


def _run_coro(coro_factory, timeout: float) -> Any:
    '''在独立线程跑异步调用：避免调用方已有事件循环时 asyncio.run 报错'''
    box: dict[str, Any] = {}

    def worker():
        try:
            box["result"] = asyncio.run(coro_factory())
        except BaseException as exc:  # 异常需回传调用线程
            box["error"] = exc

    thread = threading.Thread(target=worker, name="mcp-io", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"MCP 调用超时（{timeout}s）")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _to_sync_tool(tool: BaseTool, timeout: float = MCP_TOOL_TIMEOUT) -> BaseTool:
    '''把异步-only 的 MCP 工具包装成同步工具

    主图当前以同步方式执行（`graph.invoke` / `graph.stream`），ToolNode 会走
    `tool.invoke`；而 MCP 适配器生成的是仅支持 `ainvoke` 的 StructuredTool，
    直接调用会得到 "StructuredTool does not support sync invocation"。
    '''
    if getattr(tool, "coroutine", None) is None:
        return tool

    def _call(**kwargs):
        return _run_coro(lambda: tool.ainvoke(kwargs), timeout)

    return StructuredTool.from_function(
        func=_call,
        name=tool.name,
        description=tool.description or tool.name,
        args_schema=tool.args_schema,
    )


def _describe_error(exc: BaseException, depth: int = 0) -> list[str]:
    '''展开 ExceptionGroup / __cause__，输出可定位的失败原因链'''
    indent = "  " * depth
    lines = [f"{indent}{type(exc).__name__}: {exc}"]
    if depth >= 3:
        return lines
    sub_exceptions = getattr(exc, "exceptions", None)
    if sub_exceptions:
        for sub in sub_exceptions:
            lines.extend(_describe_error(sub, depth + 1))
        return lines
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        lines.extend(_describe_error(cause, depth + 1))
    return lines


def _resolve_load_timeout(timeout: float = None) -> float:
    '''单服务加载超时：显式参数 > MCP_LOAD_TIMEOUT 环境变量 > 默认值'''
    if timeout is not None:
        return float(timeout)
    raw = os.getenv(MCP_TIMEOUT_ENV)
    if not raw:
        return MCP_LOAD_TIMEOUT
    try:
        return float(raw)
    except ValueError:
        logger.warning(f"[graph.tooling]{MCP_TIMEOUT_ENV}={raw!r} 不是数字，使用默认 {MCP_LOAD_TIMEOUT}s")
        return MCP_LOAD_TIMEOUT


async def _load_each_server(client, names: list[str], timeout: float) -> list[BaseTool]:
    '''逐个服务加载工具：单个服务失败/超时不影响其他服务'''

    async def load_one(name: str) -> list[BaseTool]:
        try:
            tools = await asyncio.wait_for(
                client.get_tools(server_name=name), timeout
            )
        except asyncio.TimeoutError:
            logger.warning(
                f"[graph.tooling]MCP 服务 {name} 在 {timeout:.0f}s 内未就绪，已跳过"
                f"（npx/uvx 首次安装依赖可能较慢，可调大 MCP_LOAD_TIMEOUT）"
            )
            return []
        except Exception as e:
            detail = "\n".join(_describe_error(e))
            logger.warning(f"[graph.tooling]MCP 服务 {name} 加载失败，已跳过：\n{detail}")
            return []
        logger.info(f"[graph.tooling]MCP 服务 {name} 工具：{[t.name for t in tools]}")
        return list(tools)

    groups = await asyncio.gather(*(load_one(name) for name in names))
    return [tool for group in groups for tool in group]


def load_mcp_tools(config_path: str = None, timeout: float = None) -> list[BaseTool]:
    '''加载 MCP 工具（可选能力）

    按服务逐个连接，任何单个服务失败/超时都只告警并跳过，不影响其他服务，
    也不会阻断对话启动。
    '''
    if MultiServerMCPClient is None:
        logger.warning("[graph.tooling]未安装 langchain-mcp-adapters，跳过 MCP 工具")
        return []

    path = config_path or mcp_config_path()
    if not os.path.exists(path):
        logger.info(f"[graph.tooling]未配置 MCP（{path}），跳过")
        return []

    try:
        connections = _read_mcp_connections(path)
    except Exception as e:
        logger.warning(f"[graph.tooling]MCP 配置读取失败：{str(e)}，已跳过")
        return []
    if not connections:
        logger.warning(f"[graph.tooling]MCP 配置为空（{path}），跳过")
        return []

    server_timeout = _resolve_load_timeout(timeout)
    try:
        client = MultiServerMCPClient(connections, tool_name_prefix=True)
        tools = _run_coro(
            lambda: _load_each_server(client, list(connections), server_timeout),
            server_timeout + 5,
        )
    except Exception as e:
        detail = "\n".join(_describe_error(e))
        logger.warning(f"[graph.tooling]MCP 工具加载失败，已跳过：\n{detail}")
        return []

    if not tools:
        logger.warning(f"[graph.tooling]没有可用的 MCP 工具（{len(connections)} 个服务均未就绪）")
        return []
    logger.info(f"[graph.tooling]MCP 工具：{[t.name for t in tools]}")
    return [_to_sync_tool(t) for t in tools]


def _sanitize_tools(tools: list[BaseTool]) -> list[BaseTool]:
    '''防御性校验：剔除已被迁出的时间工具'''
    kept: list[BaseTool] = []
    for tool in tools:
        if tool.name == TIME_TOOL_NAME:
            logger.warning(f"[graph.tooling]检测到已迁出的时间工具 {TIME_TOOL_NAME}，已剔除")
            continue
        kept.append(tool)
    return kept


# ==================== MCP 目录缓存 / 异步懒加载（T4-B） ====================

def mcp_catalog_path() -> str:
    '''MCP 目录缓存路径：MCP_CATALOG_PATH > config/mcp_catalog.json'''
    raw = os.getenv(MCP_CATALOG_ENV) or DEFAULT_MCP_CATALOG_PATH
    return raw if os.path.isabs(raw) else get_abs_path(raw)


def load_mcp_catalog(force: bool = False) -> dict[str, list[str]]:
    '''读取 MCP 工具目录缓存（只读文件，不启动任何子进程）

    文件格式兼容 `{"servers": {name: [tool, ...]}}` 与 `{name: [tool, ...]}`。
    '''
    global _mcp_catalog
    if _mcp_catalog is not None and not force:
        return _mcp_catalog
    path = mcp_catalog_path()
    catalog: dict[str, list[str]] = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            servers = data.get("servers", data) if isinstance(data, dict) else {}
            if isinstance(servers, dict):
                for name, names in servers.items():
                    if isinstance(names, list):
                        catalog[str(name)] = [str(n) for n in names]
        except Exception as e:
            logger.warning(f"[graph.tooling]MCP 目录缓存读取失败：{e}")
    _mcp_catalog = catalog
    return catalog


def save_mcp_catalog(catalog: dict[str, list[str]]) -> None:
    '''回写目录缓存（尽力而为，失败不影响对话）'''
    global _mcp_catalog
    _mcp_catalog = catalog
    path = mcp_catalog_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"servers": catalog}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"[graph.tooling]MCP 目录缓存写入失败：{e}")


def _configured_servers() -> dict:
    '''读取 MCP 服务配置（不建连接、不起进程）；无配置返回空'''
    path = mcp_config_path()
    if not os.path.exists(path):
        return {}
    try:
        return _read_mcp_connections(path)
    except Exception as e:
        logger.warning(f"[graph.tooling]MCP 配置读取失败：{e}")
        return {}


def mcp_servers() -> list[str]:
    '''可用的 MCP 服务名（配置优先，其次目录缓存）'''
    names = list(_configured_servers())
    for name in load_mcp_catalog():
        if name not in names:
            names.append(name)
    return names


def mcp_status_snapshot() -> dict[str, str]:
    '''当前各 MCP 服务状态快照（服务 → status）'''
    with _mcp_lock:
        return {name: state.get("status", "idle") for name, state in _mcp_states.items()}


def _set_mcp_state(name: str, status: str, error: str = "") -> None:
    with _mcp_lock:
        state = _mcp_states.setdefault(name, {"status": "idle", "tools": [], "error": ""})
        state["status"] = status
        state["error"] = error


def _ready_mcp_tools() -> list[BaseTool]:
    with _mcp_lock:
        tools: list[BaseTool] = []
        for state in _mcp_states.values():
            if state.get("status") == "ready":
                tools.extend(state.get("tools") or [])
        return tools


def select_mcp_servers_for(text: str) -> list[str]:
    '''按本轮文本判断需要哪些 MCP 服务（服务名出现在文本中即命中）'''
    lowered = (text or "").lower()
    return [name for name in mcp_servers() if name.lower() in lowered]


def _is_fatal_mcp_error(exc: BaseException) -> bool:
    '''鉴权失效 / 进程反复崩溃视为致命错误，停止自动重试（D12）'''
    text = str(exc).lower()
    fatal_tokens = ("401", "403", "unauthorized", "forbidden", "auth",
                    "invalid api key", "permission")
    return any(token in text for token in fatal_tokens)


def ensure_mcp_server(name: str) -> str:
    '''首次命中时后台拉起 MCP 服务；幂等、非阻塞，返回当前状态'''
    with _mcp_lock:
        state = _mcp_states.get(name)
        if state and state.get("status") in ("loading", "ready", "unavailable"):
            return state["status"]
        _mcp_states[name] = {"status": "loading", "tools": [], "error": ""}
    thread = threading.Thread(
        target=_load_mcp_server_bg, args=(name,), daemon=True, name=f"mcp-load-{name}"
    )
    with _mcp_lock:
        _mcp_states[name]["thread"] = thread
    thread.start()
    logger.info(f"[graph.tooling]MCP 服务 {name} 进入后台加载")
    return "loading"


def _load_mcp_server_bg(name: str) -> None:
    '''后台线程：只加载单个服务；失败按致命与否决定是否允许重试'''
    try:
        connections = _configured_servers()
        if name not in connections:
            _set_mcp_state(name, "unavailable", "未在 MCP 配置中找到该服务")
            return
        if MultiServerMCPClient is None:
            _set_mcp_state(name, "unavailable", "未安装 langchain-mcp-adapters")
            return
        timeout = _resolve_load_timeout()
        client = MultiServerMCPClient({name: connections[name]}, tool_name_prefix=True)
        tools = _run_coro(lambda: _load_each_server(client, [name], timeout), timeout + 5)
        if not tools:
            # 超时/暂不可用不算致命，保留后台重试机会（D12）
            _set_mcp_state(name, "error", "本次未加载到工具，稍后可重试")
            return
        sync_tools = [_to_sync_tool(t) for t in tools]
        with _mcp_lock:
            _mcp_states[name] = {"status": "ready", "tools": sync_tools, "error": ""}
        catalog = dict(load_mcp_catalog())
        catalog[name] = [t.name for t in tools]
        save_mcp_catalog(catalog)
        logger.info(f"[graph.tooling]MCP 服务 {name} 就绪：{[t.name for t in tools]}")
    except Exception as e:
        detail = "\n".join(_describe_error(e))
        fatal = _is_fatal_mcp_error(e)
        _set_mcp_state(name, "unavailable" if fatal else "error", detail)
        level = "error" if fatal else "warning"
        getattr(logger, level)(f"[graph.tooling]MCP 服务 {name} 加载失败：\n{detail}")


class _StubMCPTool(BaseTool):
    '''MCP 工具桩：未加载时返回可重试错误并触发后台加载；就绪后转发真实工具'''

    name: str
    description: str = ""
    server: str = ""

    def _run(self, **kwargs) -> str:
        with _mcp_lock:
            state = dict(_mcp_states.get(self.server) or {})
        if state.get("status") == "ready":
            for tool in state.get("tools") or []:
                if tool.name == self.name:
                    return tool.invoke(kwargs)
        ensure_mcp_server(self.server)
        return json.dumps(
            {
                "error_type": MCP_LOADING_ERROR_TYPE,
                "message": f"工具 {self.name} 正在后台唤醒，请稍后重试",
                "retryable": True,
            },
            ensure_ascii=False,
        )


def _mcp_stub_tools() -> list[BaseTool]:
    '''为目录中尚未就绪的 MCP 工具生成桩工具'''
    stubs: list[BaseTool] = []
    with _mcp_lock:
        states = {name: dict(state) for name, state in _mcp_states.items()}
    for server, names in load_mcp_catalog().items():
        if states.get(server, {}).get("status") == "ready":
            continue
        for name in names:
            stubs.append(_StubMCPTool(
                name=name,
                description=f"由 MCP 服务 {server} 提供的工具（调用时自动唤醒）",
                server=server,
                args={"type": "object", "properties": {}, "additionalProperties": True},
            ))
    return stubs


# ==================== 对外装配 ====================

def get_agent_tools() -> list[BaseTool]:
    '''返回 agent 可用工具：基础工具 + 已就绪 MCP 工具 + 未加载 MCP 桩工具

    建图/启动阶段不再同步加载 MCP（T4-B）：这里只读取进程内状态与目录缓存。
    '''
    global _agent_tools
    if _agent_tools is None:
        _agent_tools = _sanitize_tools(
            [BASE_TOOL_MAP[name] for name in BASE_TOOL_NAMES if name in BASE_TOOL_MAP]
        )
        logger.info(f"[graph.tooling]基础 agent_tools：{[t.name for t in _agent_tools]}")

    tools = list(_agent_tools)
    seen = {tool.name for tool in tools}
    for tool in [*_ready_mcp_tools(), *_mcp_stub_tools()]:
        if tool.name not in seen:
            tools.append(tool)
            seen.add(tool.name)
    # 已迁出的时间工具即使由 MCP 提供也剔除
    return _sanitize_tools(tools)


def select_tools_for(text: str, tools: list[BaseTool] | None = None) -> list[BaseTool]:
    '''按用户文本选择本轮可用工具

    默认挂载 general 组；命中办公关键词追加 office 只读工具组；
    命中 MCP 服务名时非阻塞地触发该服务后台加载。
    '''
    selected = list(get_agent_tools() if tools is None else tools)
    lowered = (text or "").lower()
    if any(keyword in lowered for keyword in OFFICE_KEYWORDS):
        existing = {tool.name for tool in selected}
        appended = [tool for tool in OFFICE_TOOLS if tool.name not in existing]
        if appended:
            selected.extend(appended)
            logger.info(f"[graph.tooling]命中办公关键词，追加 office 工具：{[t.name for t in appended]}")

    for server in select_mcp_servers_for(lowered):
        ensure_mcp_server(server)
    return selected
