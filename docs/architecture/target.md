# 目标架构与迁移路线

2026-10-09，Issue #13 第一步。现状与根因见 [assessment.md](assessment.md)。本文给出目标形态和逐步迁移路线，关键决策的取舍记录在 [adr/](adr/)。

**这是方案，尚待用户确认。** 第二步原型等 PR #7、#9、#10 合并后再开始，并且只做用户确认的那一步。

## 1. 设计原则

1. **一条规则一个归属。** 幂等回放、版本检查、history、候选校验、任务领取，这些规则各有一处实现，所有入口调用它。不复制再改。
2. **入口是薄适配器。** 网页（HTTP）、MCP、命令行只做三件事：解析输入、调用领域服务、把结果或错误转成各自的格式。
3. **按领域划分，不按技术环节划分。** 改「批次」的 issue 只碰 `inventory/batches/`；改「识别提供方」的 issue 只碰 `inventory/models/`。
4. **契约可被机器读取。** 请求、响应、错误码、任务状态有 schema，生成 OpenAPI；测试保证实现与契约一致。
5. **单用户单机的规模。** 不引入外部服务、不拆进程、不换数据库。所有提案都必须能用 SQLite 和 Python 标准库加现有依赖实现；引入新依赖要单独说明理由。
6. **行为不变地迁移。** 每一步都能单独合并，现有 HTTP 接口和前端不需要同步改动；数据库结构变化通过版本化迁移完成，先备份。

## 2. 目标形态

### 2.1 分层

```text
┌──────────── 入口（薄适配器） ────────────┐
│ web/      Flask 路由、登录、请求守卫        │
│ inventory_mcp.py  MCP 工具（HTTP 客户端）  │
│ manage.py 命令行                         │
└──────────────┬──────────────────────────┘
               │ 只调用 inventory.* 的公开函数
┌──────────────▼──────────────────────────┐
│ inventory/  领域服务层                    │
│  items/ locations/ photos/ batches/      │
│  recognition/ taxonomy.py                │
│  ── 共用内核 ──                           │
│  operations.py  写操作管线（幂等/版本/审计） │
│  errors.py      结构化错误                │
│  jobs/          任务队列与 worker         │
│  models/        模型调用抽象              │
│  db.py + migrations/  连接、事务、迁移     │
└─────────────────────────────────────────┘
```

依赖方向只能向下：入口 → 领域模块 → 内核。领域模块之间可以调用对方的公开函数（例如 `batches` 调 `items.insert_confirmed`），不能读对方的表。一个测试检查这条规则（见 ADR-0008）。

### 2.2 目录

```text
app.py                      # 保留：入口脚本，调用 web.create_app，start.command 不变
manage.py                   # 保留：命令行，调用 inventory.*
inventory_mcp.py            # PR #7：MCP 进程，HTTP 客户端
web/
  __init__.py               # create_app：配置、口令、守卫、安全头、注册蓝图、启动 jobs
  errors.py                 # DomainError → JSON
  routes/items.py locations.py photos.py batches.py recognition.py jobs.py meta.py
inventory/
  AGENTS.md                 # 层次规则、写操作约定、怎么加一个操作
  context.py                # Context：连接、actor、时钟、模型、任务通知
  errors.py                 # DomainError 与错误码表
  operations.py             # write_operation：回执、版本、history、actor
  db.py                     # connect()、immediate()、migrate()
  migrations/0001_baseline.sql 0002_*.sql …
  jobs/runner.py            # 统一领取、执行、重试、恢复、唤醒
  models/vision.py          # VisionModel 协议、调用记录、JSON 解析
  models/anthropic.py omlx.py fake.py
  taxonomy.py               # 现 categories.py
  items/       service.py schema.py
  locations/   service.py schema.py
  photos/      service.py preview.py jobs.py
  recognition/ service.py prompt.py jobs.py
  batches/     service.py candidates.py grouping.py prompt.py jobs.py schema.py
  <每个领域目录>/AGENTS.md   # 该领域的不变量和常见改法，十几行
docs/api/openapi.json       # 由 schema 生成并提交；测试检查是否最新
docs/validation/            # 每个 issue 一个验证记录文件
tests/
  conftest.py               # 共享 fixture、网络护栏、假模型
  inventory/<领域>/test_*.py # 不经 HTTP 的服务层测试
  web/test_*.py             # HTTP 适配器测试
  contract/test_openapi.py  # 路由与契约一致
  browser/                  # Playwright，共享等待辅助函数
```

### 2.3 一个写操作的样子

