# inventory/ 领域内核

改写操作前读 [target.md §2.5–2.6](../docs/architecture/target.md)、[ADR 0002](../docs/architecture/adr/0002-write-operation-pipeline.md)。当前完成内核骨架、统一写管线、版本化迁移和统一任务 runner；全量路由拆分仍是后续步骤。

## 写入口

```python
from inventory.context import Context
from inventory.items.service import UpdateItem
from inventory.operations import apply

result = apply(ctx, UpdateItem(payload))
# result.value 是首次提交时的结果；result.replayed 表示已有回执。
```

| 接口 | 隐藏的规则 |
| --- | --- |
| `operations.apply(ctx, command)` | 锁与回滚、回执查询/比较/写入、旧 kind/原始哈希兼容、审计 metadata、提交后通知 |
| 领域 `Command` 类型 | 固定字段白名单、目标、版本要求、校验、写入、历史快照；入口传意图，不传 SQL 或回调 |
| `Context` | 连接、actor 和应用启动时装配的照片/任务/展示图依赖；HTTP 在 `operation_http.context()` 集中装配，CLI 直接创建 |
| `Result.value / replayed / status` | 原响应内容、是否重放、兼容状态码；暂时兼容 dict，HTTP 用 `operation_http.response` 输出重放头 |

命令类型定义在 `items/service.py`、`batches/service.py`、`locations/service.py`、`showcase/service.py`、`audits/service.py`、`digital/service.py`。`commands.Command.fields` 是本步的固定字段 schema；完整 Pydantic/OpenAPI 契约属于后续迁移。新哈希只包含 schema 接受的字段，不包含 operation_id；存量未带 `v2:` 的哈希仍按原请求体匹配。回执命中先于当前资源、版本、照片校验，返回历史快照，不重新执行或通知。只有请求显式携带 operation_id 或命令要求 operation_id 时才保存回执；可选且无编号的草稿、识别等写入不会生成随机编号，仍有事务与提交后通知。

调用方只调 `apply`；私有实现集中在 `inventory/_operations_impl.py`，inventory 包外禁止导入或访问。`_find_receipt`、`_save_receipt`、`_reason`、`_expect_version`、`_record_history` 是内核实现。同一命令的领域组合通过 service 的公开函数完成，例如批次用 `items.create_candidate` 写物品；事务一直由最外层 apply 持有。

新增写操作：

