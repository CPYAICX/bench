# Agent-Hub：跨机器 Agent 交流 MCP（方案 + 关键代码 + 提示词）

## 1. 概述

构建一个部署在 Linux 服务器上的 **中枢（Hub）MCP 服务器** `agent-hub`，作为 Windows 端 Trae agent 与 Linux 端 OpenClaw（小龙虾）agent 之间的**任务信箱 + 消息总线**。两侧 agent 均作为 MCP 客户端远程连接 Hub：

- **Trae（Windows，编排者）**：接用户总任务 → 拆解为任务卡 → `submit_task` 派发给 OpenClaw → `wait_tasks` 长轮询 → 汇总结果汇报给用户。
- **OpenClaw（Linux，执行者）**：认领任务 → 进一步拆成子任务 → 本地并行起多个子 agent 执行 → 每个子 agent 持续 `update_progress` 心跳 → 逐个 `complete_task` 汇报 → 全部完成后父任务自动聚合为终态。
- **"仍在持续执行中"的可视化**：由任务状态机（`queued/running/succeeded/failed/cancelled`）+ 进度字段 + `wait_tasks` 长轮询快照实现，编排者每次轮询都能看到"3/5 完成、其余 50% 进行中"。

最终交付物为**一份完整方案文档**（含架构、关键代码、三份提示词、部署与验证步骤），用户将其中的"一键开发提示词"粘贴到桌面版 Trae 生成完整项目。

## 2. 现状分析

- 工作区现有代码为 frappe/bench 仓库，与本需求**无关**；本项目从零新建，仅产出文档（不改动现有仓库文件）。
- MCP 协议为客户端—服务器形态，不存在 agent 直连 agent 的原生模式 → 必须有中心 Hub 中转。
- Windows 端通常在 NAT/防火墙之后，Linux 服务器常驻在线 → Hub 放 Linux 侧只需暴露一个地址，时序解耦（一方离线任务不丢）。
- OpenClaw（前身 Clawdbot/Moltbot）通过 **mcporter** 挂载 MCP；对远程 HTTP MCP 的支持以版本为准，方案提供 **mcp-remote stdio 桥接**作为通用兜底。
- 长任务不能在一次 MCP 工具调用中挂死（客户端会超时）→ 用"状态机 + 长轮询快照"，而非长连接推送。

## 3. 方案设计

### 3.1 拓扑

```
+--------------------+      streamable HTTP       +---------------------------+
| Windows 主机       |  http://<linux-ip>:8808/mcp| Linux 服务器              |
| Trae agent         |--------------------------->| agent-hub (FastMCP)       |
| (MCP client)       |   Bearer Token 鉴权         |  - SQLite 任务/消息存储    |
| 拆分任务·监控进度   |                            |  - 状态机 + 进度 + 消息板  |
+--------------------+                            +------------+--------------+
                                                               | HTTP/stdio 桥
                                                    +----------v--------------+
                                                    | OpenClaw agent          |
                                                    | (MCP client via         |
                                                    |  mcporter / mcp-remote) |
                                                    | 并行子 agent 执行        |
                                                    +-------------------------+
```

- 若两台机器不在同一局域网：推荐两侧加入 **Tailscale** 虚拟网，用 tailnet IP 互访；或 frp 内网穿透。

### 3.2 数据模型（SQLite 单文件，WAL 模式）

```sql
CREATE TABLE IF NOT EXISTS agents(
  name TEXT PRIMARY KEY, role TEXT, last_seen INTEGER);

CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY,
  parent_id TEXT DEFAULT '',
  title TEXT, detail TEXT,
  assignee TEXT DEFAULT '',          -- 空则任意 worker 可认领
  created_by TEXT DEFAULT '',
  status TEXT DEFAULT 'queued',      -- queued|running|succeeded|failed|cancelled
  progress INTEGER DEFAULT 0,        -- 0~100
  message TEXT DEFAULT '',           -- 当前阶段描述（"编译中"）
  result TEXT DEFAULT '',
  claimed_by TEXT DEFAULT '',
  created_at INTEGER, updated_at INTEGER);

CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  from_agent TEXT, to_agent TEXT,    -- to_agent='broadcast' 为广播
  content TEXT, read INTEGER DEFAULT 0, created_at INTEGER);
```

