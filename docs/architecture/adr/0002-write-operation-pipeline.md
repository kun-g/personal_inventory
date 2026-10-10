# ADR-0002 统一写操作管线：回执、版本、history、actor、撤销

> 2026-10-10 #58：项目域已下线；通用 MoveStock、stock_item_events 和 stock_transfers 保留在物品域。`inventory/migrations/remove_projects.py` 沿用现有幂等迁移模块，在启动改 schema 前自动备份并事务删表，提供独立 dry-run；完整版本迁移 runner 仍未实现。见 [迁移说明](../../features/stock-moves.md)。

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 5 节；[target.md](../target.md) 迁移第 3、4、11 步

## 背景

### 为什么需要幂等与操作回执

同一个写请求会被提交不止一次：手机在弱网下上传超时后重试；MCP 客户端或 agent 等不到响应就重试；后台任务在进程重启后重新执行。重试本身是正确的做法，但如果服务端每次都执行，就会重复入库、重复写 history。

本文采用软件工程的标准做法：**幂等键 + 操作回执**。

- **幂等键**（idempotency key）：客户端为每个写操作生成一个 `operation_id`，重试时沿用同一个编号。
- **操作回执**：服务端在执行成功的同一事务里，把这次执行的结果按 `operation_id` 保存到 `operations` 表。同一编号再次提交时，直接返回保存的结果，不再重复执行。

这不是事件溯源意义上的「重放」：系统不保存事件流，也不通过重新执行历史操作来重建状态。回执只是「这个编号已经做过、当时的结果是什么」的记录。下文的 `replayed` 字段沿用现有的 `X-Inventory-Replayed` 响应头命名，含义是「本次返回的是已有回执，没有新写入」。

### 现状

「`BEGIN IMMEDIATE` → 查 `operations` 回执 → 比较 kind 和哈希 → 版本检查 → 写入 → history → 写回执」这段流程现在有五份：`app.transaction_item`、`batches.save`，以及 PR #7 `agent_api.py` 的三处。每份的细节不同：

- 哪些字段参与哈希不明确，目前是整个请求体（包括 `operation_id` 自身和客户端附带的任意字段）。
- 同一 `operation_id` 再次提交时返回首次执行的结果，但不标记这是已有回执。撤销之后用同一编号再次提交旧的修改，返回撤销前的值（PR #7 评审第 7 条）。
- 「谁做的」写在 `reason` 字符串的 `[agent] ` 前缀里，撤销逻辑再解析这个前缀判断权限（PR #7 评审第 6 条）。部分写操作的原因被丢弃。
- 位置改名、Obsidian 导入、手动整理、批次重试没有回执，也没有 history。
- 撤销只存在于 PR #7 的 agent 端点。

## 决策

在 `inventory/operations.py` 提供唯一的写操作管线，服务函数用装饰器声明：

```python
@operation('item.update', versioned=True, target='id')
def update_item(ctx, cmd): ...
```

管线负责：

1. **事务**：整个服务函数在一个 `BEGIN IMMEDIATE` 中执行；抛错即回滚。
2. **回执**：命令带 `operation_id` 时，先查 `operations`。
   - 命中且 kind、目标、**规范化后的命令内容**都相同：返回当时的结果，并加上 `replayed: true` 和 `replayed_at`。
   - 命中但内容不同：`DomainError('operation_reused')`。
   - 未命中：执行后写回执。
   - 哈希只基于命令对象中声明过的字段（ADR-0007 的 schema），不含 `operation_id` 本身。
3. **版本**：声明 `versioned=True` 的操作，命令必须带 `version`，不符时 `DomainError('version_conflict', details={'current': n})`。
4. **history 与 actor**：`ctx.record_history(target, before, after, reason)`。`history` 表新增 `actor`（`web`/`mcp`/`cli`/`worker`）和 `operation_id` 列（迁移，ADR-0005）。`reason` 只放人写或系统生成的原因，不再拼前缀。
5. **撤销**：`item.revert`（由 PR #7 的实现收编）作为普通写操作提供给所有入口：恢复某条 history 的 `before` 快照；对「新建」的撤销是标记 `disposed` 而不是删除。是否允许撤销依据 `actor` 和操作类型判断，不解析字符串。

适用范围：所有修改库存、位置、批次的操作。位置改名补上版本、history 和回执（`locations` 表增加 `version` 列）。Obsidian 导入每条写 history（actor `cli`）。

**存量数据**：既有回执的 kind（`create`、`edit`、`batch_commit`）保持不变；新 kind 采用 `领域.动作` 命名。既有 history 的 `actor` 迁移时填 `web`，以 `[agent] ` 开头的填 `mcp`。

