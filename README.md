# DuoQueue 开黑助手

用一句话找陪玩、查自己的订单与消费，或查询平台统计。FastAPI 负责鉴权和 SSE，LangGraph 负责分类、业务决策、工具执行与结果回传，Vue 显示执行进度和结构化卡片。

## 在 Windows 上运行

使用 Python 3.12 和 Node.js 22.12+。在项目根目录运行以下命令，默认将演示数据写入 `data/duoqueue.db`。首次启动会创建表和演示账号。若端口 8000 已由本项目的 Compose 服务占用，可直接运行前端，或先停止 Compose。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
~~~

另开一个 PowerShell 窗口启动前端。

~~~powershell
Set-Location web
npm.cmd ci
npm.cmd run dev
~~~

打开 [聊天演示页](http://127.0.0.1:5173/) 或 [接口文档](http://127.0.0.1:8000/docs)。页面自动登录所选的本地演示身份。手动测试时账号为 `player`、`rival` 或 `admin`，演示密码为 `duoqueue-demo`。这些凭证仅适合本机演示。

- **本地规则**。未提供 Key 时，路由与工具选择使用本地解析器，查询仍访问实际数据库。用 `GET /api/health` 检查当前模式。
- **DeepSeek V4 Flash**。仅在需要真实请求时，在根目录的本地 `.env` 配置 `DEEPSEEK_API_KEY`，重启后端或重新创建 API 容器。真实模式会把用户消息、业务提示词及该次查询的工具结果传给模型服务，可能产生费用。只使用演示数据。不要把密钥放到聊天、前端或仓库中。
- **模型异常**。路由调用失败时回到规则模式。业务节点调用失败、输出无法验证或超出工具预算时，优先使用已有工具结果，否则走同一业务的规则查询或要求补充信息。数据库故障时返回通用错误。

### MySQL 8.4 部署

启动 Docker Desktop，在项目根目录运行以下命令。Vue 仍使用上面的启动方式。

~~~powershell
docker compose up -d --build --wait
Invoke-RestMethod http://127.0.0.1:8000/api/health
~~~

如果直连 Docker Hub 不可用，可用以下镜像来源启动。

~~~powershell
$env:MYSQL_IMAGE = 'public.ecr.aws/docker/library/mysql:8.4'
$env:PYTHON_IMAGE = 'docker.m.daocloud.io/library/python:3.12-slim-bookworm'
docker compose up -d --build --wait
~~~

初始化服务创建表、聚合视图和只读账号。业务账号获得用户、陪玩和订单表的查询权限，统计账号只可查询聚合视图 `daily_order_metrics`。API 绑定回环地址，MySQL 仅在容器网络内开放。`docker compose down` 保留数据卷。订单日期相对首次导入时的 UTC 日期生成，统计结果随查询日期变化。

## 面试演示路线

| 身份 | 示例输入 | 预期行为 |
| --- | --- | --- |
| 玩家 | 推荐 50 元以内的无畏契约陪玩 | 按游戏与每小时上限筛选，按评分取前三 |
| 玩家 | 小满的段位是什么 | 查单人资料，展示段位、价格、评分和风格 |
| 玩家 | 查询我的订单 DQ-1001 | 查本人订单。DQ-2001 和 DQ-9999 都得到相同的未找到提示 |
| 玩家 | 我的历史消费 | 统计本人的已完成笔数和金额。可提供近 7 天或 30 天 |
| 运营管理员 | 近 7 天订单量和已完成订单金额 | 同一统计请求调用两个工具，合并为一张卡。玩家发同样的问题会被拒绝 |
| 任意 | 帮我查 DQ-1001，顺便推荐陪玩 | 要求拆分任务，不执行查询 |

每条消息单独处理。缺少信息时请在下一条消息中重述完整需求。无 Key 模式对表达方式和昵称范围有要求，支持的游戏包括无畏契约、英雄联盟、Apex 英雄和王者荣耀。

## Agent 怎么工作

~~~mermaid
flowchart TD
    UI[Vue 3 + TypeScript] -->|POST + JWT| API[FastAPI]
    API --> R[Router 分类]
    R --> P[推荐 Agent]
    R --> O[订单 Agent]
    R --> A[运营 Agent]
    R --> H[澄清或使用引导]
    P --> T[白名单校验和工具执行]
    O --> T
    A --> T
    T --> DB[(SQLite 或 MySQL)]
    DB --> F[结果回传给原 Agent]
    F -->|还需数据且未达上限| T
    F -->|完成| S[核对答复与数据卡片]
    H --> S
    S -->|SSE| UI
~~~

[LangGraph 编排](app/graph.py)为三个业务节点复用同一决策循环，每个节点有独立的 System Prompt、允许使用的工具和本次请求内的消息历史。Router 只输出分类，无法调用业务工具。单轮只选择一个业务 Agent。系统没有跨 Agent 任务规划、长期记忆或 RAG。

| 节点 | 独立工具白名单 | 约束 |
| --- | --- | --- |
| 推荐 | `search_companions`、`companion_detail` | 搜索要求游戏与预算，详情按昵称精确匹配 |
| 订单 | `order_detail`、`spending_history` | 服务端强制注入本人 ID，消费只计已完成订单 |
| 运营 | `order_count`、`completed_amount` | 管理员限定，含今天的近 7 或 30 个 UTC 日，可按游戏过滤 |

1. [模型适配器](app/intent.py)使用 OpenAI Python SDK 的 Chat Completions 接口。分类用 JSON 模式，业务决策用 Function Calling。执行前逐项校验工具名与 Pydantic 参数，拒绝额外字段。每次模型调用最多 8 秒，SDK 自动重试关闭。
2. [工具层](app/tools.py)用 SQLAlchemy 绑定查询参数。JWT 由 PyJWT 校验，角色由数据库读取，密码使用 Argon2。运营统计按一次业务请求限流，每个管理员每分钟 10 次，两个同范围指标共用一次配额。演示限流器仅覆盖单进程。
3. 工具结果通过配对的 `tool_call_id` 回传。模型可继续选工具，也可从本次查询生成的候选表述中选择最终答复。后端核对正文与候选表述，卡片直接使用查询结果。每条消息最多执行 3 次工具，批量调用逐个计数，包含降级补查。
4. [流式传输](app/stream.py)用容量 16 的异步队列，空闲 15 秒发心跳，工作流总超时 45 秒。客户端停止生成时，Fetch 的 AbortController 断开连接，后端取消工作流。进度实时发送，业务文字在校验后分段发送，未展示原始模型推理。

登录用 `POST /api/auth/login`，请求体为用户名和密码。聊天用 `POST /api/chat/stream`，在 `Authorization` 中传入 Bearer JWT，请求体示例为 `{"message":"小满的资料"}`。事件依次包含 `meta`、若干 `status`、业务文本 `delta` 与卡片 `result`，最后发 `done`。故障使用 `error`。正常界面仅显示阶段和工具名，工具参数追踪仅在隔离评测服务开启。

## 路由 Prompt 版本

编辑 [prompts.json](app/prompts.json) 中的 `active`。V1 为基础分类，V2 增加边界规则，V3 增加 few-shot 示例。开发集真实模型对照选定 V3，已在配置中启用。三个业务提示词和共用回复协议单独配置。后端会在下一次路由请求检查内容，热更新校验失败时沿用进程内上个有效版本。Compose 挂载同一配置文件，单机也可通过 `PROMPT_FILE` 使用外部配置。

## 离线功能测试

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check app scripts tests
Set-Location web
npm.cmd run build
$env:DUOQUEUE_BROWSER = 'msedge'
npm.cmd run test:e2e
~~~

后端测试用内存 SQLite 与模拟 HTTP 传输。Playwright 自动启动独立测试服务，端口为 8179 和 5178，禁用模型并跳过根目录环境文件。没有 Edge 时，可用 Playwright 安装 Chromium 并省略浏览器选择。功能测试和样本评测各自独立。

## 分层评测协议

[开发集](eval/dev.jsonl)与[独立测试集](eval/test.jsonl)固定分开。每行含编号、分层、角色、问题、目标路由、预期工具及参数、预期结果类型。样本为手写中文场景，未采集真实流量。

| 分层 | 总数 | 开发集 | 测试集 |
| --- | ---: | ---: | ---: |
| 推荐、订单、运营各自 | 各 20 | 各 14 | 各 6 |
| 模糊、相似、多意图、无关各自 | 各 10 | 各 7 | 各 3 |
| 合计 | 100 | 70 | 30 |

[评测脚本](scripts/evaluate.py)单独启动临时回环 HTTP 服务，使用新建的内存 SQLite、串行请求和独立限流额度。运行命令如下，真实调用会消耗 API 余额。日常启动应用和运行测试均不会自动发起样本评测。

~~~powershell
.\.venv\Scripts\python.exe -m scripts.evaluate --mode rules --split dev
.\.venv\Scripts\python.exe -m scripts.evaluate --mode mock --split dev
.\.venv\Scripts\python.exe -m scripts.evaluate --mode outage --split dev
.\.venv\Scripts\python.exe -m scripts.evaluate --mode deepseek --split dev --version all
~~~

- **版本比较**。真实开发集对照固定 DeepSeek V4 Flash、温度 0、关闭思考模式、最多 384 tokens、单次调用超时 8 秒。选型依次比较分类准确率、未降级路径成功率、较低降级率、较早版本。
- **最终验收**。冻结配置后，仅对选定版本执行 `.\.venv\Scripts\python.exe -m scripts.evaluate --mode deepseek --split test`，沿用同一输出目录。脚本读取开发集选型记录并核对提示词摘要。规则或模拟基线可使用对应模式及 `--split test`。不要根据独立测试集调整提示词。
- **计分**。原始分类与实际分发分别记录。工具选择比较实际执行的完整工具集合与次数，包含应当零调用的场景。参数正确率按预期有工具调用的样本计算，缺失工具也计错。端到端成功要求路由、工具、参数、结果类型、关键卡片字段、业务答复与结束事件均符合预期。降级率按发生过降级的请求计数。
- **延迟与来源**。从发起 HTTP 请求计时，首段回复取第一个 `delta`，完整耗时取 `done`，分别汇总 P50/P95。报告包含样本与提示词摘要、逐条判定、全量统计和执行路径分组。模拟模式以本地规则驱动 SDK 的模拟响应，故障模式模拟 HTTP 503。

### DeepSeek 真实模型实测

2026-12-17 在 Windows 本机用实际 DeepSeek V4 Flash 顺序跑完 V1/V2/V3 的 70 条开发集对照，再以选中版本 V3 对独立测试集运行。两组使用新建的内存 SQLite、温度 0、关闭思考模式、最多 384 tokens、单次模型调用 8 秒超时。逐条报告记录样本和提示词 SHA-256、分类、工具判定与执行路径。

| 集合与版本 | 原始分类准确率 | 实际分发正确 | 工具选择正确 | 参数正确 | 端到端成功 | 降级 | 首段业务回复 P50 / P95（ms） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 开发集 V1 | 65/69（94.20%） | 69/70（98.57%） | 67/70（95.71%） | 34/37（91.89%） | 66/70（94.29%） | 6/70（8.57%） | 971 / 2,346 |
| 开发集 V2 | 65/69（94.20%） | 69/70（98.57%） | 67/70（95.71%） | 34/37（91.89%） | 66/70（94.29%） | 6/70（8.57%） | 1,010 / 2,456 |
| 开发集 V3 | 66/70（94.29%） | 68/70（97.14%） | 68/70（97.14%） | 35/37（94.59%） | 67/70（95.71%） | 6/70（8.57%） | 1,113 / 2,948 |
| **独立测试集 V3** | **30/30（100%）** | **30/30（100%）** | **30/30（100%）** | **21/21（100%）** | **30/30（100%）** | **4/30（13.33%）** | **1,245 / 7,802** |

结果文件包括 [V1 开发集](reports/final/deepseek-v1-dev.json)、[V2 开发集](reports/final/deepseek-v2-dev.json)、[V3 开发集](reports/final/deepseek-v3-dev.json)、[V3 独立测试集](reports/final/deepseek-v3-test.json)及[选型记录](reports/final/selection.json)。独立测试完整响应 P50/P95 为 1,246 / 7,802 ms。只看原生 DeepSeek 路径时，首段回复 P50/P95 为 1,261 / 2,653 ms。4 条请求经规则降级后成功，因此整体成功率包含降级结果。

**开发集对照**。V3 比 V1、V2 各多 1 条端到端成功，工具与参数正确各多 1 条，原始分类多 1 条。实际分发正确少 1 条。V3 的剩余原始分类错误编号可在选型报告中查看。测试集结果没有用于迭代提示词。

**解读边界**。样本是项目自制功能用例，不能代表真实流量。30/30 表示该批独立样本全数通过，不代表一般输入的准确率。4/30 请求触发降级，整体 P95 包含接近 8 秒的模型超时回退。需要更多外部样本才能估计真实准确率、延迟和错误分布。

### 可据实用于简历的描述

- 基于 FastAPI、LangGraph 与 DeepSeek Function Calling 构建陪玩助手，拆分推荐、订单和运营三个 Agent，配置六个工具及参数校验、服务端身份权限和最多三次调用，实现结果回传、SSE、断连取消与模型降级。
- 建立 100 条中文样本的固定分层评测，对 70 条开发样本实测比较三版路由提示词，并在冻结配置后完成 30 条独立样本 30/30 端到端任务。该结果基于自制功能样本，包含 4 条规则降级成功的请求。