```python
# inventory/items/service.py
@operation('item.update', versioned=True)
def update_item(ctx: Context, cmd: UpdateItem) -> Item:
    before = _load(ctx, cmd.id)                    # 不存在 → DomainError('not_found')
    ctx.expect_version(before, cmd.version)        # 不符 → DomainError('version_conflict')
    fields = validate_fields(ctx, cmd)             # 不合法 → DomainError('invalid', field=…)
    after = _write(ctx, cmd.id, fields)
    ctx.record_history(cmd.id, before, after, cmd.reason)   # actor 由 ctx 提供
    return after
```

`@operation` 负责：在 `BEGIN IMMEDIATE` 中执行；先查 `operations` 回执，命中则返回当时的结果并标记 `replayed: true`；同一编号不同内容返回 `operation_reused`；成功后写回执。服务函数里不再出现回执或事务代码。

HTTP 路由只剩：

```python
@bp.put('/api/items/<item_id>')
def update(item_id):
    return run(items.update_item, UpdateItem.from_http(item_id, body()))
```

MCP 工具调用同一个 HTTP 端点；`manage.py` 在进程内直接调用 `items.update_item(ctx, cmd)`，`ctx.actor = 'cli'`。

### 2.4 对外契约

- **错误**：`{"error": "中文说明", "code": "version_conflict", "retry": "refresh", "details": {...}}`。`error` 字段保持现有含义，前端不用改；`code` 和 `retry` 给程序用。见 ADR-0003。
- **写操作回执**：所有非幂等的写操作接受 `operation_id`；重放返回 `replayed: true`。`GET /api/operations/<id>` 查询回执（由 PR #7 的 `/api/agent/operations/<id>` 收编）。
- **任务**：触发后台任务的写操作在响应里带 `job: {kind, id, status}`；`GET /api/jobs/<kind>/<id>` 统一查询，状态词表统一。见 ADR-0004。
- **审计**：history 增加 `actor` 列（`web`、`mcp`、`cli`、`worker`），原因字段只放人写的原因。撤销规则根据 `actor` 判断，不再解析 `[agent]` 前缀。见 ADR-0002。
- **能力发现**：`GET /api/openapi.json`，与 `docs/api/openapi.json` 同源。MCP 工具的输入 schema 从同一来源生成或由测试比对。见 ADR-0007。

## 3. 决策索引

| ADR | 决策 | 开发层收益 | 操作层收益 |
| --- | --- | --- | --- |
| [0001](adr/0001-domain-service-layer.md) | 领域服务层，网页 / MCP / 命令行共用 | 规则只改一处；新入口不再复制 | 三个入口行为一致 |
| [0002](adr/0002-write-operation-pipeline.md) | 统一写操作管线：回执、版本、history、actor、撤销 | 新写操作不需要重写事务样板 | 所有写入幂等、可审计、可撤销，重放可识别 |
| [0003](adr/0003-structured-errors.md) | 结构化错误码与重试提示 | 测试断言错误码而不是中文串 | Agent 能判断重试、刷新还是放弃 |
| [0004](adr/0004-unified-job-runner.md) | 统一任务机制与状态查询 | 新任务类型只写处理函数 | 一个端点查所有长任务 |
| [0005](adr/0005-versioned-migrations.md) | 版本化迁移 | 结构改动集中，冲突可检测 | 备份可知版本；打开数据库不再有副作用 |
| [0006](adr/0006-vision-model-abstraction.md) | 模型调用抽象（云端 / 本机 / 假模型） | 换提供方只改一个文件；一种测试替身 | 错误码区分配置缺失、超时、输出无效 |
| [0007](adr/0007-api-contract-openapi.md) | 以 schema 生成 OpenAPI 契约 | 前端多分支有稳定基线；字段改动可被测试发现 | 能力可发现，MCP 工具 schema 同源 |
| [0008](adr/0008-modules-by-domain.md) | 按领域拆分模块、就近写约定、依赖规则测试、追加型文档拆分 | 一个 issue 改一两个目录；冲突热点减少 | — |
| [0009](adr/0009-test-structure.md) | 测试分层与影响面映射 | 测试能按目录单独跑，知道改动影响哪里 | 契约测试保证对外行为 |
| [0010](adr/0010-explicitly-not-doing.md) | 明确不做的方案 | 不为不存在的规模付出复杂度 | — |

## 4. 迁移路线

### 4.1 约束

