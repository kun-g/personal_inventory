---
name: consumable-restock
description: "有物库存耗材助理：设置补货阈值与有效期、记录余量或补货、记录更换干燥剂、查询补货/临期/防潮清单并做买前查重。"
---

# 耗材补货与临期

用本 checkout 的 inventory MCP。开发验证连接 `.inventory.env` 的端口或临时数据，禁止连接 `127.0.0.1:8765`；真实库存任何写入前先备份。分类与模式分别读取 `inventory://taxonomy` 和 `inventory://attribute-schemas`。

先用 `search_items` 定位实物（名称、型号、位置）。当前耗材功能覆盖 `电子工具与耗材/耗材`，其他分类不自动重分类。完整规则和接口见 [耗材功能说明](../../../docs/features/consumables.md)。

## 设置阈值、有效期、防潮

1. `get_item_attributes` 读取当前文档，按模式找到参数。
2. 保留未改参数，用 `set_item_attributes` 写整份文档；用户已经明确交代值即可执行，缺少对象或值时再问。代理新增事实用 `record/inferred` 并在 evidence / reason 说明用户口述或既有记录来源；原样保留已存的 `user/confirmed`。
3. 报告写入结果与 `history_id`。同一次重试复用 `request_key`，新的修改换新值；409 后重新查看。

备注不再是耗材字段来源。旧备注需要先核对再通过属性接口整理，不能一边写备注一边当作正式配置。

## 余量、补货、干燥剂

1. 读取 `list_consumables(filter="all")` 或 `get_item_attributes`，区分清单中随时间推算的 quantity 与 observed_quantity/observed_on；属性保存上次观测原值，推算不会自动写回。库存 `quantity` 是独立份额数量，不能拿它替代耗材余量。
2. 用 `update_consumable` 传动作：
   - 用户给出新余量：`record_remaining`，quantity 为变更后的总量；整卷、半瓶用 estimate，数清用 exact，未知用 unknown + null。
   - 用户明确补货：`restock`，填写补货后的总余量，不把购入量直接当总量；无法确定总量或单位时询问。
   - 用户说已换干燥剂：`replace_desiccant`，服务器记录今天，满 30 天再提醒。
3. 提供 reason 和非空 request_key。余量和补货动作把余量、精度、单位一起写成 record/inferred，即使单位文字未变也会替换原来的 user/confirmed 来源；其他参数保留，工具自动读取属性版本。报告新的属性版本与 history_id，需要撤销时用 `revert_change(entity="attributes")`。

已有余量是估计时，推算新的余量仍保留估计精度。余量未知时不做虚假的精确减法。补货不自动改有效期；新旧批次有效期不同时先核对该条目能否代表它们。

## 生成清单与买前查重

1. `list_consumables` 默认返回全部待办；也可用 restock、expiry、moisture 分别查询。列出名称、位置、余量与精度、原因，以及预计天数和速度来源。
2. 区分低余量与「待确认余量 / 未设阈值 / 单位不符」。默认速度是估计，不说成实测；用后端返回的提醒结论，不在对话里另算一套日期。
3. 对准备购买的项用 `search_items` 查同款与近似物，再核对同款耗材属性余量；库存数量并不代表材料余量。给出已有可用物的位置，或需要核对的替代参数。
4. 汇总购物候选，说明未定位和待整理批次可能漏查。用户未要求购买时不下单。防潮卡片固定带「打印前先烘干」，30 天内没有待办不等于材料无需烘干。
