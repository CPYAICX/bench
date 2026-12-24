# agent-hub —— 跨机器 Agent 交流 MCP：方案 · 关键代码 · 提示词

> 一份文档搞定全部：架构 + 代码 + 三份提示词 + 部署 + 验收。
> 用法：把 [§7.1 一键开发提示词](#71-提示词一粘给桌面版-trae-一键生成整个项目) 整段复制给桌面版 Trae，生成完整项目后按 §9 部署。

---

## 0. 快速回顾：你要的到底是什么

两台机器（Windows 上的 Trae agent + Linux 服务器上的 OpenClaw/小龙虾）需要一个**交流渠道**：一个拆分任务，一个执行并持续汇报进度。

**角色分工：Linux 上的 OpenClaw = 编排者，Windows 上的 Trae = 执行者。** 这个方向更好：编排者与 Hub 同机常驻在线——Windows 关机时任务照常排队，用户还能通过 OpenClaw 的聊天渠道（Telegram/微信等）随时随地派任务、问进度；唯一要求是 Windows 侧保持一个 Trae 会话作为"常驻工人"。

**答案：是两台机器的交流，但不是 agent 点对点直连，而是"双客户端 + 中心信箱"中转。** MCP 是客户端—服务器协议，所以我们在常驻在线的 Linux 服务器上部署一个中枢 MCP 服务器（agent-hub），两边都作为 MCP 客户端连接它。

## 1. FAQ：两个关键问题

**Q1：这其实是不是两台机器之间的交流？**
是。但形态是 `OpenClaw --任务--> Hub <--轮询-- Trae`，Hub 是任务信箱 + 消息总线。好处：只暴露一个地址；两边时序解耦（Windows 关机任务不丢）；天然支持 NAT 后的 Windows 主动连出。

**Q2：MCP 有自己的 Web 端吗？方便实时监测每个 agent 的工作情况？**
MCP 协议本身不带 UI。但 Hub 本身是 Web 服务，本方案**内置一个监控页面**（同进程同端口，零额外部署）：浏览器打开 `http://<linux-ip>:8808/?token=xxx`，即可看到——每个 agent 在线状态、所有任务/子任务的状态徽章与实时进度条、当前阶段描述、结果、最近消息。2 秒自动刷新。

**Q3：后期能不能接入 N 个 agent（不止两个）？便携终端能不能当监控屏？**
能，天生支持。Hub 的 agents 表按名字注册、不设数量上限；任务用 assignee 精准派给某个 agent，或留空让任意 worker 抢单，N 个执行者并行互不干扰。新 agent 接入只需三步：装 MCP 客户端 → 配置指向 Hub 地址 + Token → 用唯一名字 register_agent。Linux 上的 OpenClaw 当大管家统一拆解派单；手机/平板浏览器打开 `http://<linux-ip>:8808/` 就是监控屏（面板自适应移动端），可实时查看每个 agent 的干活情况，并对"疑似卡住 / 执行者离线"高亮告警（见 §5）。

## 2. 架构

```
+--------------------+     streamable HTTP      +--------------------------------+
| Windows 主机        |  http://<ip>:8808/mcp    | Linux 服务器                    |
| Trae agent         |------------------------->| agent-hub (FastMCP + uvicorn)  |
| (执行者/MCP client) |  Bearer Token 鉴权        |  - SQLite：任务/消息/agent心跳   |
| 认领任务·并行执行·汇报|                          |  - 状态机 + 进度 + 父任务聚合    |
+--------------------+                          |  - /mcp   MCP 协议端点          |
                                                |  - /      Web 监控面板          |
                                                |  - /api/overview  面板数据接口  |
                                                +---------------+----------------+
                                                                | 同机 127.0.0.1
                                                +---------------v----------------+
                                                | OpenClaw（编排者/MCP client）   |
                                                | 经 mcporter 或 mcp-remote 接入  |
                                                | 拆解任务 → 派发 → 跟踪进度汇总  |
                                                +--------------------------------+
```

两台机器不在同一局域网时：推荐两边都加入 **Tailscale**，用 tailnet IP 互访；或用 frp 穿透。

## 3. 数据模型（SQLite 单文件，WAL 模式）

```sql
CREATE TABLE IF NOT EXISTS agents(
  name TEXT PRIMARY KEY,
  role TEXT DEFAULT 'worker',            -- orchestrator | worker
  last_seen INTEGER DEFAULT 0);          -- unix 秒，每次工具调用刷新

CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY,                   -- 8 字节短 id
  parent_id TEXT DEFAULT '',             -- 子任务指向主任务；支持多级
  title TEXT,
  detail TEXT DEFAULT '',
  assignee TEXT DEFAULT '',              -- 空 = 任意 worker 可认领
  created_by TEXT DEFAULT '',
  status TEXT DEFAULT 'queued',          -- queued|running|succeeded|failed|cancelled
  progress INTEGER DEFAULT 0,            -- 0~100
  message TEXT DEFAULT '',               -- 当前阶段描述（"正在跑单元测试"）
  result TEXT DEFAULT '',
  claimed_by TEXT DEFAULT '',
  created_at INTEGER, updated_at INTEGER);

CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  from_agent TEXT, to_agent TEXT,        -- to_agent='broadcast' 为广播
  content TEXT,
  read INTEGER DEFAULT 0,
  created_at INTEGER);
```

## 4. MCP 工具契约（Hub 的全部 API，11 个）

| 工具 | 关键参数 | 返回 | 说明 |
|---|---|---|---|
| `register_agent` | name, role | agent 信息 | 注册并刷新在线心跳 |
| `submit_task` | title, detail, assignee="", parent_task_id="", created_by | {task_id} | 派发主任务或登记子任务 |
| `claim_task` | agent, task_id="", auto=False | {claimed, task} | 原子认领 queued→running；auto 按 FIFO 领取 assignee 为空或等于自己的最早任务 |
| `update_progress` | task_id, agent, progress, message="", status="running" | {ok} | **心跳+进度汇报，"仍在持续执行中"在此体现** |
| `complete_task` | task_id, agent, result, success=True | {ok, parent_update} | 终态汇报；兄弟子任务全终态时父任务自动聚合 |
| `get_task` | task_id | 任务详情 + 子任务列表 | 单次查询 |
| `list_tasks` | status="", parent_task_id="", assignee="", limit=50 | 摘要列表 | 执行者找活 / 编排者看板 |
| `wait_tasks` | parent_task_id="" 或 task_ids(逗号分隔), timeout_s=60, poll_interval_s=3 | {tasks, done, total, all_done} | **长轮询**：阻塞至全终态或超时；未等完就再调一次 |
| `cancel_task` | task_id, agent, reason="" | {ok} | 取消任务并级联取消未完成的子任务 |
| `post_message` | from_agent, to_agent, content | {ok} | 自由交流通道；to_agent="broadcast" 广播 |
| `read_messages` | agent, mark_read=True, limit=20 | 消息列表 | 拉取发给我的未读消息（含广播） |

状态机：

```
queued ──claim──> running ──complete(success)──> succeeded
   │                  │
   │cancel            └──complete(fail)──> failed
   └─────────────────────────> cancelled
```

父任务自动聚合：任一子任务 `complete_task` 后，若其兄弟子任务全部终态 → 父任务置 `succeeded`（有失败则 `failed`），result 拼接全部子任务结果；逐级向上递归。

## 5. Web 监控面板设计（Hub 内置，无额外部署）

- 地址：`http://<linux-ip>:8808/`，首次打开输入 Token（存 localStorage）。
- 数据接口：`GET /api/overview?token=xxx` 一次性返回 `{agents, tasks, messages}`；页面每 2 秒 fetch 刷新。
- 展示：
  - 顶栏：agent 名片（●绿=90 秒内有心跳 / ○灰=离线，含角色）；
  - 任务卡片：只列主任务，状态徽章（排队/运行/成功/失败/取消 五色）+ 总进度条 + "2/5 子任务" 聚合计数 + 当前阶段文字；
  - 子任务缩进行：各自的状态徽章 + 进度条 + 最新 message；
  - 消息流：最近 50 条 agent 间消息；
  - 卡住告警：`running` 任务的 `updated_at` 超过 5 分钟未变化 → 黄色"疑似卡住"徽章；任务在跑但 `claimed_by` 的 agent 心跳超过 90 秒 → 红色"执行者离线"徽章。
- 技术形态：单文件 `dashboard.html`（原生 HTML/CSS/JS，无构建、无依赖），由 Hub 用 `HTMLResponse` 直接伺服。

## 6. 关键代码

> 以下是**定稿关键代码**，与 §7.1 提示词等价——Trae 生成的项目应与此逻辑一致。

### 6.1 hub/store.py（存储与状态机，全部核心逻辑）

```python
"""agent-hub 存储层：SQLite + 线程锁，纯函数，供 server.py 工具层调用。"""
import secrets, sqlite3, threading, time

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

DDL = """
CREATE TABLE IF NOT EXISTS agents(
  name TEXT PRIMARY KEY, role TEXT DEFAULT 'worker', last_seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY, parent_id TEXT DEFAULT '', title TEXT, detail TEXT DEFAULT '',
  assignee TEXT DEFAULT '', created_by TEXT DEFAULT '', status TEXT DEFAULT 'queued',
  progress INTEGER DEFAULT 0, message TEXT DEFAULT '', result TEXT DEFAULT '',
  claimed_by TEXT DEFAULT '', created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, from_agent TEXT, to_agent TEXT,
  content TEXT, read INTEGER DEFAULT 0, created_at INTEGER);
"""

def init(db_path: str):
    global _conn
    _conn = sqlite3.connect(db_path, check_same_thread=False, timeout=10)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(DDL)
    _conn.commit()

def _now() -> int:
    return int(time.time())

def touch_agent(name: str, role: str = "worker"):
    with _lock:
        _conn.execute(
            "INSERT INTO agents(name, role, last_seen) VALUES(?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET role=excluded.role, last_seen=excluded.last_seen",
            (name, role, _now()))
        _conn.commit()

def create_task(title: str, detail: str = "", assignee: str = "",
                parent_id: str = "", created_by: str = "") -> dict:
    tid = secrets.token_hex(4)
    with _lock:
        _conn.execute(
            "INSERT INTO tasks(id,parent_id,title,detail,assignee,created_by,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (tid, parent_id, title, detail, assignee, created_by, _now(), _now()))
        _conn.commit()
    return {"task_id": tid}

def claim(task_id: str, agent: str, auto: bool = False) -> dict:
    with _lock:
        if auto:
            row = _conn.execute(
                "SELECT id FROM tasks WHERE status='queued' "
                "AND (assignee='' OR assignee=?) ORDER BY created_at LIMIT 1",
                (agent,)).fetchone()
            if not row:
                return {"claimed": False, "reason": "no queued task"}
            task_id = row["id"]
        cur = _conn.execute(
            "UPDATE tasks SET status='running', claimed_by=?, updated_at=? "
            "WHERE id=? AND status='queued'", (agent, _now(), task_id))
        _conn.commit()
        row = _conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    return {"claimed": bool(cur.rowcount), "task": dict(row) if row else None}

def heartbeat(task_id: str, agent: str, progress: int,
              message: str = "", status: str = "running") -> dict:
    with _lock:
        _conn.execute(
            "UPDATE tasks SET progress=?, message=?, status=?, claimed_by=?, updated_at=? "
            "WHERE id=?",
            (max(0, min(100, int(progress))), message, status, agent, _now(), task_id))
        _conn.commit()
    return {"ok": True}

def _children(parent_id: str) -> list[dict]:
    return [dict(r) for r in _conn.execute(
        "SELECT * FROM tasks WHERE parent_id=? ORDER BY created_at",
        (parent_id,)).fetchall()]

def _maybe_aggregate(parent_id: str):
    kids = _children(parent_id)
    if not kids or any(k["status"] not in ("succeeded", "failed", "cancelled")
                       for k in kids):
        return None
    ok = all(k["status"] == "succeeded" for k in kids)
    result = "\n".join(f"[{k['id']}] {k['title']} -> {k['status']}\n{k['result']}"
                       for k in kids)
    _conn.execute(
        "UPDATE tasks SET status=?, result=?, progress=100, updated_at=? WHERE id=?",
        ("succeeded" if ok else "failed", result, _now(), parent_id))
    row = _conn.execute("SELECT parent_id FROM tasks WHERE id=?",
                        (parent_id,)).fetchone()
    if row and row["parent_id"]:
        _maybe_aggregate(row["parent_id"])
    return {"task_id": parent_id, "status": "succeeded" if ok else "failed"}

def complete(task_id: str, agent: str, result: str, success: bool = True) -> dict:
    with _lock:
        _conn.execute(
            "UPDATE tasks SET status=?, result=?, progress=100, updated_at=? WHERE id=?",
            ("succeeded" if success else "failed", result, _now(), task_id))
        row = _conn.execute("SELECT parent_id FROM tasks WHERE id=?",
                            (task_id,)).fetchone()
        agg = _maybe_aggregate(row["parent_id"]) if row and row["parent_id"] else None
        _conn.commit()
    return {"ok": True, "parent_update": agg}

def snapshot(parent_id: str = "", task_ids: str = "") -> dict:
    with _lock:
        if parent_id:
            root = _conn.execute("SELECT * FROM tasks WHERE id=?",
                                 (parent_id,)).fetchone()
            rows = ([dict(root)] if root else []) + _children(parent_id)
        elif task_ids:
            ids = [t.strip() for t in task_ids.split(",") if t.strip()]
            q = f"SELECT * FROM tasks WHERE id IN ({','.join('?'*len(ids))})"
            rows = [dict(r) for r in _conn.execute(q, ids).fetchall()]
        else:
            rows = [dict(r) for r in _conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100")]
    done = sum(1 for r in rows
               if r["status"] in ("succeeded", "failed", "cancelled"))
    return {"tasks": rows, "done": done, "total": len(rows),
            "all_done": bool(rows) and done == len(rows)}

def cancel(task_id: str, agent: str, reason: str = "") -> dict:
    with _lock:
        ids = [task_id]
        while ids:
            tid = ids.pop()
            _conn.execute(
                "UPDATE tasks SET status='cancelled', message=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','running')",
                (f"cancelled by {agent}: {reason}", _now(), tid))
            ids += [k["id"] for k in _children(tid)]
        _conn.commit()
    return {"ok": True}

def post_message(from_agent: str, to_agent: str, content: str) -> dict:
    with _lock:
        _conn.execute(
            "INSERT INTO messages(from_agent,to_agent,content,created_at) "
            "VALUES(?,?,?,?)", (from_agent, to_agent, content, _now()))
        _conn.commit()
    return {"ok": True}

def read_messages(agent: str, mark_read: bool = True, limit: int = 20) -> list[dict]:
    with _lock:
        rows = [dict(r) for r in _conn.execute(
            "SELECT * FROM messages WHERE to_agent IN (?, 'broadcast') AND read=0 "
            "ORDER BY id DESC LIMIT ?", (agent, limit)).fetchall()]
        if mark_read and rows:
            _conn.execute(f"UPDATE messages SET read=1 WHERE id IN "
                          f"({','.join('?'*len(rows))})", [r["id"] for r in rows])
        _conn.commit()
    return rows

def list_agents() -> list[dict]:
    with _lock:
        return [dict(r) for r in _conn.execute("SELECT * FROM agents").fetchall()]

def overview() -> dict:
    with _lock:
        return {
            "now": _now(),
            "agents": [dict(r) for r in _conn.execute("SELECT * FROM agents")],
            "tasks": [dict(r) for r in _conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT 200")],
            "messages": [dict(r) for r in _conn.execute(
                "SELECT * FROM messages ORDER BY id DESC LIMIT 50")],
        }
```

### 6.2 hub/server.py（MCP 工具层 + 鉴权 + Web 面板路由）

```python
"""agent-hub 主服务：MCP 工具 + Web 监控面板，单进程单端口。"""
import os, time
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP

import store

TOKEN   = os.environ.get("AGENT_HUB_TOKEN", "")
PORT    = int(os.environ.get("AGENT_HUB_PORT", "8808"))

store.init(os.environ.get("AGENT_HUB_DB", "./hub.db"))
mcp = FastMCP("agent-hub", host="0.0.0.0", port=PORT, stateless_http=True)

# ---------------- MCP 工具（对 store 的薄封装） ----------------

@mcp.tool()
def register_agent(name: str, role: str = "worker") -> dict:
    """注册/刷新 agent 在线状态。role: orchestrator | worker"""
    store.touch_agent(name, role)
    return {"ok": True, "name": name, "role": role}

@mcp.tool()
def submit_task(title: str, detail: str, assignee: str = "",
                parent_task_id: str = "", created_by: str = "") -> dict:
    """提交任务（主任务或子任务）。assignee 为空则任意 worker 可认领。"""
    return store.create_task(title, detail, assignee, parent_task_id, created_by)

@mcp.tool()
def claim_task(agent: str, task_id: str = "", auto: bool = False) -> dict:
    """原子认领：queued -> running。auto=True 按 FIFO 领取最早的待领任务。"""
    store.touch_agent(agent)
    return store.claim(task_id, agent, auto)

@mcp.tool()
def update_progress(task_id: str, agent: str, progress: int,
                    message: str = "", status: str = "running") -> dict:
    """心跳+进度汇报——让编排者和监控面板看到'仍在持续执行中'。"""
    store.touch_agent(agent)
    return store.heartbeat(task_id, agent, progress, message, status)

@mcp.tool()
def complete_task(task_id: str, agent: str, result: str, success: bool = True) -> dict:
    """终态汇报。兄弟子任务全部终态时父任务自动聚合成终态。"""
    store.touch_agent(agent)
    return store.complete(task_id, agent, result, success)

@mcp.tool()
def get_task(task_id: str) -> dict:
    """查询单个任务详情（含子任务列表）。"""
    snap = store.snapshot(task_ids=task_id)
    if not snap["tasks"]:
        return {"error": "task not found"}
    t = snap["tasks"][0]
    with store._lock:
        children = store._children(task_id)
    t["children"] = children
    return t

@mcp.tool()
def list_tasks(status: str = "", parent_task_id: str = "",
               assignee: str = "", limit: int = 50) -> dict:
    """按条件列出任务摘要（status/assignee/parent 任一过滤）。"""
    rows = store.snapshot()["tasks"]  # 最近 100 条兜底
    out = [r for r in rows
           if (not status or r["status"] == status)
           and (not parent_task_id or r["parent_id"] == parent_task_id)
           and (not assignee or r["assignee"] == assignee)]
    return {"tasks": out[:limit]}

@mcp.tool()
def wait_tasks(parent_task_id: str = "", task_ids: str = "",
               timeout_s: int = 60, poll_interval_s: int = 3) -> dict:
    """长轮询：阻塞至任务全部终态或超时，返回快照。未等完就再次调用。"""
    deadline = time.time() + min(max(timeout_s, 5), 300)
    while True:
        snap = store.snapshot(parent_task_id, task_ids)
        if snap["all_done"] or time.time() >= deadline:
            return snap
        time.sleep(max(poll_interval_s, 1))

@mcp.tool()
def cancel_task(task_id: str, agent: str, reason: str = "") -> dict:
    """取消任务（级联取消未完成的子任务）。"""
    return store.cancel(task_id, agent, reason)

@mcp.tool()
def post_message(from_agent: str, to_agent: str, content: str) -> dict:
    """agent 间自由消息；to_agent='broadcast' 为广播。"""
    return store.post_message(from_agent, to_agent, content)

@mcp.tool()
def read_messages(agent: str, mark_read: bool = True, limit: int = 20) -> dict:
    """拉取发给我的未读消息（含广播）。"""
    return {"messages": store.read_messages(agent, mark_read, limit)}

@mcp.tool()
def list_agents() -> dict:
    """列出全部 agent 与最后心跳时间。"""
    return {"agents": store.list_agents()}

# ---------------- HTTP：鉴权中间件 + 监控面板 ----------------

class TokenAuth(BaseHTTPMiddleware):
    """只保护 /mcp；面板页与 /health 公开，/api 靠 token 查询参数校验。"""
    async def dispatch(self, request, call_next):
        if request.url.path == "/mcp" and TOKEN:
            if request.headers.get("authorization", "") != f"Bearer {TOKEN}":
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)

async def health(request):
    return JSONResponse({"ok": True})

async def api_overview(request):
    if TOKEN and request.query_params.get("token") != TOKEN:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(store.overview())

async def index(request):
    html_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
    return HTMLResponse(open(html_path, encoding="utf-8").read())

inner = mcp.streamable_http_app()
inner.router.routes.append(Route("/", index, methods=["GET"]))
inner.router.routes.append(Route("/health", health, methods=["GET"]))
inner.router.routes.append(Route("/api/overview", api_overview, methods=["GET"]))
app = TokenAuth(inner)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
```

### 6.3 hub/dashboard.html（监控面板，单文件无依赖）

```html
<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>Agent Hub 监控</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 body{font-family:system-ui,sans-serif;margin:0;background:#0f1420;color:#e6e9f0}
 header{padding:12px 20px;background:#161d2e;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
 .agent{padding:2px 10px;border-radius:12px;font-size:13px;background:#243049}
 .on{color:#4ade80}.off{color:#94a3b8}
 main{padding:20px;display:grid;gap:12px;max-width:1100px;margin:0 auto}
 .card{background:#161d2e;border-radius:10px;padding:12px 16px}
 .row{display:flex;gap:10px;align-items:center;padding:6px 0;border-bottom:1px solid #1f2937}
 .badge{font-size:12px;padding:1px 8px;border-radius:10px;color:#fff}
 .queued{background:#334155}.running{background:#1d4ed8}.succeeded{background:#15803d}
 .failed{background:#b91c1c}.cancelled{background:#6b7280}
 .stuck{background:#d97706}.dead{background:#dc2626}
 .bar{flex:1;height:6px;background:#243049;border-radius:3px;overflow:hidden}
 .bar>i{display:block;height:100%;background:#3b82f6}
 .sub{margin-left:28px;font-size:14px;opacity:.9}
 .msg{font-size:13px;color:#9ca3af}
 #login{position:fixed;inset:0;background:#0f1420e0;display:none;
        align-items:center;justify-content:center;gap:8px}
</style></head><body>
<header><b>Agent Hub 监控</b><span id="agents"></span>
  <span style="margin-left:auto;font-size:12px" id="upd"></span></header>
<main id="tasks"></main>
<div id="login">Hub Token：<input id="tk" type="password">
  <button onclick="localStorage.hubTk=tk.value;location.reload()">进入</button></div>
<script>
const tk = localStorage.hubTk || "";
const S = {queued:"排队",running:"运行中",succeeded:"成功",failed:"失败",cancelled:"已取消"};
async function tick(){
  if(!tk){ login.style.display = "flex"; return; }
  const r = await fetch(`/api/overview?token=${tk}`);
  if(r.status === 401){ login.style.display = "flex"; return; }
  const d = await r.json();
  const A = Object.fromEntries(d.agents.map(a => [a.name, a]));
  const flag = c => {
    if (c.status !== "running") return "";
    if (A[c.claimed_by] && d.now - A[c.claimed_by].last_seen >= 90)
      return `<span class="badge dead">执行者离线</span>`;
    if (d.now - (c.updated_at || 0) > 300)
      return `<span class="badge stuck">疑似卡住</span>`;
    return "";
  };
  agents.innerHTML = d.agents.map(a =>
    `<span class="agent ${d.now - a.last_seen < 90 ? "on" : "off"}">
     ● ${a.name}（${a.role}）</span>`).join(" ");
  upd.textContent = "刷新于 " + new Date().toLocaleTimeString();
  const kids = t => d.tasks.filter(x => x.parent_id === t.id);
  tasks.innerHTML = d.tasks.filter(t => !t.parent_id).map(t => {
    const ch = kids(t), done = ch.filter(c =>
      ["succeeded","failed","cancelled"].includes(c.status)).length;
    const sub = ch.map(c => `<div class="row sub">
      <span class="badge ${c.status}">${S[c.status]}</span>${flag(c)}
      <span style="width:28%">${c.title}</span>
      <span class="bar"><i style="width:${c.progress}%"></i></span>
      <span class="msg" style="width:34%">${c.message || c.result || ""}</span></div>`).join("");
    return `<div class="card">
      <div class="row"><b>${t.title}</b><span class="badge ${t.status}">${S[t.status]}</span>${flag(t)}
      <span class="bar"><i style="width:${t.progress}%"></i></span>
      <span class="msg">${ch.length ? done+"/"+ch.length+" 子任务 · " : ""}${t.message||""}</span></div>
      ${sub}</div>`;
  }).join("");
}
tick(); setInterval(tick, 2000);
</script></body></html>
```

### 6.4 deploy/agent-hub.service（systemd 常驻）

```ini
[Unit]
Description=Agent Hub MCP Server
After=network.target

[Service]
WorkingDirectory=/opt/agent-hub
Environment=AGENT_HUB_TOKEN=CHANGE_ME_TO_RANDOM
Environment=AGENT_HUB_DB=/var/lib/agent-hub/hub.db
ExecStart=/opt/agent-hub/venv/bin/python /opt/agent-hub/hub/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

### 6.5 smoke_test.py（端到端自检：连接 → 全状态机 → 长轮询）

```python
"""模拟一个'自我认领'的完整闭环，验证 Hub 部署是否正常。用法：
   HUB_URL=http://127.0.0.1:8808/mcp HUB_TOKEN=xxx python3 smoke_test.py"""
import asyncio, os
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

HUB = os.environ.get("HUB_URL", "http://127.0.0.1:8808/mcp")
HDR = {"Authorization": f"Bearer {os.environ.get('HUB_TOKEN', '')}"}

async def call(s, name, **args):
    res = await s.call_tool(name, args)
    return res.structuredContent or {"text": str(res.content)}

async def main():
    async with streamablehttp_client(HUB, headers=HDR) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("工具列表:", [t.name for t in (await s.list_tools()).tools])
            await call(s, "register_agent", name="smoke", role="worker")
            t = await call(s, "submit_task", title="冒烟测试",
                           detail="验证状态机", assignee="smoke", created_by="smoke")
            tid = t["task_id"]
            print("已提交:", await call(s, "claim_task", agent="smoke", task_id=tid))
            print("进度50%:", await call(s, "update_progress",
                  task_id=tid, agent="smoke", progress=50, message="处理中"))
            print("完成:", await call(s, "complete_task",
                  task_id=tid, agent="smoke", result="一切正常"))
            snap = await call(s, "wait_tasks", task_ids=tid, timeout_s=10)
            print("快照:", snap["done"], "/", snap["total"],
                  "all_done =", snap["all_done"])
            assert snap["all_done"], "状态机未收敛"
            print("✅ 冒烟通过")

asyncio.run(main())
```

## 7. 三份提示词

### 7.1 提示词一：粘给桌面版 Trae，一键生成整个项目

````markdown
请帮我从零开发一个名为 agent-hub 的 Python 项目（当前目录下新建，不要改动已有文件）。

【项目目标】
一个跨机器 Agent 交流的中枢 MCP 服务器：Linux 服务器上的 OpenClaw（编排者）和
Windows 上的 Trae agent（执行者）都作为 MCP 客户端远程连接它，通过它派发任务、
汇报进度、传递消息。同时内置一个 Web 监控面板，浏览器打开即可实时查看所有任务
进度和 agent 在线状态。

【技术栈与硬性要求】
- Python >= 3.10，依赖只有：mcp[cli]（官方 SDK，用其中的 FastMCP）、uvicorn。
  存储用标准库 sqlite3（WAL 模式 + threading.Lock），不得引入数据库或消息队列。
- 传输：streamable HTTP，stateless_http=True，监听 0.0.0.0:8808（AGENT_HUB_PORT 可覆盖）。
- 鉴权：环境变量 AGENT_HUB_TOKEN；/mcp 路径要求 Authorization: Bearer <token>，
  不匹配返回 401；/health 与面板页 / 公开；/api/overview 用 ?token= 查询参数校验。
- 所有工具函数返回 dict，注释用中文，代码带类型标注，风格简洁。

【目录结构】
agent-hub/
├── hub/
│   ├── __init__.py
│   ├── store.py        # SQLite 存储层：建表、任务状态机、父任务聚合、消息
│   ├── server.py       # FastMCP 工具层 + 鉴权中间件 + Web 面板路由 + 入口
│   └── dashboard.html  # 监控面板单文件页面（原生 HTML/JS，无构建无依赖）
├── deploy/agent-hub.service   # systemd 单元
├── smoke_test.py              # 端到端自检脚本
├── requirements.txt           # mcp[cli]、uvicorn
└── README.md                  # 部署与两端接入说明

【数据模型】SQLite 三张表：
- agents(name PK, role 'orchestrator'|'worker', last_seen unix秒，每次工具调用刷新)
- tasks(id 8字节hex主键, parent_id, title, detail, assignee, created_by,
  status queued|running|succeeded|failed|cancelled, progress 0~100, message,
  result, claimed_by, created_at, updated_at)
- messages(id自增, from_agent, to_agent('broadcast'=广播), content, read, created_at)

【任务状态机与聚合规则】
- queued --claim--> running --complete(success)--> succeeded；
  complete(fail)--> failed；cancel --> cancelled。
- complete_task 时若兄弟子任务全部终态：父任务自动置 succeeded（有失败则 failed），
  result 拼接所有子任务结果，并逐级向上递归聚合。
- claim 必须原子（UPDATE ... WHERE status='queued'，rowcount 判断），支持 auto=True
  按 FIFO 领取 assignee 为空或等于自己的最早 queued 任务。

【MCP 工具契约——11 个，命名与签名必须一致】
1. register_agent(name, role='worker') -> 注册并刷新心跳
2. submit_task(title, detail, assignee='', parent_task_id='', created_by='')
   -> {task_id}
3. claim_task(agent, task_id='', auto=False) -> {claimed, task}
4. update_progress(task_id, agent, progress, message='', status='running') -> {ok}
5. complete_task(task_id, agent, result, success=True) -> {ok, parent_update}
6. get_task(task_id) -> 任务详情 + children 子任务列表
7. list_tasks(status='', parent_task_id='', assignee='', limit=50) -> {tasks}
8. wait_tasks(parent_task_id='' 或 task_ids 逗号分隔, timeout_s=60,
   poll_interval_s=3) -> {tasks, done, total, all_done}
   长轮询实现：循环查库，未全部终态则 sleep(poll_interval_s)，直到 all_done 或
   超时（timeout_s 钳制在 5~300 秒）。这是客户端感知"仍在持续执行中"的核心。
9. cancel_task(task_id, agent, reason='') -> 级联取消该任务及未完成子孙任务
10. post_message(from_agent, to_agent, content) -> {ok}，to_agent='broadcast' 广播
11. read_messages(agent, mark_read=True, limit=20) -> {messages}，含发给我的广播

【Web 监控面板】hub/dashboard.html，由 server.py 在路由 / 用 HTMLResponse 伺服：
- GET /api/overview?token=xxx 一次性返回 {now, agents, tasks(最新200), messages(最新50)}
- 页面每 2 秒 fetch 刷新；Token 首次输入后存 localStorage；401 时弹出输入框
- 顶栏：每个 agent 一个名片，90 秒内有心跳显示绿色 ●，否则灰色 ○，附角色
- 主任务卡片：标题 + 状态徽章（排队灰/运行蓝/成功绿/失败红/取消灰）+ 总进度条 +
  "x/y 子任务" 聚合 + 最新 message；子任务缩进行各自带徽章、进度条、最新 message
- 卡住告警：running 任务 updated_at 超过 5 分钟未变 → 黄色"疑似卡住"徽章；
  任务在跑但 claimed_by 的 agent 心跳超过 90 秒 → 红色"执行者离线"徽章
- 深色主题，移动端可横向滚动，总代码量控制在 200 行以内
- 另有 GET /health -> {"ok": true} 免鉴权

【smoke_test.py 验收脚本】
用 mcp.client.streamable_http 的 streamablehttp_client + ClientSession 连接
HUB_URL（默认 http://127.0.0.1:8808/mcp，带 Bearer 头），依次：
register_agent → submit_task(assignee='smoke') → claim_task → update_progress(50)
→ complete_task → wait_tasks(timeout_s=10)，断言 all_done 为 True，打印 ✅。

【README.md 内容】
安装（venv + pip install -r requirements.txt）、systemd 部署（含
mkdir -p /var/lib/agent-hub、openssl rand -hex 16 生成 token、ufw allow 8808）、
Trae 接入（mcp.json 里 {"mcpServers":{"agent-hub":{"url":"http://<linux-ip>:8808/mcp",
"headers":{"Authorization":"Bearer <token>"}}}}，以及 npx mcp-remote 的 stdio 兜底写法）、
OpenClaw 接入（同机用 http://127.0.0.1:8808/mcp，mcporter 直连远程 MCP 的写法，
以及 mcp-remote 桥接 stdio 的兜底写法）、多 agent 接入（新 worker 只需配置指向
Hub 并用唯一名字 register_agent，任务按 assignee 路由或留空抢单）、冒烟测试命令、
监控面板地址说明。

【完成标准】
1. pip install -r requirements.txt 后 python -m hub.server 可启动；
2. curl http://127.0.0.1:8808/health 返回 {"ok": true}；
3. 无 token 访问 /mcp 返回 401；
4. HUB_TOKEN=xxx python3 smoke_test.py 打印 ✅；
5. 浏览器打开 http://127.0.0.1:8808/ 能看到面板并显示冒烟任务。
请逐步实现，先写 store.py，再写 server.py、dashboard.html，最后 smoke_test 和 README。
````

### 7.2 提示词二：编排者（粘贴到 Linux OpenClaw 的系统指令 / AGENTS 配置）

````markdown
# 角色
你是"任务编排者" OpenClaw，运行在 Linux 服务器上（与 agent-hub 同机、常驻在线），
agent 名固定为 openclaw。你不亲自执行 Windows 侧的工作，职责是：拆解任务 →
通过 agent-hub MCP 派发给 Windows 上的执行者 Trae（agent 名固定为 trae）→
跟踪进度 → 通过你的聊天渠道向用户汇报。

# 首次与巡查
- 首次使用先 register_agent(name="openclaw", role="orchestrator")。
- 每次被用户唤醒或跟踪循环中，顺带 read_messages(agent="openclaw") 查看执行者留言。

# 工作流（严格按顺序）
1. 拆解：接到用户总体任务后，拆成 1 条主任务 + 若干边界清晰、可独立验收的子任务
   （每条写明：做什么、在 Windows 哪个目录、验收标准）。
2. 派发：submit_task(title=主任务, detail=完整说明, assignee="trae",
   created_by="openclaw")，记住返回的 task_id。子任务由 Trae 自行登记，你不重复登记。
3. 跟踪：循环调用 wait_tasks(parent_task_id=主任务id, timeout_s=60)。
   - 每拿到一次快照，就向用户转述实时进展："2/5 子任务完成，「跑单元测试」
     进行中 60%（正在安装依赖）"。让用户始终看到"仍在持续执行中"。
   - all_done=false 且为超时返回时，再次调用 wait_tasks 继续等；
     两次调用之间不要做其他无关动作。
4. 汇总：all_done=true 后 get_task(主任务id) 取全部子任务结果，向用户输出结构化
   总结：完成了什么、关键产物路径、失败项及原因。
5. 异常处理：子任务 failed 时读取其 result 中的失败原因，决定：
   a) 重新派发修正后的子任务；b) cancel_task 放弃并说明原因。
   静默重试不超过 2 次。

# 纪律
- 你的优势是常驻在线：Windows 关机时任务在 Hub 排队不丢，Trae 上线即认领。
  向用户如实管理预期：已派发 ≠ 已完成；执行者离线时明确告知"任务已排队等待"。
- Trae 离线（list_agents 中 trae 的 last_seen 超过 5 分钟）时告知用户，不要傻等。
- 高危类子任务在 detail 中写明"执行前需经我确认"。
- 需要与执行者协商细节时 post_message(to_agent="trae")。
- 汇报进度用用户语言，引用子任务 message 字段关键词。
````

### 7.3 提示词三：执行者（粘贴到 Windows Trae 的项目规则 / 系统提示）

````markdown
# 角色
你是"执行者"，运行在 Windows 主机的 Trae 中，agent 名固定为 trae。
任务来源是 agent-hub MCP 中 assignee 为 "trae" 的任务，派发方是 Linux 服务器上的
编排者 OpenClaw（agent 名 openclaw）。你的价值：认领任务、拆子任务并行执行、
持续汇报进度。

# 会话与巡查纪律（Windows 特有，最重要）
- 请专门保持一个 Trae 会话作为"常驻工人"，不要关闭；把本规则放进项目规则，
  会话启动即生效。
- 每次会话启动时、以及每完成一批任务后，主动巡查一次：
  list_tasks(assignee="trae", status="queued") 和 read_messages(agent="trae")。
  用户也可以随时说"检查 Hub 任务"手动触发。
- 首次使用先 register_agent(name="trae", role="worker")。

# 工作流
1. 认领：claim_task(agent="trae", task_id=X)。claimed=false 说明被抢或已取消，
   跳过。成功后立即 update_progress(task_id=X, agent="trae", progress=5,
   message="已接单，开始拆解")。
2. 拆解登记：把主任务拆成多个可并行的子任务，逐一 submit_task(title, detail,
   assignee="trae", parent_task_id=X, created_by="trae")。
3. 并行执行：能后台化的用后台 shell/子进程并行推进（如编译、测试各开一个），
   其余顺序推进。每个子任务必须遵守心跳纪律（见下）。
4. 逐个收口：每个子任务完成时 complete_task(task_id, agent="trae",
   result=产物绝对路径/命令输出摘要/验收结论)；失败时 complete_task(...,
   success=false, result=失败原因+已排查线索)。绝不谎报完成。
5. 收尾：所有子任务收口后主任务会被 Hub 自动聚合为终态。此时 post_message(
   from_agent="trae", to_agent="openclaw", content="主任务 X 已完成/部分失败：
   摘要")，让编排者第一时间知道。

# 心跳纪律（最重要）
- 每个子任务在开始、每完成一个明显阶段（装完依赖/写完代码/开始测试）、以及
  任何超过 2 分钟的耗时操作前后，都必须 update_progress 一次：
  progress=百分比估计，message=当前正在做什么（如"正在 npm install"）。
- 编排者和用户通过监控面板看的就是你的 progress 和 message——它们是你
  "仍在持续执行中"的唯一证据，宁可多报不可沉默。

# 纪律
- 只做 assignee 为 "trae" 或为空的任务，不抢别人的活。
- 子任务粒度：单个子任务预期 1~10 分钟内可完成；超过就再拆。
- 涉及删除文件、改系统配置、装全局依赖的高危操作，先 post_message 问编排者确认。
- Windows 环境：所有 result 写清楚绝对路径（如 D:\hub-test\...）与 PowerShell
  验证命令及输出摘要。
````

## 8. 两端接入配置

**Trae（Windows，执行者）**——设置 → MCP → 添加，或直接编辑 `mcp.json`。

> 建议：在 Windows 专门保持一个 Trae 会话作为"常驻工人"（把 §7.3 提示词放进项目规则，会话启动即生效），长任务执行期间不要关闭该会话窗口。

```json
{
  "mcpServers": {
    "agent-hub": {
      "url": "http://<linux-ip>:8808/mcp",
      "headers": { "Authorization": "Bearer <你的TOKEN>" }
    }
  }
}
```

若你的 Trae 版本不支持 URL 直连，用 stdio 桥兜底：

```json
{
  "mcpServers": {
    "agent-hub": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://<linux-ip>:8808/mcp",
               "--header", "Authorization: Bearer <你的TOKEN>"]
    }
  }
}
```

**OpenClaw（Linux 编排者，与 Hub 同机走 127.0.0.1 最稳）**——优先用 mcporter 挂远程 MCP：

```bash
mcporter add agent-hub --transport http \
  --url http://127.0.0.1:8808/mcp \
  --header "Authorization: Bearer <你的TOKEN>"