1. 在对应 service 声明 Command 子类，列出固定 `fields`、kind、目标和需要保留的响应状态。存量 kind 保持原名，新 kind 用 `领域.动作`。
2. 在 `_execute` 内调用领域校验；版本和历史用内核 helper，后台通知用 `ctx._notify(kind)` 登记。apply 成功提交后自动通知。
3. HTTP 入口构造命令并调用 apply/response；CLI 设置 actor=`cli`。actor 支持 web/mcp/cli/worker；HTTP 经 `operation_http.actor()` 读取 `X-Inventory-Actor: mcp`，未声明时为 web；旧 agent 别名转发时固定 mcp。浏览器与 MCP 都保留 `X-Inventory-Client: web` 同源写入标记。actor 是审计标签，身份边界见 [ADR 0002](../docs/architecture/adr/0002-write-operation-pipeline.md#actor-的审计语义写管线迁移补充)。原因前缀统一在 `actors.py`，不要在路由拼接。
4. 新增直接调用 apply 的行为测试，跑 `tests/test_write_pipeline_layers.py`。已有入口只调用公开函数；跨领域只导入对方 service 的公开函数。

## 存量兼容与迁移边界

- 旧 history 的 actor 回填集中在 `migrations/legacy.py`，只在显式 legacy 升级时执行。撤销按 actor 判断；新记录保留可见 `[agent]` 前缀以兼容现有客户端。
- `operations`、history 的写入格式只有私有管线模块一份。不依赖 Flask/werkzeug，不导入入口模块。`test_layers.py` 与 `test_write_pipeline_layers.py` 自动检查。
- locations/showcase 的启动数据初始化保留，建表统一归迁移；任务领取、运行状态和恢复归 `jobs/runner.py`，running→queued 只在 `START_WORKERS` 打开时执行。根目录模块注册处理函数，批次候选写入归批次 service；依赖测试对 runner 的固定任务表/列白名单以及展示图发现、工具就绪钩子保留窄例外。依赖测试覆盖 REPLACE、引号、schema 前缀和动态 SQL；迁移以外的动态 SQL 必须在调用前加 `# inventory-sql: allow-dynamic 表名列表 -- 固定输入说明`，注释不豁免表归属检查。命令不得读取 `ctx.notifications`，只能登记 `_notify`。
- Obsidian 导入经过 apply 的锁与回滚，领域 SQL 已迁入内核；它保持原先按 source 去重、不增加逐件 history/回执的行为。新增导入审计属于后续行为变更。本次指定的 normalize 使用 `NormalizeCategory`，有版本、history、回执及 cli actor。
- 测试只用临时数据；worktree 不连接 127.0.0.1:8765。

## 转发删除条件

| 转发 | 删除条件 |
| --- | --- |
| `app.transaction_item` | 在途分支与旧调用方迁到 CreateItem/UpdateItem 后删除；当前 HTTP 路由仍经它以保持既有拦截点 |
| `items.transaction_item` | 原型调用方迁到命令后删除；仅此兼容入口仍接受预校验字段和 on_replay，并把旧 `[agent]` 原因映射为 mcp actor；不用于新的入口 |
| `app.item_dict/identifier/text/now/require_location`、`items.__init__` | 旧导入方迁到 inventory 后删除 |
| `manage.transaction_item` | normalize 的旧拦截点迁完后删除；内部固定调用 NormalizeCategory，actor 为 cli |
| 根 `quantities.py`、`batches` 候选归一函数导入 | 下游导入全部迁到 inventory 后删除；实现只有内核一份 |
| `app.enqueue_recognition_in_transaction`、`app.run_*_job` 和 `app.wake_*` | 现有测试/在途分支迁完后删除；实现分别转发 `recognition.service` 和 `app.jobs`，新测试用 `app.jobs.run_one(kind)` |
| `operation_http.py` 与展示图只读 projection 回调 | 第 9 步拆路由/查询层时迁入正式 web adapter；本步只迁写管线 |

`operation_receipts.py` 与项目域已删除。`MoveStock`、`stock_item_events`、`stock_transfers` 归物品域；快照撤销不能跨过移动或只撤销半次候选合并。

## 后台任务

新增或修改任务时读 [后台任务契约](../docs/features/jobs.md)。`JobKind` 注册处理函数、通道、依赖和重试策略；`Runner` 负责事务领取、完成守卫、恢复和唤醒。处理函数在事务外调用模型，返回 `JobResult`；跨表结果由 `publish` 在完成事务内调用领域 service，临时产物用 `close` 清理。写命令只登记 `ctx._notify(kind)`，apply 提交后走 `ctx.jobs.notify(kind)`；测试的 `notifications` 覆盖只用于观察通知时点。表结构不变；动态任务 SQL 的表名和更新列仅来自 runner 内固定白名单。

## 结构迁移

- 新增表、列、索引或触发器只写 `migrations/NNNN_描述.sql`，必要时用 `.py` 的 `migrate(conn)`；编号从 0001 起唯一且连续，每个 PR 最多新增一个编号迁移。已合并文件冻结；编号冲突由后合并的 PR 改号。
- 迁移目录中只保留正式的编号文件；任何以数字开头的杂文件（包括 `.orig`、临时副本）都会被当作迁移检查，名称或编号不合法会阻止启动。
- `db.migrate(database_path, dry_run=False, legacy=False)` 隐藏版本检查、写锁、迁移前备份、执行顺序和回滚。调用方只传数据库文件路径；迁移函数只执行 SQL，不提交或打开事务、不改 user_version。SQL 文件按 SQLite 完整语句执行（支持 trigger），Python 迁移也受事务守卫约束。
- 重建被外键引用的父表时，在迁移事务内用 `PRAGMA defer_foreign_keys=ON` 延后外键检查；不要给旧父表改名，因为 SQLite 会把子表外键一并改为指向该旧表。用新临时表承接数据，保留最终父表名，并验证子表外键目标和数据；runner 在提交前检查外键。
- 整次升级用一个外层事务，每个编号迁移有 savepoint，全部成功才提交；任一步失败，schema、数据和版本一并回滚。非空库升级前保存 0600 的一致数据库快照到 `backups/pre-migration-<目标版本>-<时间>-<随机编号>.sqlite3`；照片不变，完整备份仍用 `manage.py backup`。
- baseline 对完整的已有 v0 库只写 user_version；结构检查以 SQLite 的 table_xinfo、index_list / index_xinfo、foreign_key_list 核对列、约束、索引和外键，另比较保留 token 边界的 SQL 定义和触发器，容忍空白及历史 ALTER 列顺序差异。缺列、缺表或仍含项目表的旧库零改动报错，使用 `manage.py migrate --legacy --data <目录>` 显式升级；额外表、列、索引、视图等列入 extra_objects 并提示人工清理，不自动删除。`legacy.py` 仅保留本次归档的历史补齐逻辑，以后不扩充。
- 启动和写库维护命令显式迁移；普通 `db.connect` 不迁移、不恢复任务。只读维护用 `db.connect(..., readonly=True)`；`manage.py migrate --dry-run` 不创建库、不备份、不启动应用。旧 `remove-projects` 命令保留为独立维护兼容入口，正常启动不再自动删除项目表。
- `--legacy --dry-run` 在源库的一致内存副本上实际执行同一升级事务，输出 rehearsal.success / error，失败时 CLI 返回非零码；源库和其备份目录不变。预览和执行都在 retired_tables 列出待删 / 已删项目表及原行数，执行结果仍以写锁内重新读取的当前状态为准。
- 改迁移时跑 `tests/test_migrations.py`，再跑全量测试；实际库存先在 worktree 快照比对 sqlite_master、逐表行数与内容哈希，结果写入该 issue 的验证记录。真实库存升级交协调者核对后执行。
