# 位置巡检盘点（F10）

2026-10-09，Issue #37。功能提案见 [proposals.md](proposals.md) 的 F10。用户确认沿用巡检流程，待查单独成清单，周期按下面的规则。交互原型在 [static/prototypes/audit/index.html](../../static/prototypes/audit/index.html)（内存数据，手机 390px）。正式勾选界面并入正在进行的前端重做，按这个原型的步骤来做。

## 结论

巡检是一次对**一个位置**的在位确认，不是删改库存，也不是识别。调用方提交「在 / 不在 / 多出来」，服务端在同一个事务里核对清单、记下待查、有照片才入库，并留下可重放的回执。不在场不删除、不改实物状态。

周期由服务端计算，调用方不传间隔：

- 默认 **90 天**。
- 该位置在 **30 天内**发生 **5 次及以上**物品变动时，缩短为 **30 天**。一次变动是：物品在此新建、从别处搬入、或从这里搬出。原地改名称或备注不算。
- 到期看**现在**的变动次数，不锁死在上次巡检写下的间隔上。上次写下的间隔留在 `location_audits.interval_days`，作为当时的记录。
- **未定位**和**随身 / 在用**不参加巡检，也不出现在待巡检列表。没有推送。`GET /api/audits/due` 供人问「哪里该巡检了」。

待查清单是全部未关闭的「找不到」。在别处找到时，`POST /api/audits/findings/:id/place` 一次更新位置并关闭这件物品上所有未关闭的待查。超过 **180 天**（严格大于）仍未找到的，清单带确认提示，不自动改状态。

使用频率在巡检时顺手记，可以跳过。不记录上次使用时间。提交结果里的闲置候选是：仍在这个位置、频率为「很少」或「没用过」、并且入库已满 **90 天**的物品。保留、送人、卖掉、丢弃都要另一次确认后才写入。

抽屉全景照片对照应有清单，留到位置数据可信、而且 #3 / #8 能稳定看清一格里的多件物品之后。

## 方案比较

| 方案 | 做法 | 能回答什么 | 不采用的原因 |
| --- | --- | --- | --- |
| A. 只写 skill，复用 `update_item` | 把「待查」写进备注或 `condition` | 流程能演 | 待查不是实物状态。写进备注会和用户的话混在一起，也没有巡检记录和到期日。撤销只能逐条翻 history |
| B. 抽屉全景，视觉模型对照 | 提案里的 agent 最小版本：拍一张格子，列出看到的、没看到的、多出来的 | 少点几次 | 试跑前 43 条里，抽到的「家里」4 件照片数都是 0，模型无从对照。一格里多件相似物品的准确率提案自己也标了要验证。确认之前不能改数据，最后仍要一份清单 |
| C. 现在就做位置页「盘点」模式 | 扫码后逐件打勾，顺手拍照 | 手机上顺 | 界面成本高于这一轮要验证的规则。二维码已经能打开该位置（`/?location=`） |
| D. 一次巡检命令（推荐） | `GET` 计划 + `POST` 提交，外加撤销。MCP 和 skill 只做薄适配 | 四个问题都能落在数据上 | 比 A 多两张表和两个接口。规则只在这一处 |

D 的接口窄：调用方不传版本。清单和当前位置对不上时返回 `409 audit_stale` 和当前物品编号，而不是让调用方自己做版本比较。物品新建仍走现有的 `transaction_item`（幂等回执、版本、history），巡检模块不复制这套规则。

## 逐条回答

### 巡检流程

