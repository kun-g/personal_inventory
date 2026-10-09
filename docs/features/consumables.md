# F6 耗材余量与补货（Issue #35 原型）

2026-10-09。对应 [proposals.md](proposals.md) 的 F6，用户在 #14 确认方向集中在库存管理并要求先做原型。本文逐条回答 Issue #35 的问题，比较可选方案并给出推荐，说明对数据、接口、MCP 和前端的影响，并记录在原 worktree 数据快照上跑通的代表性场景。**原型在分支 `kun-g/issue-35-consumables` 上，等待用户确认，不要合并。**

- 架构约定见 `target.md`（`origin/kun-g/issue-13-arch-review:docs/architecture/target.md`，深模块、入口是薄适配器、写操作幂等回执、history、`[agent]` 原因）。
- 术语见 [CONTEXT.md](../../CONTEXT.md)：数量精度（精确 / 估计 / 未知）、可用量、消耗。
- 现状与排序见 [proposals.md](proposals.md) 第 1、4 节；设计约束见 [design.md](../design.md)。

## 1. 问题与范围

用户要解决的问题是「快用完的东西要补货」，对象主要是焊锡、热缩管、电池、3D 打印耗材（受潮）、胶水；有效期问题（胶水、电池、树脂）并入同一条流程。Issue 要求原型回答三件事：

1. 余量怎么记录（数量精度、估计值），阈值怎么设；
2. 补货清单的生成方式，以及和「买前查重」（F2）的联动；
3. 有效期和受潮提醒放在哪个字段，按什么规则触发。

现状（本 worktree 数据快照，只读统计）：43 条库存里只有 1 条属于「电子工具与耗材 / 耗材」（5000 强力胶），没有照片、没有阈值、数量为精确 1 件。也就是说，F6 现在**缺少耗材数据**，原型阶段的价值是先把「怎么记」的约定和「怎么算」的规则定下来，等耗材入库后直接可用。这与 [proposals.md](proposals.md) 第 1 节的判断一致：功能不是瓶颈，数据才是。

## 2. 问题一：余量怎么记录、阈值怎么设

### 2.1 余量

**推荐直接复用现有物品的数量字段，不新增余量概念。** 物品已经有：

- `quantity`：非负数值；
- `precision`：`exact` / `estimate` / `unknown`（[CONTEXT.md](../../CONTEXT.md) 的「数量精度」）；
- `unit`：单位，不同单位分别汇总，1 袋不换算成若干件。

耗材只需约定：**整卷、整瓶这类无法精确计数的默认用 `estimate`（估计），拆封后又确实数得清的用 `exact`，没数过用 `unknown`。** 估计值保留估计标记，不做精确减法（design.md「估计数量可显示估计结余……未知数量不做虚假的精确减法」）。这与数量规则 #20（[requirements.md](../requirements.md) 第 7.2 / 9 节）完全一致，agent 用 `update_item` 改 `quantity` / `precision` 即可，无需新接口。

不新增「余量百分比」或「已用比例」：它和估计数量是同一信息的两种表示，同时维护会分叉；百分比也无法跨单位表达（焊锡按克、热缩管按卷）。

### 2.2 阈值

比较三种方案：

| 方案 | 做法 | 成本 | 优点 | 缺点 |
| --- | --- | --- | --- | --- |
| **A 备注约定（推荐原型）** | 在 `notes` 里写 `补货：少于 1 卷` | S | 零改表；可立即用；和 F4 能力标签「写进备注」的做法一致 | 自由文本、需要解析；格式错会静默失效 |
| B 结构化字段 | `items` 增列 `threshold_quantity` / `threshold_unit` | M | 可 SQL 过滤、类型安全；前端可做数字输入 | 要迁移和改写入管线；改 `items` 表与 `app.py` 校验 |
| C 独立耗材表 | `consumable_profiles(item_id, threshold, expires_on, …)` | M–L | 不污染 `items`；可放更多耗材专属属性 | 多一张表和多一套读写；当前需求撑不起 |

