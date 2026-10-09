# 项目记录、预留、领用和归还（F7 / #36）

2026-10-10 更新：#52 用户决定撤下正式前端的项目页、创建入口及物品详情的可用量、预留和项目占用面板。库存记账、HTTP/MCP 操作、领域守卫和已有数据继续保留；整体下线由 #58 处理。套装、用料推荐与规格匹配不在当前范围。

## 数量规则

一条物品记录是一个位置上的库存份额。同型号跨位置保留独立记录，单位不同不换算。项目记录保存名称、目标、打开/关闭状态与版本；用料视图列出该项目实际关联的份额、意向和余额，不声称自动判断材料齐全。

| 余额 | 含义 | 对现存量的影响 |
| --- | --- | --- |
| `intent` 意向 | 未确认数量时也可以标注，不记录精确用量 | 无 |
| `reserved` 预留 | 仍在原位置、划给项目的数量 | 无；可用量减少 |
| `held` 占用 | 已领走且可以归还的器件或工具 | 领用时减少 |
| `consumed` 消耗 | 已消耗、不能靠归还加回的数量 | 直接消耗式领用时减少；占用转消耗时不再扣减 |

精确份额的可用量 = 现存量 − 全部项目有效预留。领用在同一事务内扣现存、释放本项目被覆盖的预留，并记占用或消耗。允许不经预留直接领用，但不能用其他项目的预留。归还只从本项目占用回到原份额，不能凭空增加数量。部分领用、部分归还按实际量变动。

估计与未知数量只能标注意向，正式预留、领用、归还、消耗和部分移动均要求精确数量。估计显示估计现存，未知显示 null；可用量都为 null。已处理与待到货物品不能预留、领用或新增意向。实物待测试、损坏或身份待确认的精确份额允许用户明确操作，但 `confirmed_available` 只有身份已确认且状态可用时才返回数值，自动配料应读取它。

`same_model_available` 和 `same_model_confirmed` 只汇总型号非空、同型号、同单位的精确现存份额；不合并记录、不跨单位换算、不推断不同封装和版本兼容。袋装按袋计算，不能用一袋推断内部器件齐料。

写入时，可用量、其他项目预留和领用上限等只用于比较的中间值始终用 Decimal，不要求先转换为 REAL。只有最终要写回的余额无法无损保存在 REAL 字段时才返回 `quantity_precision`，不会把极小扣减静默变成零；单份额数量仍遵守现有 0–1e9 边界。例如现存 1e9、其他项目预留 1e-9 时，可以再预留、领用或移动 1，但不能动用被预留的最后 1e-9。读取与错误 details 的数量用 Decimal 汇总后投影为 JSON 数值，允许显示浮点近似，不因显示精度拒绝读取或误报写入失败。

消耗是历史余额，不阻止补货。仅剩消耗记录时，可以编辑现存、单位或数量精度重新盘点；历史消耗按原单位保存在 `stock_consumption`。availability 的 `consumed` 只汇总当前单位，`consumed_by_unit` 列出全部历史单位；项目用料也逐单位展示，不能混加。仍有预留或占用时继续保护精度和单位。

## HTTP

沿用应用认证和同源写入保护。新网页路径和 `/api/agent/` 路径共用命令，actor 由路由确定：web 或 mcp。agent 原因保持已有可见 `[agent]` 前缀，并另存结构化 actor。

| 方法 | 路径 | 输入 / 返回 |
| --- | --- | --- |
| POST | `/api/projects` | `id?`, `name`, `goal?`, `operation_id`, `reason`；新建返回 201，重放返回 200 |
| GET | `/api/projects` | `{projects}`：名称、目标、状态、版本 |
| GET | `/api/projects/:id` | `{project, commitments, movements, items}`，含项目用料、动作历史及各份额可用量 |
| POST | `/api/projects/:id/stock` | `action`, `project_version`, `operation_id`, `reason`；涉及物品另带 `item_id`, `item_version` |
| GET | `/api/items/:id` | 物品字段及 `availability`，含现存/可用/预留/占用/消耗、项目明细与意向 |
| GET | `/api/items/:id/availability` | 单独读取同一个 availability 对象 |
| POST | `/api/items/:id/move` | `version`, `location_id`, `quantity`, `target_item_id?`, `operation_id`, `reason`；返回 source、target 和两者 availability |