1. **打开位置**。扫码沿用现有二维码，链接是 `/?location=<位置 id>`，前端会把找东西筛到这个位置。也可以按名称选。id 在改名、改上级之后不变（#29）。
2. **读计划**。`GET /api/locations/:id/audit` 只列出**直接**放在这个位置、且状态不是 `disposed` / `incoming` 的物品。子位置单独巡检，计划里只给出它们的 id 和条数，避免把整柜和每一格混成一张清单。
3. **逐件确认**。每件不是 `present`（在）就是 `missing`（不在）。可以附一句备注，例如「记录是一件，看到两件」。备注不改数量。同一行可以带使用频率：`often` / `sometimes` / `rare` / `unused`，或者中文「常用 / 偶尔 / 很少 / 没用过」。不传或传 `null` 表示这次跳过，不会把已有频率清掉。没有「上次使用时间」。
4. **多出来的另列**。不塞进应有清单。
5. **人确认后一次提交**。`POST /api/locations/:id/audits`。
6. **顺手拍照**。多出来的物品把已经上传的实拍预览编号放进 `extras.photos`，同一次提交里入库。已有物品这次不补照片：补拍仍走现有编辑，避免一次巡检里夹进另一条物品 history，撤销时分不清。计划上的 `photo_count` 告诉调用方这件还没有照片。

未定位、随身 / 在用直接拒绝。未定位不是一个能走过去的地方；随身物品按 [CONTEXT.md](../../CONTEXT.md) 本来就不追踪去向。

### 不在的物品，和多出来的物品

不在只产生一条 **待查**（`open_findings.kind = missing`）。物品仍留在原位置，`condition`、备注、版本和 history 都不变。待查不是 `disposed`：人还没决定它是找不到、被拿走，还是记错了位置。

下一次这个位置把该件标为在，待查关闭。如果在此之前物品已经被移走或标成已处理 / 待到货，它不再属于这张清单，这次提交会把那条过期待查关掉（结果里的 `stale_finding_ids`），物品本身仍不改。

多出来的分两档：

- **有 1–8 张已上传实拍**：在同一事务里新建物品。身份 `pending`，数量未知，位置就是正在巡检的位置，history 原因就是这次巡检的原因。不自动排队识别，避免一次盘点打出多路视觉调用；照片已经在，之后用现有识别。
- **没有照片**：只记「待拍照」（`extra_pending`），不建档。下次提交带同一个 `observation_id` 和照片，才入库并关掉这条。没有照片就不能成为物品，这条和「新建库存必须有照片」是同一条规则。

两条都不删除任何旧记录。

### 巡检记录和提醒周期

每次成功提交是一行 `location_audits` 加若干 `location_audit_lines`，并用现有 `operations` 表记下回执。相同 `operation_id` 和相同内容返回当时的结果，并带 `X-Inventory-Replayed: true`。同一个编号换了内容返回 409，文案沿用回执助手已有的「已用于其他内容」，不再单做一套错误码。

提醒周期按上面的规则计算，请求里若带 `interval_days` 或其他未声明字段，返回 `400 audit_invalid`，不写库。计划返回 `next_due_at`、`due`、`due_reason`、`interval_days` 和 `change_count`：

| `due_reason` | 含义 |
| --- | --- |
| `never` | 这个位置还没有未撤销的巡检，打开时就该盘 |
| `scheduled` | 还没到下次 |
| `overdue` | 过了 `next_due_at` |
| `not_auditable` | 系统位置，不参加提醒 |

没有推送、没有后台定时任务。问「哪里该巡检了」时读 `GET /api/audits/due`，只含到期或从未巡检的可巡检位置。待查和待拍照即使还没到期也会出现在该位置计划的 `open_findings` 里。全局待查清单只含 `kind=missing` 且仍开着的行。

找到并归位：

- 目标位置必须存在，且不能是未定位。随身 / 在用可以，结果带 `placed_carry`，因为之后不再巡检它的在位。
- 位置有变化时，走现有的物品更新（版本、history、回执）。位置没变时只关待查，不写物品 history。
- 同一件上若有多条未关闭的待查，一次全部关闭。
- 物品已是 `disposed` 时拒绝，不自动恢复。
- 打开超过 180 天的待查带 `needs_confirmation` 和 `confirmation_hint`。这只是提示。

回执 kind 为 `location_audit.record`、`location_audit.revert`、`location_audit.place`、`location_audit.idle`。哈希是 ADR-0002 的 `v2:`，只覆盖声明过的字段，不含 `operation_id`。频率没填时不进入提交哈希，因此「不填」和「这次跳过」与改规则之前的回执一致。PR #22 的 `inventory.operations.apply` 尚未进入 main，所以仍由 `operation_receipts.replay` 写入现有 `operations` 表；管线合并后应改走 `apply`，不要在这里再长出一套。

