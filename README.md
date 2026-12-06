# DesktopAI_Hadali

基于 PySide6 + Live2D 的桌面情感陪伴 AI 助手「哈达莉」。形象为 Live2D 模型（HiYori），对话引擎以 LangGraph 情感陪伴主图为核心（兼容任意 OpenAI 协议大模型），具备感知门控、ReAct 工具循环、情感标签驱动的表情动画、qwen3-tts 流式语音播报与可选 MCP 工具扩展。哈达莉专注于日常陪伴聊天与情绪回应。

## 功能特性

- Live2D 桌宠形象，随窗口等比缩放
- 流式对话：回复逐 token 显示，支持思考中打断
- LangGraph 陪伴主图：感知门控（游戏请求进入占位子图，其余进入陪伴 agent）+ ReAct 工具循环
- 内置工具：天气查询 / 联网搜索 / 办公只读工具（按关键词挂载）；可选接入 MCP 工具（目录缓存 + 异步懒加载，未配置自动降级）
- 工具治理：敏感工具 HITL 审批（`interrupt` + `Command(resume)`；挂起时事件流下发 `approval.request`，桌宠弹窗确认后经 `/v1/approval` 恢复；windows-mcp 电脑操作整组按服务前缀纳入）、结构化工具错误 + 有限次（≤2）自愈重试
- 时间感知：消息自动附加时间戳，UI 展示保持干净文本
- 对话历史持久化：MemorySaver 维持多轮上下文，JSON 镜像保证重启后仍记得之前的对话
- 分层记忆：L3 会话热缓存 + L2 结构化事实库（`chat_history/facts.json`），偏好改口自动覆盖旧值（遗忘感知）；L0 LanceDB 本地向量库支持深度情感回查（召回带 `[Scope: history]` 注入后缀动态段，可关闭）
- 上下文装配器：人格 + 画像前置、关系摘要中段、最近对话/工具后缀；超预算按优先级裁剪，人格底座永不裁剪
- 工具上下文提炼归档：工具结果加 `[Tool: name]` 标签并截断，只有价值事实写入 L2，原始日志不污染记忆
- 语音播报：qwen3-tts 单例状态机（`connecting/ready/down`）+ 动态分段流式合成（首段短、后续 24~48 字、短句合并）+ 音频背压（文字最多领先语音约 6 秒）；单段流式中断时保留已播部分、未出声则重试一次；失败只出文字，不回落其他音色
- 环境感知：客户端随请求上报 `tts_status`，后端结合 MCP 加载状态注入提示词，以人格化语言解释「声音 / 工具暂不可用」
- 可观测性与评测工程：本地 `logs/turns.jsonl` 为唯一真源，可选 LangSmith 全链路追踪（默认关闭、零网络）；dataset 导出 / 版本对比脚本 + 本地评测门控（确定性硬条件、live/judge 软条件）
- 情感动画：10 种情感标签映射到 6 组 HiYori 动作，播完平滑回到常态
- Live2D 自然表现：眼睛/头部跟随鼠标，空闲 8~15 秒随机播放动作组，AI 表情动作始终优先
- 半透明聊天框，支持拖拽窗口、滚轮缩放；右键菜单可最小化到托盘或退出

> Live2D 形象来源于 Live2D 官方免费模型（HiYori），仅用于学习与演示。

## 项目结构

- `main.py`              程序入口（`client.main` 的 shim，保持 `python main.py` 可用）
- `client/`              客户端（UI 进程）
  - `client/main.py`     客户端入口：初始化 OpenGL → 启动后端并等待就绪 → 显示窗口
  - `client/ui/`         ChatBox（三态聊天框）/ Live2DWidget（渲染与表情）/ ImageWindow（主窗口）
  - `client/transport/`  Transport 接口 + SseWorker(QThread) + SSE 事件解析
  - `client/voice/tts.py` 语音合成（qwen3-tts 单例 + 分段流式）
  - `client/emotion_map.py` 情感 → 动作组映射与播放
  - `client/server_launcher.py` 后端探活、自动拉起与退出清理
- `backend/`             后端（无 GUI）
  - `backend/api/`       FastAPI 路由 / 服务容器 / token 校验（`python -m backend`）
  - `backend/agent/`     LangGraph 陪伴主图、历史与回合类型、公共工具
    - `backend/agent/memory/`  分层记忆：L2 结构化事实库（`FactStore` / `FactExtractor` / 画像 API）+ L0 LanceDB 向量库（`vector_store` / `retrieve`）
    - `backend/agent/context/` 上下文装配器（`build_context` / 预算裁剪 / 工具标签 / L0 召回段）
  - `backend/core/`      纯逻辑门面与会话管理（`facade` / `session` / `tracing`）
  - `backend/protocol/`  前后端共用的请求与 SSE 事件模型
  - `backend/model_factory/` 模型工厂（langchain ChatOpenAI，工厂模式）
