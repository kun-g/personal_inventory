# 物品写入

先读 [内核约定](../AGENTS.md)。`service.py` 是物品字段校验、数量边界、版本、撤销和候选编号占用检查的唯一归属；网页、agent、批次都经 operations.apply。

- CreateItem / AgentCreateItem、UpdateItem、RevertItem 是正常写命令；NormalizeCategory 只修改分类，保持 CLI 不启动应用和 worker 的行为。
- `create_candidate` 用于批次事务内部的领域组合，复用同一编号校验与历史写入；不要在批次复制 INSERT items。
- `maintenance.py` 保留旧 Obsidian 导入行为。归一与导入的审计语义不同，改动需分别验证。
- `MoveStock`、`change_stock_quantity`、`initialize_stock`、`backfill_stock_events` 拥有实际数量、stock_transfers 和 stock_item_events；项目域只能调用这些公开组合/初始化函数，不能直接写 items。数量历史通过内核记录 actor/operation_id，普通 `_write` 与 RevertItem 分别检查活动项目余额和库存事件。
- 验证：`test_operations_apply.py`、`test_pipeline_boundaries.py`、`test_categories.py`、`test_agent_api.py`。
