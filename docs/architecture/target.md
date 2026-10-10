# 目标架构与迁移路线

> 2026-10-10 #64：版本化迁移 runner 已实现，完整已有 v0 库 baseline 只登记版本；缺表、缺列或仍含已下线项目表的旧库正常启动零改动报错，显式 `manage.py migrate --legacy` 先备份再统一升级。应用初始化保留系统位置等数据恢复，建表与补列集中到迁移文件；原 remove-projects 维护命令保留，启动不再自动删项目表。通用 MoveStock、stock_item_events 和 stock_transfers 仍在物品域。见 [结构迁移约定](../../inventory/AGENTS.md#结构迁移)。

2026-10-09，Issue #13 第一步。现状与根因见 [assessment.md](assessment.md)。本文给出目标形态和逐步迁移路线，关键决策的取舍记录在 [adr/](adr/)。

**这是方案，尚待用户确认。** 第二步原型等 PR #7、#9、#10 合并后再开始，并且只做用户确认的那一步。

## 1. 设计原则

1. **一条规则一个归属。** 幂等与操作回执、版本检查、history、候选校验、任务领取，这些规则各有一处实现，所有入口调用它。不复制再改。
2. **入口是薄适配器。** 网页（HTTP）、MCP、命令行只做三件事：解析输入、调用领域服务、把结果或错误转成各自的格式。
3. **按领域划分，不按技术环节划分。** 改「批次」的 issue 只碰 `inventory/batches/`；改「识别提供方」的 issue 只碰 `inventory/models/`。
4. **契约可被机器读取。** 请求、响应、错误码、任务状态有 schema，生成 OpenAPI；测试保证实现与契约一致。
5. **单用户单机的规模。** 不引入外部服务、不拆进程、不换数据库。所有提案都必须能用 SQLite 和 Python 标准库加现有依赖实现；引入新依赖要单独说明理由。
6. **接口窄、实现深。** 每个模块向调用方隐藏尽可能多的复杂度：事务、回执、唤醒时机、提供方细节、安全检查都在模块内部完成，调用方不需要记住「调用前后必须做什么」。MCP 工具和 HTTP 端点同样是模块接口，越少越深越不容易被误用。见 ADR-0011 和第 2.5 节。
7. **行为不变地迁移。** 每一步都能单独合并，现有 HTTP 接口和前端不需要同步改动；数据库结构变化通过版本化迁移完成，先备份。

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
- **写操作回执**：所有非幂等的写操作接受 `operation_id`（幂等键，客户端生成）；同一编号再次提交时返回首次执行的回执，并标记 `replayed: true`。`GET /api/operations/<id>` 查询回执（由 PR #7 的 `/api/agent/operations/<id>` 收编）。
- **任务**：触发后台任务的写操作在响应里带 `job: {kind, id, status}`；`GET /api/jobs/<kind>/<id>` 统一查询，状态词表统一。见 ADR-0004。
- **审计**：history 增加 `actor` 列（`web`、`mcp`、`cli`、`worker`），原因字段只放人写的原因。撤销规则根据 `actor` 判断，不再解析 `[agent]` 前缀。见 ADR-0002。
- **能力发现**：`GET /api/openapi.json`，与 `docs/api/openapi.json` 同源。MCP 工具的输入 schema 从同一来源生成或由测试比对。见 ADR-0007。

### 2.5 核心模块的窄接口

按 ADR-0011（深模块）的标准，每个核心模块只暴露下表「接口」列的东西，「隐藏」列的内容不出现在调用方代码里，也不写进调用方必须遵守的规则。「现状的泄漏」列说明今天调用方必须知道、而迁移后不再需要知道的东西，案例详见 [assessment.md](assessment.md) 第 13 节。

