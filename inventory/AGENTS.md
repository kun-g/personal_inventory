# inventory/ 领域服务层

网页（`app.py` 等）、MCP（经 HTTP）、命令行（`manage.py`）共用的领域规则。方案见 [docs/architecture/target.md](../docs/architecture/target.md)。

## 当前状态（Issue #13 第 3 步原型）

只有内核骨架和 `items` 的写入；其余领域仍在根目录的 `app.py`、`batches.py`、`recognition.py`、`agent_api.py`。

| 文件 | 负责 |
| --- | --- |
| `errors.py` | `DomainError(code, message, details=)` 与错误码表（HTTP 状态、重试提示） |
| `db.py` | `connect()`、`immediate(conn)`（`BEGIN IMMEDIATE`，异常回滚） |
| `values.py` | `now()`、`identifier()`、`text()` |
| `operations.py` | 回执查询与写入、`payload_digest`、`record_history` |
| `items/service.py` | `item_dict`、`transaction_item`（新建、编辑） |

旧导入路径保留转发：`app.transaction_item`、`app.item_dict`、`app.identifier`、`app.text`、`app.now`、`operation_receipts.replay`。新代码直接从 `inventory` 导入。

## 规则

- 本目录不导入 `flask`、`werkzeug` 或任何入口模块；`tests/test_layers.py` 检查。
- 新写操作用 `immediate(conn)` 包住，并通过 `operations.find_receipt` / `save_receipt` / `record_history` 处理回执与历史，不再手写 `INSERT INTO operations`。
- 已有回执 kind（`create`、`edit`、`batch_commit`、`agent_collect`、`agent_commit`、`revert`、`recognition`）不改名；新 kind 用 `领域.动作`。
- 新错误抛 `DomainError`，不用 `abort`。错误码只用 `errors.ERRORS` 里的；需要新码时先改表。HTTP 响应的 `error` 仍是中文说明，`code`、`retry`、`details` 是新增字段。
- 写事务里不做模型调用或其他慢 I/O。
- 服务层测试放在 `tests/test_inventory_kernel.py` 一类文件里，直接调函数，不经 HTTP。
