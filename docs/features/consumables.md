# F6 耗材余量、补货与临期（Issue #35）

2026-10-09 正式实现。用户在 Issue #35 认可了补货页原型，并选择防潮方案 A：距上次更换干燥剂满 30 天提醒，记录「已更换干燥剂」后重新计时，卡片固定提示「打印前先烘干」。本轮以派发要求为准，把余量也存进 #32 的属性文档。原型中的备注解析和库存数量余量约定已停止使用。

## 1. 存储与范围

分类以 `taxonomy.json` 为准，本功能只跟踪 `电子工具与耗材/耗材`，排除 `disposed` 和 `incoming`。没有新增或修改分类，也没有新建表或数据库列。电池若仍在「线材与电源」，本轮不自动改类或纳入。

所有耗材参数放在 `attribute_schemas.json` 的既有 `consumable` 模式，经 `item_attributes` 保存，版本与变化记录复用 `attribute_history`。字段名称、输入提示的唯一来源是属性模式；现有三项是 `restock_threshold`、`expires_on`、`moisture_proof`，本轮新增 `remaining_quantity`、`remaining_precision`、`remaining_unit`、`desiccant_replaced_on`。

- 余量必须同时有数值、精度（`exact` / `estimate`）和单位才算已知；部分属性或 `unknown` 均显示未知，不借用库存数量。记录未知余量的动作会删除原余量数值。
- 余量是材料剩余量；`items.quantity` 仍是库存份额的数量。耗材动作不改变库存数量、项目预留、占用或消耗账。拆封一瓶胶剩 0.2 瓶与持有一件实物可以并存。
- 余量数值使用库存的有限非负数边界（最大 1e9），单位最多 20 字，不自动换算单位。
- 阈值沿用 #32 的「少于 1 卷」「不超过 200 克」格式。单位与余量单位不符时提示核对，不报缺货。
- 有效期与干燥剂更换日是 `YYYY-MM-DD`，是否防潮填「是」或「否」。

备注、物品数量与它们的旧历史均不参与当前计算，不做隐式迁移。需要整理原型记录时，先核对条目，用属性接口写入完整文档，保留原备注；写真实库存前按仓库规则备份。演示快照和原始照片不进 Git。

## 2. 补货

严格小于阈值（`少于 / 低于 / 不足 / <`），或小于等于阈值（`不超过 / 不多于 / <= / ≤`）时记为 `low`。余量未知记为 `unverified`，单位不符为 `unit_mismatch`，未设阈值为 `no_threshold`。这些核对项也出现在补货视图，但不等同于应购买。

买前查重仍走 `search_items` 查同款与近似物，再核对耗材属性中的余量；不自动下单。有效期、补货和干燥剂状态独立计算，同一件物品可能同时出现在多张清单。

## 3. 防潮方案 A

`moisture_proof=是` 且更换日距今天 ≥ 30 天，进入防潮待办；没有更换日也立即提示检查并记录。「已更换干燥剂」把日期写成服务器今天，下次日期为今天 + 30 天。30 天内不进入防潮待办，但在全部耗材视图里仍显示下次日期与「打印前先烘干」。这句话是固定提示，不是另一条提醒触发器。

## 4. 写动作与审计

一个 `ConsumableAction` 命令承接三种意图，所有入口经 `inventory.operations.apply`。命令在属性版本检查后，保留其他参数并调用物品域公开组合接口 `replace_document`；属性整份替换也复用同一接口。没有第二套事务、回执或 history 实现。

| action | 输入与结果 |
| --- | --- |
| `record_remaining` | `quantity`、`precision`、`unit` 是观察后的总余量；未知时 `quantity=null`、`precision=unknown`；更正单位也用此动作 |
| `restock` | 同样填写补货后的总余量，已知原余量时必须变大，单位必须相同；不猜买了几卷、不重置有效期 |
| `replace_desiccant` | 已有防潮标记时记录今天；不需要 quantity / precision / unit |

每次写入要求 UUID `operation_id`、当前**属性** `version`、非空 `reason`。版本从 0 开始；响应包含新的 `version`、属性 `document`、`history_id`。重复编号和相同内容重放首次回执；编号换内容或版本过期为 409；写入失败整体回滚。

MCP 动作写入的事实为 `record/inferred`，保留未改的 `user/confirmed` 参数；网页动作使用 `user/confirmed`。操作回执记录 actor 和带 `[agent]` 的原因，属性历史保存前后文档和原因。撤销复用属性撤销（MCP `revert_change(entity="attributes")`），不会修改物品字段。

## 5. HTTP

- `GET /api/consumables?filter=attention&days=30&category=耗材`
- `POST /api/consumables/<item_id>/actions`
- agent 写入别名：`POST /api/agent/consumables/<item_id>/actions`

读参数：`filter` 支持 `attention`（全部待办，默认）、`all`、`restock`、`expiry`、`moisture`；`category` 是当前支持范围内的子串过滤；`days` 是无法动态估计时的窗口，1–365，默认 30。

读结果是 `{generated_at, horizon_days, items, summary}`。每条含物品编号、名称、位置、属性版本、余量三项、阈值、有效期、防潮标记和更换日，以及：