| 模块 | 接口（调用方只需知道这些） | 隐藏（调用方不需要知道） | 现状的泄漏 |
| --- | --- | --- | --- |
| `operations.py` 写操作管线 | `apply(ctx, command) -> Result`；或等价的 `@operation(kind, versioned=)` 装饰器。`Result` 带 `value`、`replayed`、`job` | `BEGIN IMMEDIATE` 与回滚；回执查询、比较、写入；哈希只取命令声明的字段；版本检查与 `version_conflict` 的 `details.current`；history 与 `actor`、`operation_id`；提交后再唤醒任务；旧回执 kind 与旧哈希兼容 | 六处调用方各自按「开事务 → 查回执 → 写入 → 写 history → 写回执」的顺序手写，`agent_api.py` 四处、`batches.save` 一处、`transaction_item` 一处；HTTP 层用 `g.operation_replayed` 得知「本次返回的是已有回执」 |
| `jobs/` 任务队列 | `enqueue(ctx, kind, ref) -> JobRef`；`status(kind, id) -> JobStatus`；测试用 `run_one(kind=None)` | 领取（含「等预览就绪」这类前置条件）、`running` 标记与 `attempts`、租约与启动恢复、重试退避、通道与线程、唤醒时机（事务提交后）、修改意见优先 | `enqueue_in_transaction` 的 docstring 写着「调用方负责提交，并在提交后通知 worker」；`app.wake_batches`、`app.wake_recognition` 挂在 app 上让调用方记得调用；「等预览就绪」写了两份；四种状态词表 |
| `models/` 模型调用 | `recognize(images, schema, *, instructions) -> dict`，失败只抛 `DomainError('model_unavailable' 或 'invalid_output')` | 提供方选择（云端、本机、假模型）、HTTP 传输与代理、认证、超时、重试、并发锁、图片缩放与截断、代码围栏剥离与宽松 JSON 解析、原始输出记录、按 schema 归一 | 提供方名称和失败文案散在 `recognition.py`、`batches.py`、`static/`、文档五处；测试替身四个注入点、粒度各异 |
| `items/` 物品 | 命令：`create_item`、`update_item`、`revert_item`；查询：`get_item`、`list_items` | 字段校验（含照片文件存在性、数量边界）、`photos` 的 JSON 存储、`original` 字段的剔除、`disposed` 语义、撤销规则按 `actor` 判断 | `transaction_item(conn, b, fields, editing, creation_reason=, on_replay=)` 要求调用方先自己跑 `validate_item`、传原始请求体、用布尔开关选新建或编辑、用 `[agent]` 前缀表达主体 |
| `batches/` 批次 | 命令：`collect`（照片 + 说明 → 批次）、`save_draft`、`give_feedback`、`commit`（选中的候选 → 物品）；查询：`get_batch`、`review_queue` | 候选 JSON 数组的整体重写与批次版本、候选校验（编号已用、照片已关联）、照片说明映射、数量证据绑定、分组提示词、`existing_links` 推导、入库时对 `items.create` 的调用 | 候选校验和入库循环在 `batches.save` 与 `agent_api.py` 各一份；`agent_api` 借 `app.view_functions['detail']` 拿公开视图 |
| `recognition/` 单件识别 | `request(ctx, item_id) -> JobRef`；`latest(item_id)` | 同一物品版本已有任务时复用、入队与唤醒、提示词、调用 `models.recognize`、建议只写候选不改物品 | 入队查询与插入在 `recognition.enqueue` 与 `agent_api` 各一份，后者漏了唤醒 |
| `photos/` 照片 | `store(ctx, bytes) -> PhotoRef`（内容哈希去重）；`preview(photo_id)`；`exists(photo_id)` | 文件布局（`<sha>` 命名、预览后缀）、格式与尺寸校验、HEIC 解码、预览任务、占位图 | `app.photo_exists`、`app.photo_placeholder` 挂在 app 上；MCP 侧另有一套照片解码和大小检查 |
| `db.py` + `migrations/` | `open(data_dir) -> Store`（只读打开无副作用）；`migrate(store, *, dry_run)` | 连接参数、WAL、外键开关、`user_version`、迁移前备份、迁移顺序 | 打开数据库会改任务状态、启动线程，`manage.py` 必须知道并绕开 |
| `errors.py` | `DomainError(code, message, details=)` | 状态码、重试提示、对外 JSON 格式 | `abort(409, 中文)` 让调用方用文案区分原因 |
| `web/` 入口守卫 | 路由声明 `@bp.put(...)` 后只调一个服务函数 | 登录与口令、来源与 Host 检查、请求大小、安全头、`DomainError` 到 JSON、`replayed` 到响应头 | 新路由、新工具、新传输要逐个记得加限制；PR #27 的新工具漏传 `http_mode`，HTTP 模式下照片路径限制失效（见 assessment.md 第 13 节） |
| MCP 适配器 | 少量意图级工具：查询、写物品、收批次、入库、看任务 | HTTP 客户端、认证 token、传输模式（stdio 或 HTTP）对应的输入限制、同步工具的线程执行、`operation_id` 生成与重试、照片路径解析、字段补齐与最新 `version` | 13 个工具，`collect_batch` 描述 573 字，其中大半是服务端已经实现的数量规则 |

