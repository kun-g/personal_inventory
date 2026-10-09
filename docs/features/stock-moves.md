# 库存份额移动与项目下线

2026-10-10，Issue #58。项目实体、预留、领用、归还、消耗、意向及其查询均已下线；`get_project` 和 `project_stock` 从 MCP 删除，工具数从 40 减为 38。

## 保留的份额移动

`MoveStock` 的输入是物品、数量和目标位置，没有项目编号；它将一条物品记录中的部分数量拆到另一位置的新记录。因此它是通用库存份额移动，保留在 `inventory.items.service`，通过统一 `inventory.operations.apply` 执行。

- `POST /api/items/:id/move` 与 `/api/agent/items/:id/move` 接受 `version`、正数 `quantity`、`location_id`、`operation_id`、`reason`，以及可选的 `target_item_id`（默认用操作编号）。
- MCP `move_stock(item_id, location_id, quantity, reason, request_key)` 自动读取版本，同次重试复用 request_key。
- 仅精确数量、非已处理、非待到货的物品可拆份额。目标位置必须存在、未归档且不同于原位置，目标物品编号必须未使用。
- 数量不能超过现存量；比较直接使用 Decimal，不做减法或依赖调用者的算术精度。实际扣减使用局部 Decimal context，无损转换为库存存储值；不能精确保存的结果返回 `quantity_precision` 并整笔回滚。非有限的存量值返回 `invalid_quantity`。
- 源物品扣减、新物品创建、两条 history、移动记录和回执同事务提交。返回 `{source, target}`；两份记录均包含完整物品字段，不再包含项目 availability。
- `stock_transfers` 保存移动记录；`stock_item_events` 同时服务移动和候选合并的撤销边界。普通字段快照撤销不能单独恢复一次移动的一侧；移回库存应重新提交移动，候选合并按整次合并撤销。
- `GET /api/items/:id` 保留物品字段。`/api/projects*`、`/api/agent/projects*` 与两种前缀下的 `/items/:id/availability` 返回 404。

## 数据迁移

现有 `inventory/migrations` 是逐模块、幂等执行的迁移机制；ADR-0005 中完整的版本迁移 runner 尚未实现。本次迁移是 `inventory/migrations/remove_projects.py`，按表是否存在判断是否需要执行。

```sh
.venv/bin/python manage.py remove-projects --data /绝对路径/库存快照 --dry-run
.venv/bin/python manage.py remove-projects --data /绝对路径/库存快照 --apply
```

必须显式指定数据目录和执行模式。dry-run 只读列出五张待删除表及行数，不创建备份、不启动应用或后台任务。apply 使用 `BEGIN IMMEDIATE` 阻止并发写入，通过另一只读连接执行 SQLite 一致性备份并检查完整性，然后在同一事务内依次删除：

1. `stock_commitments`
2. `stock_consumption`
3. `stock_movements`
4. `project_schema`
5. `projects`

启动应用时在其他 schema 初始化之前自动运行同一迁移。备份写入当前数据目录的 `backups/before-remove-projects-<UTC时间>-<随机编号>.sqlite3`，文件权限 0600。备份失败则终止启动且不删表；删表或外键检查失败则回滚所有删表，备份保留。再次运行没有待删除表时不会重复备份。

保留全部物品、照片、history、operations、stock_item_events、stock_transfers、属性、候选合并与巡检记录。旧项目回执和数量变动 history 保留为历史审计，不再升级或提供项目操作入口。删除的项目数据只在迁移备份中保留；非空旧项目也会随表删除，dry-run 可以提前核对。

这是数据库迁移备份，照片文件没有变化；完整库存备份继续使用 `manage.py backup`。需要回退时，先停服务并保留当前数据库及 WAL 文件，再将备份恢复到一个全新数据目录的 `inventory.sqlite3`，复制对应照片目录，并使用下线前的代码打开。不要用新版本启动回退副本，否则会再次执行下线迁移。

## 前端配合

本 issue 不修改 `static/`。main 的 `static/projects.js`、`static/index.html` 和 `static/app.js` 仍包含项目入口或详情 `item-stock`；它们由 #52 的 ui-integrate 分支清理。两部分需要一起交付，以免旧项目页调用已移除的接口。