### actor 的审计语义（写管线迁移补充）

actor 是**审计标签，不是安全边界**。当前是单用户应用，网页和 MCP 共用登录会话及同源校验；已登录的用户可以选择任一入口。第 11 步（#74）后，HTTP 通过 `X-Inventory-Actor: mcp` 声明 MCP；请求头值先去首尾空白并转小写（#79），未提供或归一化后不是 `mcp` 时为 `web`，不会接受 `cli` / `worker` 身份。本地维护命令和后台任务分别使用 `cli`、`worker`。浏览器保持既有的 `X-Inventory-Client: web` 同源写入标记，MCP 同时发送该标记和 actor 头。actor 不能证明请求来自独立的 agent 身份。

MCP 与视频批次调用普通端点。四种历史命令（创建物品、收批次、选择候选入库、识别）在同一处理函数内按 actor 选择原请求与回执语义；kind、哈希和重放状态保持兼容。`/api/agent/*` 保留一个版本作为 deprecated 转发，固定 `mcp` actor，优先于客户端自报头；`operation_http.context()` 不再检查路径。操作回执可从 `/api/operations/<operation_id>` 查询，旧查询别名保留。迁移期的 `[agent] ` 原因前缀仍由 `actor=mcp` 添加。

回执匹配不区分 actor，命中后在当前命令的领域校验前返回历史结果，因此回执只用于幂等恢复，不能当作授权依据。

属性不能自标 user/confirmed 等规则仍仅针对 MCP actor；默认打码与显式 reveal 的既有语义保留。MCP 两种传输的共享 HTTP 客户端固定发送 mcp，工具输入或单次请求头不能改成 web，旧别名也不能用头降级。直接持有库存会话的 HTTP 调用者仍能对普通端点省略/改写 actor 头来自称浏览器：迁移前的同一调用者可以把 `/api/agent/*` 换成普通路径实现同样绕过，原本就没有身份隔离。根据 actor 判断某类记录能否撤销属于业务约定，并不提供网页与 MCP 之间的权限隔离。如果以后需要不同权限，应另外引入 agent 令牌及独立授权检查，不能把入口路径、actor 字段或原因前缀当作认证凭证。

## 备选方案

1. **只抽一个 `replay()` 辅助函数**（PR #7 评审第 9 条的最小方案）。能消除回执代码的复制，但版本检查、history、actor 仍然各写一份，下一个入口还会漏。
2. **事件溯源**：所有变更记成事件，状态由事件重建。撤销和审计更自然，但需要重写全部读路径和存量数据；对 43 条库存过度，见 ADR-0010。
3. **用数据库触发器写 history**。保证不漏写，但 actor 和原因无法从触发器拿到，history 的 before/after 需要应用层的序列化（照片 JSON 解析），测试和调试也更难。
4. **保持 `[agent]` 前缀约定**。零成本，但审计主体是可伪造的自由文本，查询和撤销规则都要解析字符串。

## 后果

- 收益：五份样板变一份；所有写操作具备相同的幂等、版本、审计语义；命中已有回执时可识别；撤销对所有入口可用。
- 成本：`history` 加两列、`locations` 加一列（迁移）；`batches.save` 和 `agent_api.py` 改写为调用管线；回执哈希规则变化需要处理「新旧哈希」兼容（只影响迁移前已存在、迁移后又被同一编号再次提交的回执，可在比较时接受旧哈希）。
- 风险：装饰器隐藏了事务边界，开发者可能在服务函数里做慢操作（例如调模型）而长期持有写锁。对策：`inventory/AGENTS.md` 写明「写操作内不做 I/O 等待」，并由任务机制（ADR-0004）承接慢操作；测试检查服务函数不调用模型。

## 对 Agent 的影响

### 开发层

- 新增一个写操作只需写校验和写入本身，不写事务、回执、history 样板；漏掉检查的可能性从「每个入口一次」降到「一次」。
- 规则写在 `operations.py` 的 docstring 和 `inventory/AGENTS.md`，评审时可以直接对照。

### 操作层

- 任何写操作都可以安全重试：同一个 `operation_id` 不会重复写入；`replayed: true` 告诉 agent「这次没有新写入，当前状态请重新读取」。
- `version_conflict` 带上当前版本号，agent 可以重新读取后决定是否重做。
- 每条变更都能查到 actor 和 `operation_id`，agent 可以找回自己做过的修改并撤销，不会误撤用户的手工修改。