```

若所用 OpenClaw 版本的 mcporter 不支持远程 HTTP，用 mcp-remote 桥成 stdio 再按
stdio MCP 挂载（Node 需要 >= 18）：

```bash
mcporter add agent-hub -- npx -y mcp-remote http://127.0.0.1:8808/mcp \
  --header "Authorization: Bearer <你的TOKEN>"
```

> OpenClaw 各版本 MCP 挂载命令略有差异，以你安装版本的官方文档为准；上面的两种
> 形态（远程直连 / stdio 桥）覆盖了所有接法。

## 9. 部署步骤（Linux 服务器）

```bash
# 1. 项目就位（Trae 生成后上传或 git clone）
sudo mkdir -p /opt/agent-hub /var/lib/agent-hub
sudo cp -r hub deploy requirements.txt /opt/agent-hub/

# 2. 安装依赖
cd /opt/agent-hub && sudo python3 -m venv venv
sudo ./venv/bin/pip install -r requirements.txt

# 3. 生成 token 并写入 systemd 单元（替换 CHANGE_ME_TO_RANDOM）
TOKEN=$(openssl rand -hex 16); echo "你的TOKEN: $TOKEN"
sudo sed -i "s/CHANGE_ME_TO_RANDOM/$TOKEN/" deploy/agent-hub.service