- PR #7、#9、#10 正在修改 `app.py`、`batches.py`、`recognition.py`。**在它们合并前，不动这三个文件。**
- 每一步一个 PR，行为不变（或只增加字段），全量 `pytest` 和 `node --test` 通过，`git merge-tree` 与最新 `main` 干净合并。
- 触碰热点文件的步骤，派发时在 `docs/agents/orchestration.md` 的规则下与其他 issue 排先后；每一步都尽量缩短占用热点文件的时间：**先建新模块并让旧位置转发，再分别迁移调用方**。
- 每一步结束后，旧的导入路径保留一个转发（例如 `app.transaction_item` 仍可导入），直到所有调用方迁完再删，避免打断正在进行的分支。

### 4.2 步骤

下表的「热点」指该步需要修改 `app.py`、`batches.py`、`recognition.py` 或 `static/` 中的哪些。

| 步 | 内容 | 前置 | 热点 | 收益 | 成本 | 风险与对策 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | 本文档与 ADR（本 PR） | — | 无 | 统一方向 | 阅读成本 | 方案与实际脱节 → 每步开始前复核对应 ADR |
| 1 | **追加型文档拆分与就近约定**：`docs/validation/` 每个 issue 一个文件，旧 `validation.md` 冻结并在开头注明；根 `AGENTS.md` 链接到 `inventory/AGENTS.md` 的占位说明；`orchestration.md` 增加「新验证记录写新文件」规则 | 无，可立即做 | 无 | 消除最高频的文本冲突（近一月 8 次改动、3 次冲突） | 很小 | 进行中的 PR 仍追加旧文件 → 旧文件只冻结开头，不影响它们在文末追加 |
| 2 | **测试基础设施**：`tests/conftest.py` 收拢 `app`、`client`、`location`、`photo` fixture 和假模型；`tests/browser/` 抽等待辅助函数；保持现有测试文件不动 | PR #10 合并（它新增 conftest） | 无 | 新测试文件可复用 fixture；浏览器脚本冲突减少 | 小 | fixture 名与现有文件内定义重名 → 先移入 conftest，文件内删除，测试数不变 |
| 3 | **内核骨架**：新建 `inventory/errors.py`、`inventory/db.py`（连接与 `immediate()`）、`inventory/operations.py`（回执、`replayed`、history、actor 写入接口），以及 `inventory/AGENTS.md`。把 `transaction_item`、`item_dict`、`identifier`、`text`、`now` 移到 `inventory/items/` 和内核，`app.py` 留转发导入 | #7、#9、#10 合并 | `app.py`（只删改十几行，换成导入） | 后续所有步骤有落脚点；共享规则有稳定的关键字参数接口 | 小 | 签名变化打断别人 → 旧名转发；`transaction_item` 保持原签名并新增关键字参数。**推荐作为第二步原型** |
| 4 | **统一回执**：`batches.save` 的入库、PR #7 `agent_api.py` 的三处回执、`create_location` 改用 `operations.py`；候选入库抽成 `batches.commit_candidates`，网页和 agent 端点共用；`replayed: true` 加到所有回执重放响应 | 3 | `batches.py`（入库段）、`app.py`（位置段） | 消除已发生的「候选编号已使用」分叉；重放可识别 | 中 | 回执 `kind` 已有存量数据（create、edit）→ 不改既有 kind 值，只新增 |
| 5 | **版本化迁移**：`inventory/migrations/0001_baseline.sql` 等价于现有全部 `CREATE TABLE IF NOT EXISTS` 与 `ALTER`；启动时按 `PRAGMA user_version` 执行；迁移前自动备份；任务恢复（running→queued）移到 jobs 启动；`manage.py migrate --dry-run` | 3；派发时与其他改表 issue 排序 | 四个 `install()` 的建表段 | 打开数据库不再有副作用；`manage.py` 不用绕开 `create_app` | 中 | 真实库存首次升级 → baseline 对已有库只写 `user_version`，不改表；先在 worktree 快照上验证，再按 orchestration 规则备份后在主 checkout 运行 |
| 6 | **结构化错误**：`DomainError(code, message, retry, details)`；`web/errors.py` 输出兼容格式；`abort(…)` 逐模块替换；500 也返回 JSON | 3 | 三个热点文件中的 `abort` 调用，可按文件分 PR | Agent 能判断重试；测试断言错误码 | 中（替换面广，但机械） | 改错中文串 → 测试同时断言 `error` 原文不变 |
| 7 | **模型调用抽象**：`inventory/models/` 定义 `VisionModel`，PR #10 的 Anthropic 实现和 oMLX 实现各一个文件，`fake.py` 取代四个注入点；提示词移到 `recognition/prompt.py`、`batches/prompt.py`；`record_model_output` 统一；失败文案按错误码由前端选择 | 3、6 | `recognition.py`、`batches.py` 提示词与调用段 | 换提供方或改提示词不再互相冲突 | 中 | 提示词意外改动 → 测试锁定提示词全文快照 |
| 8 | **统一任务机制**：`jobs/runner.py` 提供领取、标记、重试策略、启动恢复、唤醒和依赖（等预览）；四种任务改为注册处理函数；保留各自的表；新增 `GET /api/jobs/<kind>/<id>` | 5、7 | 三个文件的 worker 段 | 新任务只写处理函数；agent 统一查询；修复 PR #7 未唤醒问题 | 中高 | 线程调度改变导致时序问题 → 两条通道（预览、模型）各一个线程，与现状相同；测试继续用 `run_one` 驱动 |
| 9 | **按领域拆路由与服务**：`app.py` → `web/routes/*`；`batches.py` 拆为 `inventory/batches/{service,candidates,grouping,jobs}.py` 和 `web/routes/batches.py`；`recognition.py` 同理 | 4–8 | 三个热点文件，按领域分 PR | 一个 issue 只改一两个目录；热点消失 | 中 | 一次搬太多 → 每个领域一个 PR，先搬后改，搬迁 PR 不改逻辑 |
| 10 | **API 契约**：用 pydantic（MCP SDK 已依赖）为请求和响应建模；生成 `docs/api/openapi.json` 并提供 `/api/openapi.json`；契约测试检查每个路由都在契约中、响应符合 schema、提交的文件是最新的；`docs/requirements.md` 第 9 节改为引用契约 | 9（也可在 9 之前对已拆出的领域先做） | 无（路由已拆出） | 前端多分支有可校验基线；MCP 工具 schema 同源 | 中 | schema 与现有宽松输入不一致 → 先以「描述现状」为目标，不在这一步收紧校验 |
| 11 | **MCP 收编**：PR #7 的 `/api/agent/*` 合并到普通端点（actor 来自请求头），`inventory_mcp.py` 的工具 schema 与契约比对 | 4、10 | 无 | 只剩一套写入端点 | 小 | MCP 客户端兼容 → 旧端点保留一个版本作为转发 |
| 12 | **前端 API 客户端**：`static/api.js` 按契约封装请求与错误码，可选从 OpenAPI 生成类型注释 | 10；与前端重做时间协调（需用户决定） | `static/` | 前端分支共用同一客户端 | 小 | 与前端重做冲突 → 由用户决定在重做前还是重做中引入 |