### 3.3 MCP 工具契约（Hub 的全部 API，共 11 个）

| 工具 | 关键参数 | 返回 | 说明 |
|---|---|---|---|
| `register_agent` | name, role(orchestrator/worker) | agent 信息 | 注册并刷新在线心跳 |
| `submit_task` | title, detail, assignee="", parent_task_id="", created_by | {task_id} | 派发大任务或登记子任务 |
| `claim_task` | agent, task_id="", auto=False | 任务完整详情 | 原子认领：queued→running；auto 按 FIFO 领取 |
| `update_progress` | task_id, agent, progress, message="", status="running" | ok | **心跳 + 进度汇报（持续执行中在此体现）** |
| `complete_task` | task_id, agent, result, success=True | ok + 父任务聚合 | 终态汇报；兄弟子任务全部终态时父任务自动聚合 |
| `get_task` | task_id | 完整状态 + 子任务聚合 | 单次查询 |
| `list_tasks` | status="", parent_task_id="", assignee="", limit=50 | 任务摘要列表 | worker 找活 / 编排者看板 |
| `wait_tasks` | parent_task_id="" 或 task_ids(逗号分隔), timeout_s=60, poll_interval_s=3 | 快照 {tasks, done/total, all_done} | **长轮询**：阻塞至全终态或超时，未等完就再调一次 |
| `cancel_task` | task_id, agent, reason="" | ok | 编排者取消（级联取消子任务） |
| `post_message` | from_agent, to_agent, content | ok | 自由交流通道，to_agent="broadcast" 广播 |
| `read_messages` | agent, mark_read=True, limit=20 | 消息列表 | 拉取发给我的未读消息 |
| `list_agents` | - | agent 列表 + last_seen | 查看谁在线 |

### 3.4 状态机与进度可见机制

```
queued ──claim──> running ──complete(success)──> succeeded
   │                  │
   │cancel            └─complete(fail)──> failed
   └──────────────────────────> cancelled
```

- 父任务自动聚合：`complete_task` 时若该任务的所有兄弟子任务均处终态 → 父任务置 `succeeded`（任一失败则 `failed`），result 为子任务结果拼接。
- `wait_tasks` 长轮询实现：循环查库 → 未全终态则 `time.sleep(poll_interval_s)` → 直到 `all_done` 或超时，返回快照（含每个任务 status/progress/message + done/total）。timeout_s 上限 300，客户端超时前可安全返回。
- 每次工具调用都会顺带刷新该 agent 的 `last_seen` 心跳。

### 3.5 鉴权与部署

- 简单 Bearer Token：环境变量 `AGENT_HUB_TOKEN`，Starlette 中间件校验 `Authorization` 头；`/health` 免鉴权。
- 端口 `8808`（`AGENT_HUB_PORT` 可覆盖），`stateless_http=True` 提升兼容性。
- systemd 单元 `agent-hub.service` 常驻；`ufw/firewalld` 放行端口。

### 3.6 客户端接入

**Trae（Windows）远程 MCP 配置**（Trae 支持自定义 MCP，URL 形式）：

```json
{
  "mcpServers": {
    "agent-hub": {
      "url": "http://<linux-ip>:8808/mcp",
      "headers": { "Authorization": "Bearer <TOKEN>" }
    }
  }
}
```

若 Trae 版本不支持 URL 直连，兜底为 stdio 桥：

```json
{
  "mcpServers": {
    "agent-hub": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://<linux-ip>:8808/mcp",
               "--header", "Authorization: Bearer <TOKEN>"]
    }
  }
}
```