- `archive/legacy_multi_mode/` 旧版多模式 agent 归档（不参与运行与测试）
- `utils/`               配置 / 日志 / 路径 / 提示词 / .env / 时间注入工具
- `prompts/`             系统提示词文本（不硬编码在代码中）
- `config/`              提示词路径 yaml；MCP 示例 `mcp_servers.example.json`
- `tests/`               单元测试（`pytest`，覆盖逻辑模块与陪伴主图）
- `evals/`               行为评测（确定性回归 + 可选 live 冒烟）
- `bench/`               真实模型性能基准（延迟 / 工具率，需 API Key 与网络）
- `docs/`                技术文档、前后端接口 JSON 契约、开发文档
- `scripts/`             开发与评测脚本（`expression_tester.py` 表情调试；`eval_dataset.py` / `eval_experiment.py` / `run_eval_gate.py`）
- `Resources/`           Live2D 模型资源（HiYori 模型 + 动作）

## 运行指南

### 1. 前置依赖

| 依赖 | 要求 | 说明 |
| --- | --- | --- |
| Python | 3.13+ | 项目声明 `requires-python >=3.13`，在 3.13.0 验证 |
| uv | 建议 0.10+ | 依赖管理与运行入口（`uv sync` / `uv run`），在 0.10.12 验证 |
| Node.js + npm | 18+（可选） | 仅部分 MCP 服务通过 `npx` 提供；不接入这类服务可不装。在 Node v24.10.0 / npm 11.19.0 验证 |
| Windows | 10/11 | Live2D 透明窗口依赖 OpenGL |

`uv` 安装后自带 `uvx`，用于运行 Python 版 MCP 服务（如 `mcp-server-fetch`）。

### 2. .env 配置

在项目根目录创建 `.env`，模板如下：

```text
# 环境变量配置文件（敏感信息，勿提交）

# 1. 大模型连接（支持任意 OpenAI 协议：DeepSeek / 通义兼容端 / 本地 vLLM 等）
API_KEY=sk-你的llm密钥
BASE_URL=https://api.deepseek.com/v1
MODEL=deepseek-chat

# 2. 语音合成（TTS，qwen3-tts 单源；未配置则只显示文字）
DASHSCOPE_API_KEY=sk-你的阿里云密钥
DASHSCOPE_MODEL=qwen3-tts-flash
DASHSCOPE_VOICE=Cherry
```

说明：

