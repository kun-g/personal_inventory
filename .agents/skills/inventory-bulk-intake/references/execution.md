# 增量执行与累计回执

## 准备一次实际写入

先执行只读增量查询（其余文件参数与启动命令一致）：

```sh
.venv/bin/python scripts/inventory_review/server.py --review-dir artifacts/my-review --pending
```

它输出未处理或与最后回执不同的标注，已关联 item_id 的新标注标为 `update`，首次确认 new 标为 `create`，其余标为 `review`。这只是差异清单，**不是直接执行计划**：逐项核对 choice、备注、照片、位置、分类及数量规则。仅改框、分类建议或备注中的疑问不构成未获授权的库存变更。`--pending` 可以为空而待补拍清单仍非空；页面“待处理”继续显示 reshoot、split_pending、failed。

冻结这一轮 `source_revision`、`source_answers` 和 `source_manual` 到本机文件。保存一个执行 journal，至少记录 `review_id`、确认的操作类型、目标 item_id（若有）、完整 MCP 参数及固定 `request_key`。**第一次调用之前落盘**，同一逻辑创建的 request_key 跨页面修订和网络重试保持不变；已发起但未拿到回执的创建，先用该参数/键重试确认结果，再处理后来修改，不能改名换键再创建。记录备份文件和 SHA256；写真实库存前用项目 `manage.py backup` 对正确主 checkout 做备份，开发验证只用隔离库存。连接端口从目标 checkout `.inventory.env` 解析，不利用工具的 loopback 页面端口猜库存地址。

## MCP 操作

读取结果时用同一种外层，不要把不同工具的包装套在一起。

- 返回单个对象的工具（`get_item`、`update_item`、`create_item`、`commit_candidates`）只有一个 text 内容块，JSON 就是这个对象，并同时放在 `structuredContent`。解析这一份。
- 返回列表的工具（`search_items`、`list_locations`、`list_review_queue`）每个元素单独占一个 text 内容块。逐块解析再组成列表。`structuredContent.result` 才是包好的数组。不要把第一块当成整份列表，也不要把多块文本拼成一个 JSON。
- `get_item` 的对象是 `{item, history, recognition}`。名称、型号、位置、数量、精度、单位和照片在 `item` 上，例如 `item.photos`。历史在同级的 `history`，最新一条在前，撤销编号是 `history[0].id`。不要读 `item.history`，也不要把这一层当成写入工具的返回。`recognition` 不提供 history 编号。
- 写入工具的对象是 `{operation_id, result, replayed}`。`result` 是物品本身，字段在顶层，没有再包一层 `item`，也不含 history 编号。`replayed: true` 只表示拿到的是原回执。
- `get_photo` 只有一个 image 内容块，没有 JSON。`get_showcase_image` 先是一个 text 元数据块（`kind`、`label`、`source_url`、`fallback`，同样在 `structuredContent`），后面才是 image。不要把图片块当 JSON，也不要只读文本块就忽略图片。
- 错误是 `isError: true`。JSON 在 text 块和 `structuredContent`，包含 `error`、`code`、`retry`。

```json
{"item": {"name": "杯子", "photos": ["预览照片ID"], "location_id": "位置ID", "quantity": null, "precision": "unknown", "unit": ""}, "history": [{"id": 123}], "recognition": {}}
```

```json
{"operation_id": "操作ID", "replayed": false, "result": {"name": "杯子", "photos": ["预览照片ID"]}}
```

列表工具则是多个 text 块，例如第一块 `{"id":"…","name":"杯子"}`、第二块 `{"id":"…","name":"另一件"}`，而 `structuredContent` 为 `{"result":[…]}`。