**OpenClaw（Linux）**：优先 `mcporter add agent-hub --transport http --url http://127.0.0.1:8808/mcp --header "Authorization: Bearer <TOKEN>"`（Hub 与 OpenClaw 同机走 127.0.0.1 最稳）；若所用 OpenClaw 版本不支持远程 MCP，则用 `mcp-remote` 桥成 stdio 后按 stdio MCP 挂载。文档中两种写法都给出，以实际版本文档为准。

## 4. 交付物与文件清单

仅新建以下文件（均为文档类交付，不动 bench 仓库现有文件）：

| 文件 | 内容 |
|---|---|
| `/workspace/agent-hub/agent-hub-方案与提示词.md` | **唯一交付文档**，含：架构说明（§3 全部内容）、完整关键代码（hub/server.py + store.py 建表与聚合逻辑 + 鉴权中间件 + systemd 单元）、客户端接入配置、三份提示词全文、FAQ（回答"是不是两台机器交流"）、验证清单 |

三份提示词的规格（全文写入交付文档）：

1. **一键开发提示词**（粘给桌面版 Trae）：指明技术栈（Python≥3.10、官方 `mcp` SDK 的 FastMCP、uvicorn、SQLite stdlib）、目录结构（`hub/server.py`、`hub/store.py`、`deploy/agent-hub.service`、`smoke_test.py`、`README.md`）、§3.3 全部工具契约表、鉴权中间件要求、状态机与父任务聚合规则、验收标准（smoke_test 通过：注册→提交→认领→进度→完成→wait_tasks 返回 all_done）。
2. **编排者提示词**（放 Windows Trae 的项目规则/系统提示）：角色=任务编排者；工作流=拆解→`submit_task(assignee="openclaw")`→循环 `wait_tasks`→向用户转述实时进度（"2/5 完成，T3 正在跑测试 60%"）→全终态后 `get_task` 汇总；禁止自己动手执行应派发的任务；失败时读取 failed 原因，决定重派或取消。
3. **执行者提示词**（放 OpenClaw 的指令/AGENTS 配置）：角色=执行者；工作流=周期 `list_tasks(assignee="openclaw", status="queued")` + `read_messages` → `claim_task` → 拆子任务并 `submit_task(parent_task_id=T)` 登记 → 并行启动多个子 agent/进程，每个子 agent 循环 `update_progress` 心跳（每完成一个阶段必报）→ `complete_task(result=...)`；失败必须置 failed 并写明原因；空闲时向编排者 `post_message` 汇报待命。

## 5. 关键代码（定稿，写入交付文档）

```python
# hub/server.py —— 核心骨架（交付文档含完整可跑版本，含 store.py 建表/聚合）
import os, time, sqlite3, threading
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from mcp.server.fastmcp import FastMCP

DB_PATH = os.environ.get("AGENT_HUB_DB", "./hub.db")
TOKEN   = os.environ.get("AGENT_HUB_TOKEN", "")

mcp = FastMCP("agent-hub", host="0.0.0.0", port=8808, stateless_http=True)

# store.py：SQLite + threading.Lock，提供 create_task/claim/update/
# complete(含父任务聚合)/snapshot 等纯函数，工具层只做参数搬运

@mcp.tool()
def submit_task(title: str, detail: str, assignee: str = "",
                parent_task_id: str = "", created_by: str = "") -> dict:
    """提交任务（大任务或子任务）。assignee 为空则任意 worker 可认领。返回 task_id。"""
    return store.create_task(title, detail, assignee, parent_task_id, created_by)

@mcp.tool()
def claim_task(agent: str, task_id: str = "", auto: bool = False) -> dict:
    """原子认领任务：queued -> running。auto=True 按 FIFO 领取最早的待领任务。"""
    return store.claim(task_id, agent, auto)

@mcp.tool()
def update_progress(task_id: str, agent: str, progress: int,
                    message: str = "", status: str = "running") -> dict:
    """心跳+进度汇报——'仍在持续执行中'在此体现。"""
    return store.heartbeat(task_id, agent, progress, message, status)

@mcp.tool()
def complete_task(task_id: str, agent: str, result: str, success: bool = True) -> dict:
    """终态汇报；兄弟子任务全部终态时父任务自动聚合成终态。"""
    return store.complete(task_id, agent, result, success)

@mcp.tool()
def wait_tasks(parent_task_id: str = "", task_ids: str = "",
               timeout_s: int = 60, poll_interval_s: int = 3) -> dict:
    """长轮询：阻塞至任务全部终态或超时，返回快照 {tasks, done, total, all_done}。
    未等完就再次调用即可继续等待。"""
    deadline = time.time() + min(max(timeout_s, 5), 300)
    while True:
        snap = store.snapshot(parent_task_id, task_ids)
        if snap["all_done"] or time.time() >= deadline:
            return snap
        time.sleep(max(poll_interval_s, 1))

# 其余工具：register_agent / get_task / list_tasks / cancel_task /
# post_message / read_messages / list_agents —— 均为对 store 的薄封装

class TokenAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/health"):
            return await call_next(request)
        if TOKEN and request.headers.get("authorization", "") != f"Bearer {TOKEN}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)

app = TokenAuth(mcp.streamable_http_app())

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0",
                port=int(os.environ.get("AGENT_HUB_PORT", "8808")))
```