几点说明：

- **`apply` 不是「什么都收」的万能入口。** 每种命令是一个有 schema 的类型（ADR-0007），字段固定；`apply` 统一的是管线，不是参数形状。服务函数仍然按领域写，只是不写事务和回执。
- **调用方需要的信息放在返回值里。** 是否命中已有回执用 `Result.replayed`，触发的任务用 `Result.job`；不用回调、不用 `flask.g`、不让调用方再查一次。
- **领域模块之间也走窄接口。** `batches.commit` 调用 `items.create_item`，而不是自己写 `INSERT INTO items`；`recognition` 和 `batches` 都调用 `models.recognize` 和 `jobs.enqueue`，不知道线程和提供方。
- **MCP 工具向「意图」合并。** 目标是操作者 agent 用五六个工具完成全部日常工作；新增工具前先看能否作为已有工具的一种命令。工具描述只写用途和重试方式，领域规则由服务端校验，违反时返回 `code` 与 `details.field`。

### 2.6 PR #22 内核原型的深度评估

PR #22 按迁移第 3 步建立了 `inventory/` 内核（`errors`、`db`、`values`、`operations`、`items/service`、`AGENTS.md`），行为不变、测试全过。方向正确：规则第一次有了不依赖 Flask 的归属，`tests/test_layers.py` 守住了依赖方向。按 ADR-0011 的标准看，它完成的是「搬家」，还没有「加深」。

**深的部分**

- `errors.py`：调用方只选一个错误码，状态码和重试提示由一张表决定。接口一个类、三个参数，隐藏了 HTTP 映射和重试语义。这是原型里最深的模块。
- `tests/test_layers.py`：用 AST 检查依赖方向，规则由测试执行而不是靠评审记忆，符合「不变量由模块自己强制」。

**浅的部分**

| 位置 | 问题 | 深度表（约数） |
| --- | --- | --- |
| `operations.py` | 公开 `payload_digest`、`find_receipt`、`save_receipt`、`record_history` 四个函数，模块 docstring 写的是调用方必须照抄的六行调用顺序。管线被拆成零件交给调用方组装，这正是现状五份样板的成因，只是零件换了位置 | 入口 4、参数共 19、实现约 15 行，深度比小于 1；调用方须知的不变量 5 条（必须在 `immediate` 内、先查回执、命中就提前返回、先写 history 再写回执、自己算哈希） |
| `items.service.transaction_item` | 六个参数：连接、原始请求体 `b`、已校验的 `fields`、布尔开关 `editing`、`creation_reason`、回调 `on_replay`。布尔开关把新建和编辑两种操作塞进一个函数；字段校验仍在 `app.validate_item`，调用方必须先校验再调用；哈希取整个请求体 | 入口 1、参数 6；不变量 4 条（先校验、`b` 里要有 id/operation_id/version/reason、agent 要在 `creation_reason` 里带 `[agent]` 前缀、要处理回执命中信号） |
| `on_replay` 回调 | 为了让 HTTP 层设置响应头，把一个 Flask 关注点以回调形式穿进领域层。「本次返回的是已有回执」是调用方需要的结果，应当是返回值 | — |
| `db.immediate`、`db.connect` | 几行包装，本身合理；但领域代码直接拿 `conn` 并自己开事务，事务边界仍是调用方的责任 | — |
| 转发层 | `app.transaction_item`、`app.item_dict/identifier/text/now`、`operation_receipts.replay`、`inventory/items/__init__.py` 都是纯转发。作为迁移脚手架可以接受（target.md 第 4.1 节），但 `AGENTS.md` 没写删除条件 | 6 处转发 |
| 双错误体系 | `manage.py` 同时捕获 `DomainError` 和 `HTTPException`，`errors.NOT_FOUND_MESSAGE` 把 Werkzeug 的英文 404 文案带进领域层。迁移期的泄漏，第 6 步应消失 | — |

