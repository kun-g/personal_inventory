# 物品写入

先读 [内核约定](../AGENTS.md)。`service.py` 是物品字段校验、数量边界、版本、撤销和候选编号占用检查的唯一归属；网页、agent、批次都经 operations.apply。

- CreateItem / AgentCreateItem、UpdateItem、RevertItem 是正常写命令；NormalizeCategory 只修改分类，保持 CLI 不启动应用和 worker 的行为。
- `create_candidate` 用于批次事务内部的领域组合，复用同一编号校验与历史写入；不要在批次复制 INSERT items。
- `maintenance.py` 保留旧 Obsidian 导入行为。归一与导入的审计语义不同，改动需分别验证。
- `MoveStock`、`change_stock_quantity`、`initialize_stock` 拥有份额数量、stock_transfers 和 stock_item_events；建表在 `migrations/item_stock.py`。数量历史通过内核记录 actor/operation_id，RevertItem 检查库存事件，防止只撤销移动或合并的一侧。项目域已下线，规则与升级见 [份额移动](../../docs/features/stock-moves.md)。
- 验证：`test_operations_apply.py`、`test_pipeline_boundaries.py`、`test_categories.py`、`test_agent_api.py`。
