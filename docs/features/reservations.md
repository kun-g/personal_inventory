# 项目记录、预留、领用和归还（F7 / #36）

2026-10-09。用户已确认做进应用；套装暂不实现。本功能提供库存记账、HTTP/MCP 操作、物品详情的可用量与项目占用、简单项目列表和创建入口。完整项目操作界面留给前端实验，用料推荐与规格匹配仍由后续配料功能负责。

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

数量运算按十进制进行，取消原型的小数点后六位截断。无法无损写入现有 REAL 字段的变动返回 `quantity_precision`，不会把极小扣减静默变成零；单份额数量仍遵守现有 0–1e9 边界。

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

关闭项目仍可释放、归还、消耗和撤销，不能新增意向、预留或领用。数量动作可以附 `unit`，必须与物品一致。

部分移动只搬未预留的精确现存，在目标位置新建份额，保留型号、状态和照片，并同时扣源份额。目标必须存在、未归档且与源位置不同。不会自动合并同型号；原份额上的预留、占用、消耗和意向留在原份额，归还仍回原份额。移动错误可从目标做反向移动，不能用字段历史撤销其中一侧。估计/未知数量仍可通过既有编辑接口整条换位置。

同一 operation_id、同一命令返回第一次结果，附 `X-Inventory-Replayed: true`；版本已推进也不重复记账。同键换命令、项目或参数返回 409。摘要只包含声明的命令字段，忽略额外 metadata；原型 raw-payload 回执仍能读取。新动作使用新键，网络重试必须保持原键和原请求体。

主要业务错误码：`quantity_unconfirmed`、`insufficient_available`、`insufficient_reserved`、`insufficient_held`、`version_conflict`、`stock_committed`、`movement_not_reversible`、`quantity_precision`。失败整个事务回滚，不留成功回执。

## MCP 与最小界面

- `get_item`：返回物品及 availability、history 和识别任务。
- `get_project(project_id?)`：只读工具；未指定时列出项目，指定后读取项目用料与变动。
- `project_stock`：创建项目或执行上述项目动作，自动读取版本；兼容原型 `list/get/availability` 读动作。
- `move_stock(item_id, location_id, quantity, reason, request_key)`：原子部分移动，自动读取版本。

所有新写工具要求非空 `request_key` 与原因；重试复用同键，新动作更换键。物品详情显示「可用 / 预留 / 项目占用」及项目名称，未知/估计显示待确认。项目页支持创建、列表和展开当前用料；响应丢失后的同页重试保留操作编号。页面刷新后不恢复未提交的项目表单，完整操作与草稿体验留给前端实验。

## 模块边界与 PR #22 迁移

本分支开发时 #22 尚未合并，未叠加其未评审分支。`project_operations.apply(Context, Command) -> Result` 是临时适配层，契约对齐 #22 的固定字段 Command、规范化 v2 摘要与 `Result.value/status/replayed`；它承担事务、回执和原因处理，领域命令承担版本、余额与审计。HTTP 不管理事务，MCP 只通过 HTTP。

`reservations.py` 的公开边界：`CreateProject`、`ProjectStock`、`MoveStock` 三种固定字段命令；`availability`、`project_detail` 两个读取；`assert_item_edit`、`assert_item_revert` 两个普通编辑/撤销守卫；`install` 负责装配。其余函数是模块内部实现。`project_operations` 只供本领域使用，不把新的领域接到临时管线。

#22 合并后的删除条件：

1. 命令基类、Context、Result 与 apply 切换到 inventory 内核，命令原因接入内核 `_reason`，历史接入内核 `_record_history`；保持同一 kind、target、v2 摘要和原型回执兼容。
2. `assert_item_edit` 和 `assert_item_revert` 移到正式物品编辑/撤销的事务内调用位置，迁移边界测试纳入项目与移动命令；不能只删除旧路由挂钩。
3. 原型 `project_stock` 回执 target 曾为 item_id；读取时同时检查结果中的项目 ID，避免同键跨项目重放。新回执 target 为 project_id。
4. 全量测试及项目旧库/旧回执回归通过后删除 `project_operations.py`。此期间没有自动探测模块存在与运行时切换路径。

数据新增 projects、stock_commitments、stock_movements、stock_transfers、stock_item_events。后者把库存变动与物品版本、history、actor、operation_id 关联，防止字段级历史恢复跨过库存变动。启动时兼容旧原型表，为旧 stock_movements 补 actor 并回填数量变动事件；不改现有 operations 的列数，避免破坏旧入口的位置式 INSERT。

普通编辑不能降到有效预留以下、不能在仍有占用或消耗时上调现存、不能在未结清时改变单位或精度。字段撤销即使在余额清零后也不能跨越库存事件；之后的新备注编辑仍可撤销。盘点修正继续走有原因、有版本、有历史的物品编辑。

## 验收

`tests/test_reservations.py` 与 `tests/test_project_stock.py` 覆盖跨位置同型号、部分移动、预留后领用、部分归还、直接消耗与占用转消耗、重复提交、未知/估计数量、单位隔离、并发争抢、并发同键、注入失败回滚、旧原型迁移与历史保护。`tests/browser_projects.py` 使用合成图片、临时数据库和随机端口，验证 390px / 1365px 页面、用料与意向展示、丢失响应后的幂等创建。所有测试均不连接 8765，不读写 worktree 的 data 快照，不调用云端模型。

ADR-0011 深度记录（本轮）：

| 指标 | 结果 |
| --- | --- |
| 写行为入口 | `apply(ctx, command)`，2 个参数；3 种固定字段命令，含 operation_id/目标共 23 字段，最大 11 |
| 领域公开接口 | 3 种命令、2 个读投影、2 个编辑/撤销守卫、1 个安装入口；后五者参数总数 12 |
| 模块深度比 | 领域与适配层合计 723 行 ÷（9 个入口 + 37 个参数/字段）≈ 15.7，包含 HTTP 装配代码 |
| HTTP / MCP | 8 种 HTTP 方法/路径组合（7 组另有 agent 别名）；项目库存工具共 3 个，本轮新增只读 get_project 与 move_stock |
| 调用方须知时序 | 0；写入口不手动配对锁、回执、版本或审计 |
| 数量规则副本 | 1，在 reservations.py；前端与 MCP 不重算可用量 |

工具增加的原因：get_project 使项目用料查询具有明确只读标记；move_stock 表达跨两个份额的原子变动，普通 update_item 仍是字段编辑，不能承担单侧扣减。