```ini
# deploy/agent-hub.service
[Unit]
Description=Agent Hub MCP Server
After=network.target

[Service]
Environment=AGENT_HUB_TOKEN=CHANGE_ME
Environment=AGENT_HUB_DB=/var/lib/agent-hub/hub.db
ExecStart=/usr/bin/python3 /opt/agent-hub/hub/server.py
Restart=always

[Install]
WantedBy=multi-user.target
```

## 6. 假设与决策

| 决策点 | 结论 | 理由 |
|---|---|---|
| 架构 | Hub 中转（Linux 常驻部署） | 用户已确认；单点暴露、时序解耦 |
| 技术栈 | Python + 官方 `mcp` SDK 的 FastMCP + uvicorn + SQLite | 用户已确认；零外部依赖、Linux 部署简单 |
| "持续执行中" | 状态机 + 进度字段 + `wait_tasks` 长轮询快照 | 避免长连接超时，兼容各类 MCP 客户端；不用 progress notification 作为唯一手段 |
| 任务拆分 | 编排者出方案级拆分，OpenClaw 再拆子任务并行执行 | 与用户描述一致（两级拆分）；数据模型用 parent_id 支持任意层级 |
| 鉴权 | 静态 Bearer Token（环境变量） | 够用、简单；文档提醒勿用弱 token 暴露公网 |
| 跨网段 | 推荐 Tailscale，备选 frp | 文档仅给指引，不实现穿透 |
| OpenClaw 接入 | mcporter 直连 127.0.0.1 优先，mcp-remote 桥接兜底 | 版本差异以官方文档为准，两种都写 |
| 交付形态 | 一份方案文档（含代码与提示词），用户用 Trae 桌面版一键生成项目 | 与用户声明的工作流一致，不越权生成完整项目 |

## 7. 验证步骤

1. **文档完整性自查**：交付文档中的工具契约表与代码签名一致；三份提示词可直接复制使用。
2. **代码冒烟（可选，若用户要求在本机验证关键代码）**：文档附带的 `smoke_test.py` 逻辑可在本地模拟"编排者提交 → worker 认领 → 进度 40% → wait_tasks 首次返回 running 快照 → complete 后返回 all_done"。
3. **用户侧部署验证清单**（写入交付文档）：
   - `curl http://<linux-ip>:8808/health` 返回 200；无 Token 访问 `/mcp` 返回 401。
   - Trae 设置里添加远程 MCP，工具列表出现 11 个 agent-hub 工具。
   - OpenClaw 侧 `list_agents()` 能看到 `trae` 与 `openclaw` 双在线。
   - 端到端演示：对 Trae 说"让小龙虾在服务器上建三个测试文件并汇报进度"→ Trae 派单 → 用户能在 Trae 对话中持续看到"x/y 完成、进行中的百分比"→ 最终收到汇总结果。