**下一步如何加深**（不改 PR #22，作为第 4 步的输入）

1. **把管线收进一个入口。** 在 `operations.py` 提供 `apply(ctx, command)`（或 `@operation` 装饰器），`find_receipt`、`save_receipt`、`record_history`、`payload_digest` 改为私有。目标：调用方须知的不变量从 5 降到 0；第 4 步迁移 `agent_api.py` 四处和 `batches.save` 一处后，回执逻辑的副本数从 6 降到 1。
2. **引入 `Context`。** 连接、`actor`、时钟、任务通知放进 `ctx`。`creation_reason` 的 `[agent]` 前缀改由 `ctx.actor` 表达；`apply` 在提交后调用 `ctx.jobs.notify`，调用方不再唤醒 worker。
3. **拆掉布尔开关，命令带校验。** `transaction_item` 拆成 `create_item(ctx, CreateItem)` 和 `update_item(ctx, UpdateItem)`；`validate_item` 随 `photos.exists` 一起移入 `items`，命令对象只接受声明过的字段，哈希只算这些字段。调用方不再需要「先校验」。
4. **回执命中作为返回值。** `apply` 返回 `Result(value, replayed)`；HTTP 适配器读 `replayed` 设置响应头，删掉 `on_replay` 和 `flask.g`。
5. **登记转发并写删除条件。** `inventory/AGENTS.md` 的「当前状态」为每个转发写明「哪些调用方迁完后删除」；第 4 步结束时 `operation_receipts.py` 应可删除。
6. **把深度表加进测试或评审。** 可选：在 `tests/test_layers.py` 旁加一个检查，列出 `inventory.operations` 的公开名字并与 `AGENTS.md` 的接口表比对，接口变宽时测试失败，迫使 PR 描述说明理由。

做完 1–4，原型的 `operations` 才是 ADR-0002 描述的「写操作管线」，而不是一组回执工具函数。

## 3. 决策索引