- `status` / `needs` / `reason` / `attention`；状态包括 `expired`、`expiring`、`low`、`unverified`、`unit_mismatch`、`no_threshold`、`desiccant_due`、`ok`。
- `consumption_rate`、`rate_source`（`history` / `default` / `unavailable`）、`rate_sample_days`；默认速度和历史速度均为估计。
- `remaining_days`、`runs_out_on`、`days_left`、`remind_on`、`buffer_days`、`expiry_basis`（`dynamic` / `window`）。
- `desiccant_due`、`desiccant_due_on`、`damp_hint`。

`summary` 是分类过滤后、视图过滤前的计数，各状态可以重叠。极大的合法余量可能使预计日期超出公历 1–9999 年，此时日期返回 null，但预计天数与临期判断仍保留。

写示例（`version` 从属性详情或清单读取）：

```json
{
  "operation_id": "fdd35e21-0a95-47ed-8558-204b701e30fb",
  "version": 1,
  "action": "restock",
  "quantity": 2.5,
  "precision": "estimate",
  "unit": "卷",
  "reason": "新买两卷，合计约两卷半"
}
```

## 6. MCP

`list_consumables(days, category, filter)` 读取清单。`update_consumable(item_id, action, reason, request_key, quantity?, precision?, unit?)` 执行上述三种动作，自动读取当前属性版本。必须提供非空 `request_key`；同一次重试复用，新的动作换新值。客户端先查持久回执，提交响应丢失后可重试，不会重复记账。

配置阈值、有效期、防潮标记继续用 `get_item_attributes` + `set_item_attributes` 整份替换，保留未改参数。不把完整替换文档的责任放到三个动作的调用方。新增动作工具的理由：它表达局部、带领域约束的补货/记录意图，避免调用者用通用属性接口覆盖其他参数，或把补货量误作新增库存。

## 7. 前端与原型

现有前端只在「库存」加「补货清单」入口，提供全部待办、补货、临期、防潮和全部耗材筛选，并可打开现有物品详情核对属性。完整操作卡片和购物清单交互留给 #52 选定的前端；写动作已通过 HTTP / MCP 可用。

`static/prototypes/restock/index.html` 保留为已验收的视觉参考：假数据、固定日期、内存动作，和正式库存独立。其余量使用库存数量的旧数据约定不再是实现契约。

## 8. 模块边界

| 模块 | 接口 | 隐藏的规则 |
| --- | --- | --- |
| `attributes.py` | `consumable_traits`、属性规范化 | 耗材属性解析与数值/日期格式校验 |
| `inventory/items/attributes.py` | `replace_document` | 来源校验、属性版本、掩码与历史写入 |
| `inventory/items/consumables.py` | `ConsumableAction`、`list_consumables` | 局部动作、历史速度、阈值、临期、防潮判断 |
| `consumables.py` / MCP / 前端 | 传意图、显示结果 | 薄适配器，不复制比较或日期规则 |

现有 `OWNERS` 中 `item_attributes` 和 `attribute_history` 仍属物品域；无新表需要登记。

## 9. 验证与局限

本轮验证记录见 [2026-10-09-issue-35.md](../validation/2026-10-09-issue-35.md)。测试只使用临时数据与合成图片。无后台推送、自动购买、自动单位转换或批次有效期拆分；补货后若新旧材料有效期不同，应分别登记份额，或人工核对该条目的有效期。

## 10. 动态临期

日期均按日历日。今天 T、已知余量 q、正消耗速度 r、有效期 E、缓冲 B。名称含「胶」「树脂」「电池」时 B=14 天，其余 7 天。D=round(q/r)，.5 向上；预计用完日 T+D，提醒日 R=E−D−B。

### 10.1 速度来源

按时间读取**属性历史**中的余量变化，忽略只修改有效期、阈值或干燥剂等元数据的记录。相邻余量观测单位相同、前后均已知、后值较小且相隔至少 7 个日历日，才形成消耗段。增加量（补货）、未知量、单位变化和短于 7 天的变化不计为消耗。r=有效段消耗量合计 / 有效段天数合计，只聚合当前余量单位的段。

无有效段时，使用分类内按名称与单位同时匹配的默认速度；两者不匹配则不估算。默认值不写入属性，不伪装成实测数据。

| 名称包含 | 余量单位 | 默认 r |
| --- | --- | --- |
| 焊锡 | 卷 | 1/60 /天 |
| PLA（不区分大小写）或打印 | 卷 | 1/50 /天 |
| 树脂 | 瓶 | 1/60 /天 |
| 胶 | 支或件 | 1/120 /天 |
| 热缩 | 卷 | 1/180 /天 |
| 电池 | 节或粒 | 1/90 /天 |

### 10.2 触发

- E<T：已过期，立即提醒。
- T+D>E：按当前速度到期用不完；R≤T 时提醒。
- T+D≤E：预计到期前用完，不发临期提醒；低于阈值仍补货。
- 余量未知或无速度：退回 `days` 窗口（默认 30 天），原因明确说明回退。
- 没有有效期：不发临期提醒。

### 10.3 算例

取 T=2026-10-09（合成例子）。焊锡 0.2 卷使用默认速度时 D=12，预计 10-21 用完；无有效期，只按阈值决定补货。树脂 2 瓶、E=10-25、r=1/60 时 D=120，R=06-13，现在提醒；若历史 r=0.2，则 D=10、10-19 用完，不提醒。胶水 E=08-01 已过期 69 天，立即提醒。PLA 0.3 卷 D=15，无干燥剂日期时现在提醒更换；10-09 记录更换后，下次是 11-08。热缩管 3 卷 D=540，无有效期、不低于 1 卷阈值时没有待办。