除新增物品详情外，表中路径均另有 `/api/agent/…` 别名；原型 agent URL 保持有效。聚合读接口在一个 SQLite 读取快照中完成。

项目 `stock` 动作：

| action | 附加参数 | 结果 |
| --- | --- | --- |
| `reserve` / `release` | `quantity` | 增减本项目预留 |
| `checkout` | `quantity`, `disposition=hold/consume` | 同时扣现存并释放对应预留，形成占用或消耗 |
| `return` | `quantity` | 本项目占用回到原份额 |
| `consume` | `quantity` | 本项目占用转消耗 |
| `intend` / `clear_intent` | 无数量 | 标注或清除意向 |
| `undo` | `movement_id` | 反向执行该物品最新一条库存变动；后续字段修改或其他项目变动会阻止撤销 |
| `close` / `reopen` | 不带物品 | 改变项目状态；关闭不自动释放、归还或清除余额 |

关闭项目仍可释放、归还、消耗和受限撤销，不能新增意向、预留或领用；若撤销会增加预留或占用、减少现存量或恢复意向，必须先重开项目。因此撤销归还、撤销占用转消耗也会被拒绝。数量动作可以附 `unit`，必须与物品一致。

部分移动只搬未预留的精确现存，在目标位置新建份额，保留型号、状态和照片，并同时扣源份额。目标必须存在、未归档且与源位置不同。不会自动合并同型号；原份额上的预留、占用、消耗和意向留在原份额，归还仍回原份额。移动错误可从目标做反向移动，仍会生成新的位置份额，不能用字段历史撤销其中一侧。自动合回既有份额需要明确目标身份、状态和双份额版本契约，本轮保留显式拆分语义。估计/未知数量仍可通过既有编辑接口整条换位置。

同一 operation_id、同一命令返回第一次结果，附 `X-Inventory-Replayed: true`；版本已推进也不重复记账。同键换命令、项目或参数返回 409。摘要只包含声明的命令字段，忽略额外 metadata；原型 raw-payload 回执仍能读取。新动作使用新键，网络重试必须保持原键和原请求体。

主要业务错误码：`quantity_unconfirmed`、`insufficient_available`、`insufficient_reserved`、`insufficient_held`、`version_conflict`、`stock_committed`、`movement_not_reversible`、`quantity_precision`。失败整个事务回滚，不留成功回执。

错误响应为 `{error, code, retry, details?}`：`error` 是可读原因，数量、版本等附加信息都在 `details` 内，不在顶层。项目库存动作的两种 `version_conflict` 用 `details.entity` 区分 `item` / `project`，`details.current` 为该实体的当前版本；移动的版本冲突使用 `item`。例如：

```json
{"error":"项目已被修改，请重新查看","code":"version_conflict","retry":"refresh","details":{"entity":"project","current":3}}
```

数量不足时读 `details.available`、`details.reserved`、`details.held` 或 `details.requested`（按动作返回）；盘点低于下限时返回 `details.reserved`、`details.held`、`details.minimum`。`retry=refresh` 表示重新读取相关实体并决定下一步，不盲目重复旧版本；重新提交新动作使用新操作编号。

## MCP 与最小界面

- `get_item`：返回物品及 availability、history 和识别任务。
- `get_project(project_id?)`：只读工具；未指定时列出项目，指定后读取项目用料与变动。
- `project_stock`：创建项目或执行上述项目动作，自动读取版本；兼容原型 `list/get/availability` 读动作。
- `move_stock(item_id, location_id, quantity, reason, request_key)`：原子部分移动，自动读取版本。

所有新写工具要求非空 `request_key` 与原因；重试复用同键，新动作更换键。HTTP/MCP 仍返回「可用 / 预留 / 项目占用」及项目名称，未知/估计量保持不确定性。#52 已撤下网页展示，普通物品编辑仍受到项目库存领域守卫保护。