| ADR | 决策 | 开发层收益 | 操作层收益 |
| --- | --- | --- | --- |
| [0001](adr/0001-domain-service-layer.md) | 领域服务层，网页 / MCP / 命令行共用 | 规则只改一处；新入口不再复制 | 三个入口行为一致 |
| [0002](adr/0002-write-operation-pipeline.md) | 统一写操作管线：回执、版本、history、actor、撤销 | 新写操作不需要重写事务样板 | 所有写入幂等、可审计、可撤销，命中已有回执时可识别 |
| [0003](adr/0003-structured-errors.md) | 结构化错误码与重试提示 | 测试断言错误码而不是中文串 | Agent 能判断重试、刷新还是放弃 |
| [0004](adr/0004-unified-job-runner.md) | 统一任务机制与状态查询 | 新任务类型只写处理函数 | 一个端点查所有长任务 |
| [0005](adr/0005-versioned-migrations.md) | 版本化迁移 | 结构改动集中，冲突可检测 | 备份可知版本；打开数据库不再有副作用 |
| [0006](adr/0006-vision-model-abstraction.md) | 模型调用抽象（云端 / 本机 / 假模型） | 换提供方只改一个文件；一种测试替身 | 错误码区分配置缺失、超时、输出无效 |
| [0007](adr/0007-api-contract-openapi.md) | 以 schema 生成 OpenAPI 契约 | 前端多分支有稳定基线；字段改动可被测试发现 | 能力可发现，MCP 工具 schema 同源 |
| [0008](adr/0008-modules-by-domain.md) | 按领域拆分模块、就近写约定、依赖规则测试、追加型文档拆分 | 一个 issue 改一两个目录；冲突热点减少 | — |
| [0009](adr/0009-test-structure.md) | 测试分层与影响面映射 | 测试能按目录单独跑，知道改动影响哪里 | 契约测试保证对外行为 |
| [0010](adr/0010-explicitly-not-doing.md) | 明确不做的方案 | 不为不存在的规模付出复杂度 | — |
| [0011](adr/0011-deep-modules.md) | 深模块：每个核心模块接口窄、实现深，一个设计决定只在一处 | agent 只读少量接口就能安全修改；并行改动收在模块内部 | MCP 工具和 HTTP 端点更少更深，规则由服务端执行，agent 不易误用 |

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
| 4 | **统一回执**：`batches.save` 的入库、PR #7 `agent_api.py` 的三处回执、`create_location` 改用 `operations.py`；候选入库抽成 `batches.commit_candidates`，网页和 agent 端点共用；`replayed: true` 加到所有返回已有回执的响应 | 3 | `batches.py`（入库段）、`app.py`（位置段） | 消除已发生的「候选编号已使用」分叉；命中已有回执时可识别 | 中 | 回执 `kind` 已有存量数据（create、edit）→ 不改既有 kind 值，只新增 |
| 5 | **版本化迁移**：`inventory/migrations/0001_baseline.sql` 等价于现有全部 `CREATE TABLE IF NOT EXISTS` 与 `ALTER`；启动时按 `PRAGMA user_version` 执行；迁移前自动备份；任务恢复（running→queued）移到 jobs 启动；`manage.py migrate --dry-run` | 3；派发时与其他改表 issue 排序 | 四个 `install()` 的建表段 | 打开数据库不再有副作用；`manage.py` 不用绕开 `create_app` | 中 | 真实库存首次升级 → baseline 对已有库只写 `user_version`，不改表；先在 worktree 快照上验证，再按 orchestration 规则备份后在主 checkout 运行 |
| 6 | **结构化错误**：`DomainError(code, message, retry, details)`；`web/errors.py` 输出兼容格式；`abort(…)` 逐模块替换；500 也返回 JSON | 3 | 三个热点文件中的 `abort` 调用，可按文件分 PR | Agent 能判断重试；测试断言错误码 | 中（替换面广，但机械） | 改错中文串 → 测试同时断言 `error` 原文不变 |
| 7 | **模型调用抽象**：`inventory/models/` 定义 `VisionModel`，PR #10 的 Anthropic 实现和 oMLX 实现各一个文件，`fake.py` 取代四个注入点；提示词移到 `recognition/prompt.py`、`batches/prompt.py`；`record_model_output` 统一；失败文案按错误码由前端选择 | 3、6 | `recognition.py`、`batches.py` 提示词与调用段 | 换提供方或改提示词不再互相冲突 | 中 | 提示词意外改动 → 测试锁定提示词全文快照 |
| 8 | **统一任务机制**：`jobs/runner.py` 提供领取、标记、重试策略、启动恢复、唤醒和依赖（等预览）；四种任务改为注册处理函数；保留各自的表；新增 `GET /api/jobs/<kind>/<id>` | 5、7 | 三个文件的 worker 段 | 新任务只写处理函数；agent 统一查询；修复 PR #7 未唤醒问题 | 中高 | 线程调度改变导致时序问题 → 三条通道（预览、模型、展示图）各一个线程；展示图独立、模型公平轮转，保持原有并发语义（#72 评审修正）；测试继续用 `run_one` 驱动 |
| 9 | **按领域拆路由与服务**：`app.py` → `web/routes/*`；`batches.py` 拆为 `inventory/batches/{service,candidates,grouping,jobs}.py` 和 `web/routes/batches.py`；`recognition.py` 同理 | 4–8 | 三个热点文件，按领域分 PR | 一个 issue 只改一两个目录；热点消失 | 中 | 一次搬太多 → 每个领域一个 PR，先搬后改，搬迁 PR 不改逻辑 |
| 10 | **API 契约**：用 pydantic（MCP SDK 已依赖）为请求和响应建模；生成 `docs/api/openapi.json` 并提供 `/api/openapi.json`；契约测试检查每个路由都在契约中、响应符合 schema、提交的文件是最新的；`docs/requirements.md` 第 9 节改为引用契约 | 9（也可在 9 之前对已拆出的领域先做） | 无（路由已拆出） | 前端多分支有可校验基线；MCP 工具 schema 同源 | 中 | schema 与现有宽松输入不一致 → 先以「描述现状」为目标，不在这一步收紧校验 |
| 11 | **MCP 收编**：PR #7 的 `/api/agent/*` 合并到普通端点（actor 来自请求头），`inventory_mcp.py` 的工具 schema 与契约比对 | 4、10 | 无 | 只剩一套写入端点 | 小 | MCP 客户端兼容 → 旧端点保留一个版本作为转发 |
| 12 | **前端 API 客户端**：`static/api.js` 按契约封装请求与错误码，可选从 OpenAPI 生成类型注释 | 10；与前端重做时间协调（需用户决定） | `static/` | 前端分支共用同一客户端 | 小 | 与前端重做冲突 → 由用户决定在重做前还是重做中引入 |

