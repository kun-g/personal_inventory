# 位置写入

先读 [内核约定](../AGENTS.md)。写命令在 service.py；保留系统位置身份、引用阻止删除、已删除位置的历史版本和撤销规则。其他领域需要导入位置时调用 ensure_import_location，不复制 locations SQL。

`initialize` 只保留系统位置的数据初始化与恢复；建表和补列归版本化迁移，完整旧库 baseline 只登记版本，不完整旧库需显式 legacy 升级。详见 [结构迁移](../AGENTS.md#结构迁移)。验证：`test_locations.py`、`test_operations_apply.py`。