**推荐原型用 A**，并把 B 作为升级路径（见 §6）。理由：F6 明确是「agent + MCP、成本 S」的最小版本；在耗材还没入库、阈值格式还没被真实使用检验之前，先花成本改表不划算。备注约定还有一个好处是可逆：写错了用 `revert_change` 就能恢复。

阈值语法（本原型实现并测试）：

```text
补货：少于 1 卷      # 严格小于：少于 / 低于 / 不足 / <
补货：不超过 200 克   # 小于等于：不超过 / 不多于 / <= / ≤
```

- 单位必须与库存 `unit` 一致。不一致时标 `unit_mismatch` 并提示核对，**不误判缺货**——这是刻意的，因为「少于 1 卷」和库存「200 克」无法安全比较。
- 阈值只是触发条件，补不补由用户决定；原型不自动下单，也不新建 `incoming`（与 F2 的纪律一致）。

## 3. 问题二：补货清单生成与 F2 联动

### 3.1 生成方式

| 方案 | 做法 | 成本 | 优点 | 缺点 |
| --- | --- | --- | --- | --- |
| A 纯 skill | agent 每次读全部物品、自己解析备注 | S | 零代码 | 解析规则在多轮对话里重复、易漂移；无法单元测试；每次全量重算 |
| **B 只读后端接口 + MCP 工具（推荐原型）** | `GET /api/consumables` 统一解析并计算；MCP `list_consumables` 暴露 | S–M | 规则只有一处（深模块）；可测试；前端日后可直接用；只读无状态，不碰写管线 | 需要新增一个只读接口和工具 |
| C 应用内后台提醒 | 定时任务扫库存、推送 | L | 无需用户提问 | design.md 已约定「自动提醒放在盘点闭环稳定之后」；当前数据不足，收益低于成本 |

**推荐 B。** 关键理由是 target.md 的「一条规则一个归属」和「深模块」：阈值、有效期、防潮的解析和触发规则应该由后端一个模块拥有，MCP 工具和（未来的）前端都只是薄适配器。纯 skill 方案会把这条规则复制进提示词，每次运行都重新解释，违背该原则，也无法进入测试。原型实现了 B，详见 §7。

接口契约（原型已实现）：

```text
GET /api/consumables?days=30&filter=attention&category=耗材
→ { generated_at, horizon_days,
    items: [{ id, name, category, location_id, location, quantity, precision, unit,
              threshold, expires_on, days_left, damp_sensitive, status, needs, reason, attention }],
    summary: { total, attention, low, expiring, expired, unverified, no_threshold } }
```

- `days`：临期窗口，默认 30，范围 1–365。
- `filter`：`attention`（默认，只返回需关注或需防潮的条目）/ `all`（全部受跟踪耗材）。
- `category`：分类子串过滤。
- `status` 取值：`expired`、`expiring`、`low`、`unverified`（有阈值但余量未知）、`unit_mismatch`、`no_threshold`（耗材未设阈值）、`ok`。
- 只读、无副作用、无 `operation_id` / version；不进入写操作回执管线。

### 3.2 和 F2 买前查重的联动

补货清单只是「该买什么」的候选，**下单前仍走 F2**：

1. 对每个 `low` / `expired` 项，用 `search_items` 查**同款**（名称、型号一致）和**近似物**（同二级分类）。
2. 已实测有同款且余量足够 → 不买，给出位置；有近似物 → 列出要核对的参数；没有 → 列入购物清单，并提示未定位条目、待整理批次可能漏查。
3. 已处理（`disposed`）的同款单独说明，作为购物反馈。

原型场景里已演示这一步（§7）；原型的接口刻意**不**内置查重，因为查重是 F2 的职责，写成两次独立工具调用更清晰，也避免在耗材接口里复制搜索逻辑。

## 4. 问题三：有效期与受潮字段、触发规则

### 4.1 放哪个字段

| 方案 | 做法 | 成本 | 说明 |
| --- | --- | --- | --- |
| **A 备注约定（推荐原型）** | `有效期：2026-12-31`、单独一行 `防潮` | S | 与阈值同一处，零改表；`fromisoformat` 校验日期 |
| B 结构化字段 | 增列 `useful_until`、`storage_flags` | M | 需迁移；可索引、可做「最近 30 天」SQL；前端可做日期选择器 |
| C 复用 `condition` | 用状态表达临期 | — | 不支持——`condition` 只有 untested/usable/broken/disposed/incoming，塞进去会破坏语义 |