**可以立即开始**：第 1 步（不碰代码）。

**等 #7、#9、#10 合并后**：第 2、3 步。第 3 步改动最小、对后续所有步骤是前置，建议作为 Issue #13 第二步的重构原型。

**第 4、5 步之后**，操作层的主要缺口（操作回执、审计主体、错误码）就已补上；第 9 步之后，开发层的热点问题基本消失。第 10–12 步依赖前端重做的节奏，由用户决定。

### 4.3 迁移期间的约定

这些约定从第 3 步起写进 `inventory/AGENTS.md`，并在 `docs/agents/orchestration.md` 的派发说明中引用：

- 新增写操作一律走 `operations.py`，不再手写 `BEGIN IMMEDIATE` + `operations` 查询。
- 新增表或列一律写迁移文件，不在 `install()` 里 `ALTER`。
- 新增错误一律用错误码，不新增裸 `abort(409, …)`。
- 已迁到 `inventory/` 的规则，旧文件里只保留转发；评审时发现复制即为「必须修改」。
- 每一步的 PR 描述附 ADR-0011 的深度表；新增「调用方必须……」的规则、或新增一份已有规则的副本，评审记为「必须修改」，除非写明理由。
- 新增 MCP 工具或 HTTP 端点前，先说明为什么不能作为已有工具的一种命令；工具描述不写服务端已经执行的领域规则。

## 5. 风险总览

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 迁移与功能开发争用热点文件 | 并行度暂时下降 | 每步占用热点时间短；先建新模块再迁调用方；按 orchestration 规则排序 |
| 真实库存升级出错 | 数据损坏 | 迁移前自动备份；baseline 对已有库不改表；先在 worktree 快照验证 |
| 半迁移状态持续太久 | 新旧两套并存，Agent 不知道用哪套 | `AGENTS.md` 写明当前状态和「新代码用哪一套」；每步结束删掉已无调用方的旧实现 |
| 重构引入行为变化 | 回归 | 每步「行为不变」，测试数不减；搬迁 PR 与逻辑修改 PR 分开 |
| 过度设计 | 维护成本高于收益 | ADR-0010 列出不做的方案；每步单独评估是否值得 |