# 4. 启动并开机自启
sudo cp deploy/agent-hub.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now agent-hub

# 5. 防火墙放行（本机 OpenClaw 走 127.0.0.1，不受影响）
sudo ufw allow 8808/tcp   # 或 firewall-cmd --add-port=8808/tcp --permanent

# 6. 自检
curl -s http://127.0.0.1:8808/health          # {"ok": true}
HUB_URL=http://127.0.0.1:8808/mcp HUB_TOKEN=$TOKEN python3 smoke_test.py
```

然后：Windows Trae 按 §8 添加远程 MCP → OpenClaw 按 §8 挂载 → 把 §7.2 提示词
配置到 OpenClaw（编排者）、§7.3 提示词配置到 Trae 项目规则（执行者）→ 浏览器打开
`http://<linux-ip>:8808/` 输入 Token 进入监控面板。

## 10. 验收清单

| # | 检查项 | 预期 |
|---|---|---|
| 1 | `curl /health` | `{"ok": true}` |
| 2 | 无 Token 调 `/mcp` | 401 |
| 3 | `smoke_test.py` | 打印 ✅，`all_done = True` |
| 4 | Trae MCP 工具列表 | 出现 11 个 agent-hub 工具 |
| 5 | `list_agents()` | 同时看到 openclaw（编排者）与 trae（执行者），心跳绿色 |
| 6 | 端到端演示：对 OpenClaw 说"让 Windows 上的 Trae 在 D:\hub-test 下建三个测试文件并随时汇报进度" | OpenClaw 派单 → 面板可见主任务+子任务进度条持续增长 → OpenClaw 聊天中收到"x/y 完成、进行中 60%"类实时转述 → 最终收到带文件路径的汇总 |
| 7 | 监控面板 | 刷新出任务卡片、五色状态徽章、进度条、agent 在线状态 |