**推荐原型用 A**，升级路径同 §2.2。受潮不是时间量，用布尔标记 `防潮` 表达即可，不需要单独字段。

### 4.2 触发规则

- **临期**：`有效期` 距今天在 `days` 窗口内（默认 30 天）→ `expiring`；已过 → `expired`。
- **缺货**：余量（`exact` / `estimate`）低于或等于阈值 → `low`；余量 `unknown` 但有阈值 → `unverified`（提示先估计，不做除法）。
- **防潮**：`防潮` 标记的耗材**始终进入 `attention`**，并在 `needs` 里带 `防潮检查`；3D 打印耗材受潮是慢变量，没有可靠的时间触发点，因此采用「进入待办清单、由用户/agent 周期性检查」而不是定时提醒。
- **未设阈值**：分类属于耗材但没有约定的条目 → `no_threshold`，提示补设；这样清单本身也在推动数据补全（用即整理）。

## 5. 影响

**数据。** 不改 `items` 表结构，不加表；余量继续用 `quantity` / `precision` / `unit`，阈值、有效期、防潮写 `notes`。备注内容随物品 history 一起审计，可 `revert_change` 撤销。风险是自由文本格式会漂移，缓解手段是 §7 的解析测试和 MCP 工具描述中写死格式。

**接口。** 只新增一个**只读**接口 `GET /api/consumables`（`consumables.py`），不修改任何既有请求 / 响应，不触碰写操作管线；符合「新接口只能新增」。因为只读，不需要 `operation_id`、version 或 `[agent]` 原因，也不写回执。

**MCP。** 新增只读工具 `list_consumables(days, category, filter)`，登记为 `readOnlyHint`，可加入客户端自动允许名单。写入不新增工具：设置阈值/有效期用 `update_item` 改 `notes`，更新余量用 `update_item` 改 `quantity`/`precision`，新建耗材用 `create_item`——它们已自动带 `[agent]` 原因、版本检查、幂等回执和 history，完全复用既有约定。这符合 target.md「新增 MCP 工具前先看能否作为已有工具的一种命令」。

**前端。** 本次不做。如果后续要在应用里做「补货」页，`GET /api/consumables` 已经直接可用；前端只需渲染清单、提供「记一次消耗」（改 `quantity`）和「设阈值」（写 `notes`）两个入口。相比 proposals.md 的「应用内提醒」，先让 agent 版跑出真实使用频率再决定，与 F1/F2 的处理一致。

## 6. 推荐与升级路径

- **原型采用**：备注约定（阈值 / 有效期 / 防潮）+ 只读接口 `GET /api/consumables` + MCP 工具 `list_consumables` + 一份 agent skill（`consumable-restock`）。这是「agent + MCP、成本 S」的直接落地，只新增，不改写路径。
- **升级路径（等真实使用稳定后）**：把阈值、有效期、受潮从备注迁到结构化字段（方案 B），迁移时一次性解析现有备注写入字段，前端改用数字/日期输入。是否升级取决于：耗材条目数量、是否需要按临期做 SQL/前端排序、备注格式是否频繁写错。
- **不建议现在做**：独立耗材表（C）、应用内定时提醒（3.1 C）、自动下单。design.md 已把自动提醒排在盘点闭环之后。

## 7. 原型与代表性场景

### 7.1 完成方式

- `consumables.py`（新增）：拥有备注约定的解析和补货/临期计算，注册只读接口 `GET /api/consumables`。
- `app.py`：在 `create_app` 中安装该模块（3 行）。
- `inventory_mcp.py`：新增只读工具 `list_consumables`。
- `tests/test_consumables.py`（新增 9 个用例）：阈值大小判断、未知精度、单位不一致、临期窗口与已过期、`days` 边界、防潮、未设阈值、非耗材排除、`filter`/`category`/非法参数。
- `README.md`：补工具表、自动允许名单和「耗材补货与临期」小节。
- `.agents/skills/consumable-restock/SKILL.md`（新增）：agent 工作流（设阈值 / 记消耗 / 生成清单 / F2 查重）。
- 未触碰的现有行为：`items` 表结构、既有接口、写操作回执和 history 全部不变。