只能撤销**该位置最近一次**未撤销的巡检。撤销会：把这次新建、且版本仍为 1、状态仍不是已处理的物品标为 `disposed`（保留照片和 history，不物理删除）；把这次改过、且当前频率仍是这次写下的值的物品恢复成写下之前的频率；重新打开这次关掉的待查或待拍照；把这次自己的行记为作废。新建物品已被另行修改，或频率在巡检之后又被改过，返回 `409 audit_revert_conflict`，不部分撤销。

### 使用频率和闲置候选

这是 Issue #34 并进巡检之后的规则，不是另一份月报。#32 的分类属性还没落地，使用频率又是每件物品都有的一档，所以它是 `items.usage_frequency` 这一列，不写进备注，也不解析导入原文里的「高 / 中 / 低」。

| 写入 | 行为 |
| --- | --- |
| 这次没填 | 不写物品，不产生 history |
| 和当前值相同 | 不写物品 |
| 换了一个档 | 走现有的 `transaction_item`：版本、history、回执。原因就是这次巡检的原因 |

闲置候选只出现在提交结果和该位置计划的 `idle_candidates` 里，规则只在服务端：

- 频率是 `rare`（很少）或 `unused`（没用过）。常用和偶尔不是闲置。没填频率也不是。
- 入库已满 90 天（`created_at` 到现在的整天数）。刚入库就标「没用过」的，先不进名单。
- 这次仍算在这个位置：标成不在、或已有未关闭待查的，不进名单。已处理和待到货本来就不在应有清单里。
- 不按分类过滤，也不用最后修改时间或购入日期代替频率。

候选上的四个动作要另一次 `POST /api/audits/idle`，不能夹在巡检提交里：

| `action` | 库存状态 | 备注 |
| --- | --- | --- |
| `keep` 保留 | 不变 | 替换或追加一行 `复盘：YYYY-MM-DD 保留`。日期取这次写入的 UTC 日期 |
| `give` 送人 | `disposed` | 替换或追加一行 `处置：送人` |
| `sell` 卖掉 | `disposed` | `处置：卖掉` |
| `discard` 丢弃 | `disposed` | `处置：丢弃` |

同一类备注已有时替换那一行，其他文字保留。不新增状态值。已处理的物品再选动作会得到 `409 idle_already_settled`，要改去向先撤销上一次。不够资格的是 `409 idle_not_candidate`。未定位和随身 / 在用不能当处置发生的位置。

这次写入同样走 `transaction_item`，返回 `history_id`。撤销用现有的物品撤销，把状态和备注恢复到写下之前；不物理删除。

### 和 #28、#29 的关系

**#28 补全建议**管的是「这件东西的信息全不全、该补拍哪个角度」。巡检管的是「记录里说在这个位置的东西，现在还在不在」。一件物品可以在，同时没有照片、身份也还没确认。计划把 `photo_count` 和 `identity` 带出来，调用方可以提一句「在，但还没照片」，不在巡检里生成拍摄清单，也不因为信息不全就拒绝巡检。补拍、改身份仍走 #28 和现有编辑。

**#29 位置管理**提供稳定 id、改名、改上级、归档和空位置删除。巡检依赖这些，不重复做：

- 二维码和巡检都用位置 id。改名、移动层级后，旧标签打开的仍是同一次巡检历史。
- 归档位置可以巡检，结果里带 `location_archived` 警告。巡检不取消归档，也不隐藏已有物品。
- 巡检不删除、不归档位置。盘完如果位置空了，删不删仍由 #29 决定（有物品、历史或子位置时本来就删不掉）。
- 巡检记录**不**算进 #29 的删除阻塞。空盒不会因为曾经盘过一次就删不掉。位置删除后，计划接口 404；巡检行留在表里。
- 系统位置的身份仍只由 #29 的两个固定 id 决定。