MCP 当前把服务端失败显示为 HTTP 状态与可读原因；上述结构化 `details` 位于 HTTP 响应中。工具说明同步标明该结构，物品或项目版本冲突后分别用 `get_item` / `get_project` 重新查看，确认动作后换新 `request_key` 提交。

## 模块边界与数据升级

所有写操作经 `inventory.operations.apply(ctx, command)`；临时 `project_operations.py` 已删除。`inventory/projects/service.py` 提供 CreateProject、ProjectStock 命令与项目/可用量投影，负责预留、占用、消耗和项目状态；`inventory/items/service.py` 提供 MoveStock，拥有实际数量、物品历史关联事件与跨份额移动。项目动作修改实物数量时只调用 items 的公开组合函数，不能直接写 items 或 history。HTTP 仅构造命令，经统一 `operation_http.context/response` 处理 actor 和回执；MCP 只通过 HTTP。

领域命令使用内核 `_reason`、`_expect_version` 和 `_record_history`；业务错误是 DomainError，无 Flask 依赖。物品编辑的公共 `_write` 检查有效预留与占用，覆盖网页、agent、兼容入口和分类归一；RevertItem 检查历史是否跨过库存事件。事务、回执查询/比较/保存与 history 写入格式只有 inventory 内核一份。

启动在一个写事务中创建/升级领域表。`project_schema` 的版本标记保证旧数据扫描与回填仅执行一次；正式版本化迁移 runner 仍遵循主干后续计划。旧 stock_commitments 中的 consumed 迁往按项目/份额/单位区分的 stock_consumption，原单位和数量不变。无 actor 的旧 stock_movements 按原因前缀迁移，普通网页原因为 web；新动作直接写 ctx.actor。旧库存事件补上 history 关联，history/operations 的 actor、operation_id 与原因经内核升级函数补齐。

旧 raw-payload project_stock 回执的 target 曾为 item_id；一次升级将其改为原回执结果中的 project_id，保持原 payload_hash 和结果。之后旧/新回执都使用内核同一比较路径，跨项目同键仍拒绝，不保留项目专用的回执查询或特殊重放分支。

读投影批量读取份额与余额；项目用料视图只需四个 SELECT，不为每件物品再次查同型号和余额。物品详情与项目读接口继续在同一个 SQLite 快照中完成。

普通编辑允许在仍有项目占用时补货；修改数量时，新现存量不得小于所有项目的「有效预留 + 占用」，否则返回 `stock_committed` 并说明下限。例如现存 10，领用 5 后消耗 3、占用 2，现存为 5，可补货改为 15。只改备注等未改变数量的编辑不套用这一盘点下限；预留或占用未结清时仍不能改变单位或精度。字段撤销即使在余额清零后也不能跨越库存事件；之后的新备注编辑仍可撤销。盘点补货继续走有原因、有版本、有历史的物品编辑，历史消耗不会形成永久锁定。

## 验收

`tests/test_reservations.py`、`tests/test_project_stock.py` 与 `tests/test_project_pipeline.py` 覆盖跨位置同型号、部分移动、预留后领用、部分归还、直接消耗与占用转消耗、重复提交、未知/估计数量、单位隔离、并发争抢、并发同键、注入失败回滚、旧原型迁移与历史保护。`tests/browser_projects.py` 使用合成图片、临时数据库和随机端口，验证项目入口和数量面板已撤下、HTTP 余额保留、普通编辑不能绕过预留数量守卫，以及 390px / 1365px 页面。所有测试均不连接 8765，不读写 worktree 的 data 快照，不调用云端模型。

ADR-0011 边界记录：项目命令保留 CreateProject / ProjectStock 两种固定 schema，物品域新增 MoveStock；HTTP/MCP 不接受 SQL 或执行回调。库存写入与回执/审计时序均由 apply 及领域组合封装，调用方须知时序为 0。数量规则仅在 projects/items 服务内实现，前端与 MCP 不重算。表归属、跨领域私有访问、唯一回执比较等约束由 `tests/test_write_pipeline_layers.py` 检查，已将新增领域表纳入同一规则，没有为路由开写表例外。