### 7.2 代表性场景（在 worktree 快照 + 端口 8778 上实跑）

**前置**：`INVENTORY_NO_AUTH=1 .venv/bin/python app.py --port 8778`，只连本 worktree 端口，不连 8765。用 `/api/agent/items`（带 `[agent]` 原因、幂等回执、history）在新建位置「耗材盒」下登记 5 条耗材样例，模拟耗材已入库；快照原有的「5000强力胶」（耗材分类，无备注）一并纳入。

**过程与结果**（`GET /api/consumables` 默认 `attention`）：

```text
summary: {"attention": 5, "expired": 1, "expiring": 1, "low": 2, "no_threshold": 1, "total": 6, "unverified": 0}
- 502 胶水:            status=['expired']      needs=['已过期']        reason=有效期 2026-08-01 已过期 69 天
- 紫外树脂:             status=['expiring']     needs=['临期']          reason=有效期 2026-10-25，还有 16 天
- 3D 打印 PLA 1.75mm:  status=['low']          needs=['补货','防潮检查'] reason=估计余量 0.3 卷，低于阈值 1 卷
- 焊锡丝 0.8mm:        status=['low']          needs=['补货']          reason=估计余量 0.5 卷，低于阈值 1 卷
- 5000强力胶:           status=['no_threshold'] needs=['设置阈值']       reason=耗材尚未设置补货阈值
```

`filter=all` 时额外返回余量充足的「热缩管套装」（`status=['ok']`），说明清单默认只报需关注的条目。

**F2 联动**：对「焊锡丝」执行买前查重——同款命中 `焊锡丝 0.8mm（0.5 卷，估计）`；近似物列出同二级分类的紫外树脂、502 胶水、3D 打印 PLA、热缩管套装、强力胶。据此结论是「已有同款但余量低于阈值 → 补货」，并把近似物标为需核对参数。

**余量更新与审计**：对「焊锡丝」用 `PUT /api/items/<id>`（`[agent] 盘点焊锡余量：用户口述还剩约 0.2 卷`）把估计值从 0.5 改为 0.2，版本 1→2，产生最新 history（id 50）；再次查询清单，其 `reason` 变为「估计余量 0.2 卷，低于阈值 1 卷」。整个过程走既有幂等回执与 history，无新增写接口。

**测试**：`.venv/bin/python -m pytest -q` → 667 passed, 1 skipped；`node --test tests/` → 28 passed。

### 7.3 已知局限

- 备注解析是宽松匹配，写错格式会静默不生效；原型靠测试和工具描述约束格式，长期应迁到结构化字段。
- 「余量」目前是单值估计，不记录「每次消耗了多少」的流水；真正的消耗流水属于 F7 的库存变动表，本原型不涉及。
- 临期窗口固定默认 30 天，不同耗材（树脂 vs 电池）可能想用不同窗口；结构化后可按条目配置。
- 场景在快照上模拟入库，不代表真实耗材已入库；实际价值要等用户把焊锡、耗材、电池等拍进库后检验。

## 8. 和 F10（#37 位置巡检）的关系

Issue #37 的 F10 位置巡检解决「系统记录和实物对不上」。两者是不同轴：F6 管「量够不够 / 会不会过期」，F10 管「东西在不在该在的位置」。巡检时顺带确认耗材余量是自然的组合——F10 的逐件打勾可以顺便触发 F6 的余量更新，共享 `update_item`，但原型阶段各自独立，不合并流程。

## 9. 需要用户确认

1. 备注约定（`补货：` / `有效期：` / `防潮`）是否够用，还是一开始就要结构化字段。
2. 临期默认窗口 30 天是否合适；不同耗材是否要不同窗口。
3. 是否接受「防潮不进定时提醒、只进待办清单」的处理。
4. 是否要现在做前端补货页，还是先用 agent 版观察使用频率。