和 F1 的关系：试跑时未定位有 38 条，其中 34 条不是已处理或待到货，但这个位置不能巡检。巡检不代替归位。先把东西放到具体格子里，这个格子才值得盘。

## 影响

### 数据

新增两张表。`items` 增加可空列 `usage_frequency`（`often` / `sometimes` / `rare` / `unused`）。`condition` 的取值不变。旧库在巡检模块安装时补上这一列。

- `location_audits`：一次巡检的位置、原因、间隔、完成时间、撤销时间、四项计数。
- `location_audit_lines`：在、不在、已入库的多出物品、待拍照。待查和待拍照的 `status=open`，被之后的巡检关掉时记下 `resolved_by`。

新建物品的 history 原因是巡检原因。经 MCP 提交时，原因带 `[agent]` 前缀。已有物品只在频率真正变化，或之后确认保留 / 送人 / 卖掉 / 丢弃时写 history。只标在或不在、并且跳过频率时，不写物品 history。

### 接口

只新增路由。已有的巡检响应只增加字段：计划里的 `usage`，以及提交结果和计划里的 `idle_candidates`。旧客户端可以忽略。

| 方法 / 路径 | 行为 |
| --- | --- |
| GET `/api/locations/:id/audit` | 计划。系统位置返回 `auditable: false`，而不是 404 |
| GET `/api/audits/due` | 待巡检位置。不含未定位和随身 / 在用 |
| GET `/api/audits/findings` | 待查清单。超过 180 天的条目带确认提示 |
| POST `/api/locations/:id/audits` | 提交。要 `operation_id`、非空 `reason`、`lines`；`extras` 可选。不接受 `interval_days` |
| POST `/api/locations/:id/audits/:audit_id/revert` | 撤销最近一次。要 `operation_id` 和非空 `reason` |
| POST `/api/audits/findings/:id/place` | 找到并归位。要 `operation_id`、`location_id`、非空 `reason` |
| POST `/api/audits/idle` | 确认一条闲置候选。要 `operation_id`、`item_id`、`location_id`、`action`（keep / give / sell / discard）、非空 `reason` |

写操作错误码：`audit_invalid`、`audit_not_auditable`、`audit_stale`、`audit_observation_used`、`audit_not_latest`、`audit_revert_conflict`、`audit_finding_closed`、`audit_place_conflict`、`idle_not_candidate`、`idle_already_settled`。照片不合法时沿用现有「照片尚未上传完成」等文案，并且整次提交回滚，不会留下半条巡检。

### MCP

`get_location_audit`、`list_due_location_audits`、`list_missing_findings` 只读。`record_location_audit` 提交或撤销，`place_found_item` 归位，`decide_idle_candidate` 确认闲置候选。写工具要非空 `request_key`：同一次的重试复用，下一次换新值。原因经 `reason_text` 加上 `[agent]`。撤销仍用 `record_location_audit` 的 `revert_audit_id`。闲置决定的撤销用返回的 `history_id` 调 `revert_change`。这些工具不接收文件。照片继续走 `/api/photos`。skill 见 [.agents/skills/location-audit/SKILL.md](../../.agents/skills/location-audit/SKILL.md)，「哪里该巡检了」和「待查清单」也写在 [inventory-assistant](../../.agents/skills/inventory-assistant/SKILL.md)。

### 前端

正式的找东西和位置页没有改。二维码仍打开 `/?location=<位置 id>`。可点的手机原型是独立页面 [static/prototypes/audit/index.html](../../static/prototypes/audit/index.html)：内存假数据，不请求接口。步骤是扫码或选择位置、逐件确认在 / 不在 / 待定、可以跳过的使用频率、为多出来的物品补拍并登记、提交小结并处理闲置候选、进入待查清单、在别处找到后归位。正式界面以后只调用上面的接口。

## 附录：原型试跑（规则确认之前）

下面这次试跑发生在周期改为服务端计算之前。当时请求可以自带 `interval_days`。数字只说明当时的快照，不作为现在的接口样例。

