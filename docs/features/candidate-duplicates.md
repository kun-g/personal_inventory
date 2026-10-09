# 候选重复核对与合并（Issue #17）

候选打开核对时调用重复查询。名称、型号经 Unicode 与大小写归一后算字符串相近度；照片使用本地 dHash 与平均颜色比较，共用照片 ID 得满分，平坦图或缺失预览不作为图像证据。三个权重分别为 0.40 / 0.35 / 0.25，仅对双方都有的信号归一，达到 0.72 才提示，按得分返回最多 10 条。图像指纹按路径、修改时间和文件大小缓存，读取不产生数据库写入，不调用云模型。

属性模式同时标有 `identity` 和 `mask` 的参数（当前为序列号）在服务端用原值比较。一致得 1 分，不一致不提示为重复；ISBN 表示版本而非独立实物，不直接判为同一件。响应中的属性值、证据与冲突取舍沿用属性打码。分类表和属性模式没有变化。得分是启发式提示，不保证跨角度识别，用户仍可以新建同款另一件。

## 合并规则

- `same_item`：数量、精度、单位、位置、状态及身份保持已有记录。
- `add_stock`：把已核对的散装数量加到原位置、同单位的份额。精确加精确仍精确；含估计则为估计；含未知则为未知，不把未知当零。单位和位置不同拒绝，新位置走新建份额。仍使用现有数量上下限。
- 照片显式给出保留清单，可以从已有照片和候选照片中取舍，合并后最多 8 张，允许删空。删除的是关联，历史与原文件保留。
- 名称、型号、分类、备注补空；冲突默认已有值，也可逐字段选择候选值。能力取并集，参数补空、冲突按取舍；保留事实来源与置信度，最终文档按已有属性模式验证，跨分类不静默丢属性。
- 合并只接受服务器中现有、未入库的候选；修改候选先保存草稿。批次、物品、属性三个版本必须与核对的预览一致。待整理任务运行中拒绝写入。
- 物品编辑复用项目预留/占用守卫。照片、属性、数量、候选关联、history 和操作回执都在同一 `apply` 事务中，任一失败全量回滚。

候选以 `saved=true`、`merged_into` 和 `merge_id` 标明已合并，保留原候选资料。`candidate_merges` 保存批次、候选、目标、物品/属性历史编号和版本；不复制属性原值。物品 history 记来源批次和候选，带 actor 与 operation_id。新表通过追加迁移建立，属主登记为批次域。

撤销恢复物品和属性的 before 快照，并将原候选放回待核对。要求物品和属性仍是合并后的版本；后续修改、领用等变化会拒绝覆盖，后续预留若导致数量低于守卫下限也会拒绝。普通物品或属性快照撤销不能跨过合并或合并撤销，以免只恢复一半。每次撤销仍是带回执的新操作。

## HTTP 与 MCP

| 方法 | 路径 | 参数 / 结果 |
| --- | --- | --- |
| GET | `/api/batches/:bid/candidates/:cid/duplicates` | `{version,matches}`；`?item_id=...` 额外返回 `merge_plan`，含物品、属性版本、照片和冲突 |
| POST | `/api/batches/:bid/merge` | `operation_id,version,candidate_id,item_id,item_version,attribute_version,quantity_mode,photos,choices?,reason`；返回 `merge_id,item,history_id,attribute_history_id,attribute_version,version` |
| GET | `/api/candidate-merges/:id` | 合并记录与当前批次 version |
| POST | `/api/candidate-merges/:id/revert` | `operation_id,version,reason`；原子撤销合并 |

`choices` 以冲突的 `field` 为键，值为 `existing` 或 `candidate`；参数冲突使用 `attributes.<模式键>`。HTTP 写操作有对应 `/api/agent/` 路径和原有登录/同源保护。同编号同内容返回原回执并标 `X-Inventory-Replayed: true`，不同内容拒绝。

MCP 新增 `get_candidate_duplicates` 与 `merge_candidate`：前者是只读匹配及合并预览，后者将批次候选与已存在的库存组合写入，不能由只会创建记录的 `commit_candidates` 或只编辑物品字段的 `update_item` 表达。撤销复用 `revert_change(entity="candidate_merge", item_id=merge_id, history_id=0)`；合并和撤销均要求非空 `request_key`。合并工具要求传预览的三个版本，不在提交前替代理自动刷新版本。代理写合并前须按 [库存助理 skill](../../.agents/skills/inventory-assistant/SKILL.md) 复述具体方案并得到确认。

现有批次 commit 接口增加可选 `separate_candidate_ids`；只有本次选择的候选可声明为另一件实物，允许复用已关联照片。未声明时仍拒绝把全部已关联的照片重复入库。

## 最小前端

在核对对话框显示“疑似重复：xxx”及理由。合并对话框列目标、已有位置、数量处理与结果、保留照片复选框、冲突取舍；照片超过 8 张时需先取消勾选。进入合并前保存当前核对表单，成功后候选从待核对移出，在“已在库存”可以撤销合并。用户也可以忽略提示，或明确选择“作为同款另一件新建”。完整界面留给 #52。
