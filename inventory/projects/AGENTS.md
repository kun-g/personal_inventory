# 项目库存

先读 [内核约定](../AGENTS.md) 与 [数量规则、API 和升级说明](../../docs/features/reservations.md)。

- `service.py` 的 CreateProject / ProjectStock 命令经 `inventory.operations.apply`，隐藏项目版本、余额转换、状态检查和变动记录。原因、历史和回执使用内核机制，不导入 Flask 或入口模块。
- projects、stock_commitments、stock_consumption、stock_movements、project_schema 由本域写入；items、stock_item_events、stock_transfers 只经物品域 service 的公开组合接口改变。项目占用归还到原份额，消耗按原单位保留，不阻止结清后的补货或盘点。
- `availability`、`project_detail` 提供读投影；读汇总和只用于比较的中间值不能调用会抛 `quantity_precision` 的严格写入算术。项目关闭后，undo 不能增加预留或占用、减少现存量或恢复意向。
- 物品仍有占用时允许补货；数量修改后的现存量不得低于全部预留与占用之和，未改数量的元数据编辑不套用盘点下限。版本冲突的 details.entity 区分 item / project，details.current 返回相应当前版本。
- `assert_item_edit` 由物品域公共 `_write` 调用；字段级撤销保护由物品域 `assert_item_revert` 提供。新增物品写入口不能绕过两者。
- `initialize` 在事务内执行一次性项目升级，project_schema 标记防止每次启动重复扫描；回执/历史表的升级 SQL 仍由内核拥有。临时适配层已删除，不重建第二套回执逻辑。
- 验证：`test_project_pipeline.py`、`test_project_stock.py`、`test_reservations.py`、`test_write_pipeline_layers.py`，浏览器入口用 `browser_projects.py`。
