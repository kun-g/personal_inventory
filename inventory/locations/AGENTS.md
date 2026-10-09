# 位置写入

先读 [内核约定](../AGENTS.md)。写命令在 service.py；保留系统位置身份、引用阻止删除、已删除位置的历史版本和撤销规则。其他领域需要导入位置时调用 ensure_import_location，不复制 locations SQL。

`initialize` 保持原先启动时建表和系统位置恢复行为；版本化迁移 runner 后再迁移它。验证：`test_locations.py`、`test_operations_apply.py`。