- `API_KEY` / `BASE_URL` / `MODEL` 为必填，默认 DeepSeek。
- TTS 仅使用 `DASHSCOPE_API_KEY` 对应的 qwen3-tts（默认 `qwen3-tts-flash` + `Cherry`）；未配置或合成失败时状态转为 `down`，只显示文字并由提示词驱动人格化说明，不回落其他音色。旧的自定义声音设计模型 `qwen3-tts-vd-2026-01-26` 已下线，对应 `qwen-tts-vd-*` 音色不可再用。
- 其余可选环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HADALI_TOKEN` | 空 | 后端接口校验 token；未配置仅建议本机使用 |
| `MCP_CONFIG_PATH` | `config/mcp_servers.json` | MCP 配置文件路径（生成工具目录用） |
| `MCP_CATALOG_PATH` | `config/mcp_catalog.json` | MCP 工具目录缓存路径（运行时生成，已 gitignore） |
| `MCP_LOAD_TIMEOUT` | `30` | 单个 MCP 服务后台加载超时（秒） |
| `TTS_MAX_AHEAD_SECONDS` | `6` | 文字最多领先语音的秒数；越小音字越同步、文字出现越慢 |
| `TTS_REQUEST_TIMEOUT` | `20` | 单次 TTS 合成请求超时（秒）；超时即失败并转入 `down`，下条消息再重连 |
| `VECTOR_INDEX_PATH` | 历史文件同目录 `vector_index` | L0 LanceDB 索引目录；默认 `chat_history/vector_index`（已 gitignore） |
| `VECTOR_RECALL_ENABLED` | `1` | 设为 `0` 关闭 L0 自动回查（评测 / 单测默认关闭） |
| `LANGCHAIN_TRACING_V2` | 空 | 设为 `true` 且配置 Key 时开启 LangSmith 上报；默认零网络 |
| `LANGSMITH_API_KEY` | 空 | LangSmith Key（可选）；未配置时追踪完全降级为本地 JSONL |
| `LANGSMITH_PROJECT` | `hadali` | LangSmith 项目名（可选） |

### 3. MCP 配置（非强制）

不配置时仅使用内置的天气 / 联网搜索工具，功能正常。

1. 复制配置模板：

   ```powershell
   copy config\mcp_servers.example.json config\mcp_servers.json
   ```

2. 按需填写 `mcpServers`（支持 `stdio` / `sse` / `streamable_http`）。推荐示例：

   ```json
   {
     "mcpServers": {
       "filesystem": {
         "transport": "stdio",
         "command": "npx",
         "args": ["-y", "@modelcontextprotocol/server-filesystem", "D:\\soft\\ai_workspace"]
       },
       "fetch": {
         "transport": "stdio",
         "command": "uvx",
         "args": ["mcp-server-fetch"]
       },
       "duckduckgo_search": {
         "transport": "stdio",
         "command": "uvx",
         "args": ["duckduckgo-mcp-server"]
       },
       "context7": {
         "transport": "stdio",
         "command": "npx",
         "args": ["-y", "@upstash/context7-mcp"]
       },
       "windows-mcp": {
         "transport": "stdio",
         "command": "uvx",
         "args": ["windows-mcp"]
       },
     }
   }
   ```

3. 重启后端（重开客户端即可）。启动时只读取配置生成工具目录（`config/mcp_catalog.json`），**不启动子进程**；模型首次调用某服务工具时才在后台拉起并握手，加载期间返回可重试提示，就绪后同一进程内复用。
4. 验证日志出现 `[graph.tooling]MCP 服务 filesystem 进入后台加载` 与 `MCP 服务 filesystem 就绪：['filesystem_read_file', ...]`，工具名带服务名前缀。
5. 对话中直接描述任务，或点名“用 context7 查一下这个库的文档”。

注意事项：

- 多个服务**逐个独立加载**，某个服务包名错误 / 启动失败 / 超时只跳过自身并打印原因链，不影响其他服务，也不影响聊天。
- `uvx` 服务首次启动会安装依赖（`mcp-server-fetch` 等可能较慢）；可先 `uv tool install mcp-server-fetch` 预热，或调大 `MCP_LOAD_TIMEOUT`。
- Windows 下 `npx` 报 `EPERM ... _cacache\tmp` 表示 npm 缓存目录不可写；可在该服务配置里加 `"env": {"npm_config_cache": "D:\\可写目录"}`。
- 部分 npm 包（如 `duckduckgo-mcp`）依赖 Bun；未安装 Bun 时建议改用 `uvx duckduckgo-mcp-server`。
- 真实配置可能含密钥，已在 `.gitignore` 中忽略。

### 4. 运行方式

前后端分离：`client/` 负责界面、表情与语音，`backend/` 持有 Agent、历史、工具与大模型配置，二者通过本机 HTTP + SSE 通信（默认 `http://127.0.0.1:8765`）。

1. 安装依赖：

   ```powershell
   uv sync
   ```

2. 完成 `.env`（以及可选的 MCP）配置。

3. 启动（推荐：客户端自动探活，必要时拉起后端）：

   ```powershell
   uv run python main.py
   ```

   客户端会**先启动并等待后端就绪，再显示桌宠窗口**，避免后端未就绪时提前对话；首次等待主要来自后端导入依赖。若后端启动失败，窗口仍会显示并给出错误提示。

   也可分开启动，便于查看后端日志或多客户端接入：

   ```powershell
   uv run python -m backend --port 8765
   uv run python main.py --server-url http://127.0.0.1:8765 --no-spawn
   ```

4. 运行测试与评测：

   ```powershell
   uv run pytest -q                     # 单元测试（无需 API Key）
   uv run pytest evals/ -q              # 行为评测（确定性回归，无需 API Key）
   uv run python scripts/run_eval_gate.py   # 评测门控（确定性硬条件）
   $env:RUN_LIVE_EVALS = "1"
   uv run pytest evals/live -m live -q  # 实时冒烟（需 .env 配置 API_KEY）
   ```

   `tests/` 覆盖模块逻辑（442 条），`evals/` 覆盖路由/工具/时间/容错/流式/记忆/事实/上下文/打断恢复/深度回查等行为回归
   （默认 37 条确定性 + 3 条 live skip + 2 条 judge skip），
   `bench/` 用真实模型统计延迟与工具调用率，三者分工详见 [评测说明](evals/README.md)；
   dataset / experiment / 门控见 `scripts/` 与 `docs/ci/`。

> 后端按 `session_id` 隔离历史（桌面端默认 `default`）。
> `python main.py` 仍是原入口（现为 `client/main.py` 的 shim）。

更详细的实现说明见 [项目技术文档](docs/项目技术文档.md)，前后端对接以 [接口 JSON 契约](docs/前后端接口JSON契约_v1.md) 为准。