- 新物品：存在应用批次时，用其准确候选 ID 调 `commit_candidates`，只选本轮已确认项；已确认同图另一实物按 MCP 契约传 `separate_candidate_ids`。独立素材用 `create_item(photos, location_id, reason, fields, request_key)`，照片必须是该对象的原始来源图、1–8 张，身份默认 pending。不把组数、框数量或同图物品数写成 quantity。位置空缺使用库存现有“未定位”位置 ID；数量缺失按分类 skill 的未知规则保持未知，单位如果领域写入要求但用户未给且现有规则无法确定，则该项留待确认。核对文件中的空值不被改写成补造值。
- 已有同一件：先 `get_item`，用 `item` 里的已有字段和用户已确认差异逐字段比较。无差异只核实关联；有差异只把确认的字段交 `update_item`，不再次 `create_item`，不顺便改数量/身份。已处理候选后来选“新物品”也优先指向先前 item_id；若用户实际要表达另一个实物，另建新候选让用户确认，原关系保留。
- 忽略：不写库存。读备注中的拆分、补充或更正意图；与忽略矛盾则保留原决定，建立空 choice 的拆分候选，并记 `split_pending`。备注为空或一致才记 `ignored`。不能用备注覆盖 choice 自动入库。
- 补拍：不写库存，保留具体补拍任务。已有 item_id 的后续忽略/补拍也不能删除原库存记录。
- 错误：单条内容冲突停止该项并保留请求、操作 ID，核实后处理；全局连接、磁盘或备份故障停止后续写入。连接中断不能被记录为成功，也不能被记录为确定失败后换键重建。

每次成功之后立即 `get_item`，用 `item` 比对实际名称、型号、位置、数量/精度/单位、照片与授权差异。history 编号取同级 `history` 的第一条 `id`，不要从 `update_item.result` 里找。无变更的已有确认可以不含 history ID。保存实际 item_id、operation_id、history_id 和结果，之后再处理下一项。若中断，先从 journal 恢复未确定的操作，确认它是否已执行，再继续。

## processing.json

新格式是 `{schema_version: 2, review_id, rounds: [...]}`，轮次只追加。每轮含唯一 `round_id`、`status`（applied/partial/failed）、`source_revision`、原始来源快照、逐项结果，及可选的备份路径和时间。原型累计顶层 `created/existing/ignored/reshoot/split_pending` 加 `rounds` 摘要会只读适配为一个历史轮；摘要不再次计算。原始 annotations 文件始终独立保存。显式未知 schema_version 拒绝读取和追加，不能当成空回执或原型格式。

追加文件示例（示例 item ID 应替换成 MCP 返回的真实 ID）：

```json
{
  "round_id": "round-20261011-01", "status": "partial", "source_revision": 3,
  "source_answers": {"C02": {"choice": "new", "name": "杯子", "precision": "unknown", "quantity": null, "unit": "件", "notes": ""}},
  "source_manual": [],
  "created": [{"review_id": "C02", "item_id": "实际库存ID", "name": "杯子", "operation_id": "实际操作ID", "history_id": 123, "quantity": null, "precision": "unknown", "unit": "件"}],
  "existing": [], "ignored": [], "reshoot": [], "split_pending": [], "failed": [],
  "completed_at": "2026-10-11T08:00:00Z"
}
```

每行必须出现在本轮 source 快照中；同一轮只给该行一种最终状态。仅把已执行并验证的记录列入 `created/existing`，失败和未确定状态放 `failed` 并说明，不借顶层 applied 推断成功。混合结果推荐用 partial；即使整轮写成 failed，created/existing 中自身未失败且带 item_id 的成功行也保留关联，顶层状态不能抹掉已知入库事实。修改已建项的后续回执用 `existing` 和同一个 item_id。实际结果累计按候选去重，后续失败不抹掉之前已入库事实；页面仍能显示标注待同步。

```sh
.venv/bin/python scripts/inventory_review/server.py --review-dir artifacts/my-review \
  --append-receipt artifacts/my-review/round-20261011-01.json
```

工具用文件锁和原子替换追加；相同 round_id + 相同内容幂等，编号相同但内容不同拒绝。已关联库存的候选再次列入 created 拒绝；不会修改 answers。工具不能证明某次 MCP 写入是否真实发生，真实性来自上面的 journal 与逐项 `get_item` 验证。服务端没有库存写入接口；刷新回执只读这份文件。

完成时分别给出实际入库/同步结果、待确认分歧、补拍条目。不要把“忽略了多少组”当作库存减少，也不要把“新建多少条库存份额”声称为实物总件数。