试跑写在本 worktree 的 `data/` 快照上，HTTP 只访问 `127.0.0.1:8776`（`.inventory.env` 的 `INVENTORY_PORT`）。没有连接 `127.0.0.1:8765`。

进程用 `create_app(..., start_workers=False)` 听在 8776，因此不会把试跑用的合成照片送去识别，也不会把快照里已有的运行中任务重新排队。写入前把 `inventory.sqlite3` 复制到 `data/backups/before-location-audit-20261009.sqlite3`。

场景选「家里」（`94be8dfd-30e0-51cd-be1c-903945ed5fec`，短编号 `OLD-94BE8D`）。这是快照里除未定位以外条数最多的位置，直接放着 4 件：5000强力胶、刺绣老北京布鞋、星空纹牛仔裤、洛奇咖啡杯。四件的 `photo_count` 都是 0，身份都是待确认。计划在提交前是 `due_reason=never`。

未定位的计划返回 `auditable: false`，`resident_count` 34，`due_reason=not_auditable`，原因是「未定位不是一个能走过去的地方。先把物品归到具体位置，再按位置巡检。」

用户的确认是按这个场景模拟的：牛仔裤标为不在，另外三件在；多出来的「墙钩」没拍照，「备用胶带」用一张 80×60 的合成 JPEG 入库。先故意只提交牛仔裤一件，确认服务端拒绝并且不写库。

少交一件的响应是 HTTP 409，`code=audit_stale`，`expected` 里仍是原来的 4 个编号。随后的正式提交：

| 项 | 结果 |
| --- | --- |
| 请求 | `POST /api/locations/94be8dfd-30e0-51cd-be1c-903945ed5fec/audits`，`interval_days` 90，原因以 `[agent] 位置巡检：试跑「家里」` 开头 |
| 首次响应 | 201，巡检 id `bbd83fbb-8637-4f61-af1e-ab5187a81611` |
| 计数 | 在 3，不在 1，新建 1，待拍照 1 |
| 下次到期 | `2027-01-07T07:45:50.564082+00:00`（完成时间加 90 天） |
| 同一请求再发 | 200，`X-Inventory-Replayed: true`，正文与首次相同 |
| 星空纹牛仔裤 | 版本保持 2，状态 `untested`，备注仍空，history 仍是 1 条 |
| 待查 | `open_findings` 里牛仔裤 `still_here: true`，备注「格子里没看到这条裤子」 |
| 墙钩 | `intake=pending_photo`，`observation_id=367c0934-19b4-5a15-a220-4d9b85c7a498`，物品表没有这一条 |
| 备用胶带 | 新建 `bd804a70-2270-5c9d-8a48-0df69028aec3`，位置仍是家里，身份待确认，数量未知，状态 `untested`，1 张合成照片。history 只有上面那句 `[agent]` 原因。识别任务为空 |

然后撤销这次巡检，原因 `[agent] 撤销试跑巡检`。首次 200；同一 `operation_id` 再发一次仍是 200，且 `X-Inventory-Replayed: true`。备用胶带变为 `disposed`，history 新增撤销原因，照片还在，没有物理删除。牛仔裤的待查和墙钩的待拍照都作废，`open_findings` 为空。计划回到 `due_reason=never`，应有物品仍是原来的 4 件。`recent[0].status` 为 `reverted`。

试跑结束后快照比备份多这些残留，都是撤销本身要留下的审计，不是未关闭的待查：

- 物品 44 条。多出来的是已处理的「【巡检原型试跑】备用胶带」（版本 2）。
- 一条状态为 `reverted` 的巡检，四条清单行都是 `void`。
- 合成照片的原图是 `data/photos/c6af1041c038ac0e7c1ea0ef0e0318618c3c3ac9eb0b9ffbcf9af206e1cecf47.jpg`。预览编号是同名的 `.preview.jpg`，预览任务状态为 `queued`，预览文件还没生成，因为这次进程没有启动后台线程。没有识别任务，所以没有请求云端模型。以后这个 worktree 正常启动时，只会在本地补这张预览。

备份是 `data/backups/before-location-audit-20261009.sqlite3`（43 条物品）。`data/` 不进 Git。