**可以立即开始**：第 1 步（不碰代码）。

**等 #7、#9、#10 合并后**：第 2、3 步。第 3 步改动最小、对后续所有步骤是前置，建议作为 Issue #13 第二步的重构原型。

**第 4、5 步之后**，操作层的主要缺口（回执重放、审计主体、错误码）就已补上；第 9 步之后，开发层的热点问题基本消失。第 10–12 步依赖前端重做的节奏，由用户决定。

### 4.3 迁移期间的约定

这些约定从第 3 步起写进 `inventory/AGENTS.md`，并在 `docs/agents/orchestration.md` 的派发说明中引用：

- 新增写操作一律走 `operations.py`，不再手写 `BEGIN IMMEDIATE` + `operations` 查询。
- 新增表或列一律写迁移文件，不在 `install()` 里 `ALTER`。
- 新增错误一律用错误码，不新增裸 `abort(409, …)`。
- 已迁到 `inventory/` 的规则，旧文件里只保留转发；评审时发现复制即为「必须修改」。

## 5. 风险总览

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 迁移与功能开发争用热点文件 | 并行度暂时下降 | 每步占用热点时间短；先建新模块再迁调用方；按 orchestration 规则排序 |
| 真实库存升级出错 | 数据损坏 | 迁移前自动备份；baseline 对已有库不改表；先在 worktree 快照验证 |
| 半迁移状态持续太久 | 新旧两套并存，Agent 不知道用哪套 | `AGENTS.md` 写明当前状态和「新代码用哪一套」；每步结束删掉已无调用方的旧实现 |
| 重构引入行为变化 | 回归 | 每步「行为不变」，测试数不减；搬迁 PR 与逻辑修改 PR 分开 |
| 过度设计 | 维护成本高于收益 | ADR-0010 列出不做的方案；每步单独评估是否值得 |
