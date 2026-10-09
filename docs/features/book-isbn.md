# F11 书籍条码补全：原型与方案

2026-10-09，对应 Issue #38。功能来源 [proposals.md](proposals.md) 的 F11（排序第 7，成本 S，方式 agent + MCP）。本文逐条回答 issue 的问题，给出推荐方案和取舍，并记录在 worktree 数据快照上的试跑结果。

**这是原型，等待用户确认。** 原型形态是一份 skill：[.agents/skills/book-isbn/SKILL.md](../../.agents/skills/book-isbn/SKILL.md)。它通过 `inventory_mcp.py` 读写库存，没有改应用代码、没有加依赖、没有改数据库结构。

## 1. 要解决的问题

现有 7 本书只有书名（外加一个混装套装的名称），没有作者、出版社、ISBN，同名书和不同版本分不清。数据的粒度停在「名称相似」，而 CONTEXT.md 要求「精确型号、版本不同的物品分别管理」。书要能「找得到」，先要有身份。

## 2. 结论摘要

| 问题 | 推荐做法 |
| --- | --- |
| 怎么读 ISBN | 用现有多模态视觉读封底条码下方印刷数字 / 版权页，加 ISBN 校验位校验；本地条码解码（pyzbar / macOS Vision）留作后续可选加强 |
| 用哪个书目接口 | **Open Library 作合规主源**（无需密钥，限速 1 req/s），Google Books 作可选补充（需用户提供 API key），豆瓣只作人工核对、不自动抓取 |
| 结果怎么写 | 先出候选表，用户确认后 `update_item` 写入 `model` + `notes`，带 `[agent]` 原因、幂等 `request_key`、可 `revert_change` 撤销 |
| 和 F4 的关系 | 近期用 `notes` 文本约定；中期把作者/出版社/ISBN/版次做成结构化属性（键值表或 JSON 列），书籍 schema 作为 F4 的第一个实例 |

原型只做「读 ISBN（由 agent 视觉或用户手输）→ 查书目 → 候选确认 → 幂等写入」这一段，形态是 skill。**没有**做本地条码解码、服务端 lookup 接口和结构化字段——理由见第 6 节。

## 3. 逐条回答 issue 的问题

### 3.1 识别封底 ISBN 条码（照片或视频帧）

书的条码是 **EAN-13**，以 `978` / `979`（Bookland）开头，13 位数字本身就是 ISBN-13；旁边可能带 5 位 EAN 附加码（多为定价码，不是 ISBN 的一部分）。旧书是 ISBN-10，可加 `978` 前缀重算校验位转成 ISBN-13。

两种读法：

- **多模态视觉直读（推荐，先做）**：封底条码下方和版权页都印有人类可读的 ISBN 数字，版权页还有 CIP 信息（书名、作者、出版社）。现有 #3 云端视觉管道（`recognition.vision_json`，`POST /v1/messages`）已经能读照片文字，MCP 的 `get_photo` 也能把预览图直接给 agent 看。读出的数字**必须过 ISBN 校验位**，防止误读。
- **本地条码解码（后续可选）**：`pyzbar`/`libzbar`、`zxing-cpp` 或 macOS Vision 的 `VNDetectBarcodesRequest`（经 pyobjc 或 Swift 小工具）对静止图片解码更确定。代价是新依赖或平台耦合，且条码只给数字，仍需再查书目。当前不引入。

照片和视频帧同一套读法；#5 视频入库已讨论帧提取，视频场景留到 #5 复用。**当前快照里旧书都没有照片**，所以原型这一步实际由用户补拍封底或手输完成（见第 7 节）。

> 注意：封面图不是实拍，**不能**写进物品的 `photos` 字段（该字段只接受实拍上传的预览）。封面走展示图的「参考图」候选（第 5.4 节）。

### 3.2 公开书目接口：是否可用及使用条款

2026-10-09 实测：

| 来源 | 机器接口 | 认证 | 限速 / 配额 | 中文覆盖 | 封面 | 使用条款 / 风险 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Open Library** | `search.json?q=isbn:`、`/isbn/{isbn}.json`、Covers API | 无需密钥 | 默认 1 请求/秒；带 `User-Agent`+邮箱标识可到 3 请求/秒 | 英文好，中文参差（见下） | `covers.openlibrary.org/b/isbn/…` | 免费开放；要求缓存、用 `User-Agent`+邮箱标识应用、禁止批量抓取 HTML、不当作商业后端；数据无新增版权主张 | **合规首选** |
| **Google Books** | `www.googleapis.com/books/v1/volumes?q=isbn:` | 公开数据也需标识；建议 API key | 无 key 匿名请求命中共享默认配额会 429（本文当天实测即 429）；带 key 免费层约 1000 次/天/项目 | 较好 | `volumeInfo.imageLinks` | 服务条款限制批量下载与再分发；封面使用需遵守条款 | 可选补充（需 key） |
| **豆瓣** | 无官方公开 API（v2 已停用，实测 400）；`subject_suggest` 和 subject 页是网页接口 | 无 | 无 | **最好** | 有 | 无机器 API；使用条款禁止抓取/自动化访问；结构不稳定 | 只作**人工**核对，不自动抓取 |
| ISBNdb | REST API | 密钥（付费） | 按套餐 | 一般 | — | 付费 | 不采用 |
| WorldCat / 国家图书馆 | 需机构权限 / key | 机构 | — | 中文好 | — | 面向机构，个人不可用 | 不采用 |
| 微信读书 / 当当 / 京东 | 无公开书目 API | — | — | — | — | 不采用 | 不采用 |

实测记录（同一环境）：

- Open Library `search.json?q=isbn:9787111636151`（《有效竞品分析》）→ `numFound: 0`，**未收录**。
- Open Library `isbn:9787506365437`（《活着》）→ 命中：余华 / 作家出版社 / 2012。英文书命中完整。
- Open Library 按书名搜《有效竞品分析》《物候心语》《名人励志语录》→ 0；《毛主席语录》有 2 条但不含中文版次。
- Google Books 无 key → `429 Quota exceeded`（共享项目配额）。
- 豆瓣 `subject_suggest?q=有效竞品分析` → 返回 `张在旺 / 2019`；subject 页含 `ISBN 9787111636151`、`机械工业出版社`。

**推荐的查询策略**：Open Library 为主源（合规、免密钥）；命中不足时按用户配置加 Google Books（需要用户自己申请 key 并同意配额）；仍查不到才提示用户手输，最多**在用户明确同意下**人工开豆瓣页面核对，绝不自动化抓取。中文书整体命中率有限，这是当前最大的现实约束。

### 3.3 补全结果作为候选，由用户确认后写入

issue 要求「参考 #18 的确认流程」。现状里已经入库物品**没有**字段级候选表：识别候选只存在于「待整理批次」（`collect_photos` → 候选 → `commit_candidates`）的新入库路径，#18 确立的是「展示图必须用户明确确认」（`confirmed_by_user=true`）和「识别结果只作候选、人工填入」。所以：

- **原型（skill，不改应用）**：agent 在对话里给出候选表（字段 / 值 / 来源 / 把握），用户逐条或整表确认后，才用 `update_item` 写入。写入前展示、写入后给 history 编号、可 `revert_change` 撤销。等价于把 #18 的「先确认再落库」搬到已入库物品的字段补全上。
- **中期（应用内，成本 M）**：给已入库物品加「字段候选」——或复用识别候选表，或新增通用的 `item_suggestions`/补丁记录，用户核对后再合并。需要新表、迁移和前端，原型不做。

写入的通用约定全部沿用现有机制，不新增规则：

- `update_item` 自动取最新 `version`，`PUT /api/items/:id` 幂等；`request_key` 稳定，网络重试复用，重复调用返回 `replayed:true`。
- `reason` 带 `[agent]` 前缀（MCP 自动加，≤220 字）。
- 每次写入产生 `history`，`revert_change` 按 `history_id` 恢复 before 快照，可覆盖之后的修改并新增历史。

### 3.4 和 F4 属性设计的关系（书的属性模式）

现状物品字段（`app.validate_item`）：`name`、`category`(≤80)、`model`(≤150)、`notes`(≤5000)、`quantity`、`precision`、`unit`、`condition`、`identity`、`photos`。**没有**作者、出版社、ISBN、版次这些字段。书籍属性和 F4 讨论的电子元件参数（供电、逻辑电平、封装）是同一类问题：**要不要把「型号 + 备注自由文本」升级成结构化属性**。

分两层：

- **近期（F11 原型）**：写进约定的文本。`model = "ISBN <isbn> · <版次/出版年>"`，`notes` 追加 `作者/出版社/出版年/ISBN/来源` 行。
  优点：零迁移、可读、可撤销、马上能用。
  缺点：不能按作者/出版社筛选或去重，不能对 ISBN 做格式校验，`notes` 是自由文本、久了会不统一。
- **中期（与 F4 一起定型）**：引入结构化属性。两个候选设计：
  - (a) 物品表加一列 `attributes`（SQLite JSON1，`json_extract` 可查），按分类有不同 schema；
  - (b) 通用 `item_attributes(item_id, key, value, source, verified)` 键值表，一行一个属性，带来源和「已核实」标记。
  推荐 **(b)**：与「资料来源 + 未验证标记」的既有约定（design.md 第 78 行：自动补充的参数保留来源及未验证标记）天然契合，多值字段（多个作者）也不需要 JSON 约定；查询用普通索引即可。书籍 schema 作为 F4 的第一个具体实例：
  `isbn`（唯一性可用于跨副本去重）、`authors`（多值）、`publisher`、`publish_year`、`edition`、`binding`、`language`、`page_count`、`cover_source_url`（参考图来源）。
- **身份粒度**：同一 ISBN 的多个副本是同一物品定义的多个库存份额；同一书名的不同版次/装帧是不同物品定义（按 CONTEXT.md）。ISBN + 版次是书的「精确型号」。

无论走哪层，都遵循 design.md 已定的规则：自动补充的信息保留来源、标注未验证；用户确认后才关联正式定义。

## 4. 可选方案比较与推荐

| 方案 | 内容 | 成本 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- | --- | --- |
| **A. skill（agent + MCP）** | 一份 skill，agent 用自身视觉 + 联网查书，写入走现有 MCP | **S** | 不改代码、无新依赖、迭代快、可撤销；符合 proposals 的 F11 定位 | 依赖客户端有联网；无法结构化存储；批次/候选仍在对话里 | **推荐（本原型）** |
| B. 服务端只读 lookup | 新增 `GET /api/books/lookup?isbn=`，服务端查 Open Library 并归一为候选 | M | 结果确定、可缓存、可统一限速与 User-Agent；MCP/前端都能用 | 改 `app.py`（热点文件）、加测试；查询逻辑落服务端 | 后续可选 |
| C. 结构化属性 + 应用内确认 | F4 的属性表 + 书籍 schema + 详情页 | L | 可筛选、可校验、可去重；最佳长期形态 | 新表/迁移/前端，成本高 | 与 F4 合并再定 |

推荐先 A 验证价值，等 F11 使用频率和 F4 定型后再考虑 B/C。这与 proposals.md 的排序一致：F11 数量少、价值有限，不值得先改应用。

## 5. 对数据、接口、MCP 和前端的影响

### 5.1 数据

- 原型：**无迁移**。只改已有 `items.model` / `items.notes`，写入产生 `history`。
- 中期（F4）：新增列或 `item_attributes` 表 → 版本化迁移 + 迁移前备份（沿用 target.md 第 2.4 / ADR-0005）。书籍 schema 要和现有 `taxonomy.json` 的 `书籍与资料/书籍` 对齐。

### 5.2 接口

- 原型：**零新接口**，复用 `PUT /api/items/:id`、`POST /api/items/:id/revert`、`GET /api/items/:id`、`GET /api/items/:id/history`。
- 若走方案 B，只**新增**一个只读端点（不得改现有端点语义），契约按 target.md 第 2.4 节加错误码与 OpenAPI；查询逻辑应放在领域服务里，路由做薄适配器。**不建议**做成 MCP 工具：MCP 的定位是「只通过 HTTP 调用库存应用」，让它自己访问外网会破坏分层（target.md 第 2.1 / 2.5 节）。

### 5.3 MCP

- 原型：**零新工具**。查书由 agent 用自己的联网工具完成，MCP 只负责读写库存；写入沿用 `update_item` 的幂等、自动取版本、`[agent]` 原因和 `revert_change`。
- 若要一个 `lookup_book(isbn)` 只读工具，也应先在后端实现，MCP 只作转发（方案 B 之后）。

### 5.4 前端

- 原型：不改前端。
- 中期：物品详情显示书籍属性（作者/出版社/版次/ISBN），封面用**参考图**呈现并标注来源（复用 #18 的展示图候选，`kind=reference`、`official_source=true`、`source_url`）；列表卡片优先显示封面。需要与前端重做协调。

## 6. 原型实现

**形态**：skill [.agents/skills/book-isbn/SKILL.md](../../.agents/skills/book-isbn/SKILL.md)。流程：定位物品 → 读/校验 ISBN → Open Library（可选 Google Books）→ 出候选表 → 用户确认 → `update_item`（`model`+`notes`）→ 取 history → 可 `revert_change`；封面走 `submit_showcase_candidate` 参考图候选。

**为什么选 skill 而不是后端**：F11 排第 7、成本 S、只 7 本书；proposals.md 的定位就是 agent + MCP；skill 不碰 `app.py` 热点、不引入依赖和迁移，最省且可撤销。限制（见第 8 节）也记下来了，供用户决定是否升级到方案 B/C。

**没有做**：本地条码解码；服务端 lookup 接口；结构化书籍属性；前端展示。它们分别依赖依赖选型、F4 决定和前端重做，属于确认后的下一步。

## 7. 数据快照上的试跑记录

**环境**

- 应用：本 worktree 用 `.inventory.env` 的端口 **8775** 启动 `app.py`，数据是本 worktree 的 `data/` 快照（43 条库存，44 条 history）。**没有连接 8765**。
- MCP：官方 Python SDK 的 **stdio** 客户端启动 `inventory_mcp.py`，显式 `INVENTORY_URL=http://127.0.0.1:8775`，逐个调用真实工具。
- 试跑前把快照 `inventory.sqlite3` 备份到 worktree 外的临时目录；试跑结束后从备份恢复，快照回到 43 条 / 44 条 history。
- 快照里旧书都没有照片，**「从照片读 ISBN」这一步用模拟输入替代**：假定用户拍下封底并报出 ISBN。工具调用和写入都是真实的。

**场景**：给《有效竞品分析》补全身份。

1. `search_items(query="有效竞品分析")` → 命中 1 条（id `7f48f157…`，原 `model`/`notes` 为空，`version=2`，history 1 条，分类已是 `书籍与资料/书籍`）。模拟用户拍封底，给出 ISBN `9787111636151`（校验位通过）。
2. 查源（agent 联网）：
   - Open Library `search.json?q=isbn:9787111636151` → **0 命中**（未收录）。
   - 按用户同意人工核对豆瓣书目页 → 作者 `张在旺`、出版社 `机械工业出版社`、出版年 `2019-10`、ISBN `9787111636151`。
3. 出候选表（书名 / 作者 / 出版社 / 出版年 / 版次 / ISBN / 封面 / 来源 / 把握），模拟用户确认，版次留「请核对」。
4. 写入（MCP stdio，真实调用）：

   | 步骤 | 工具 | 结果 |
   | --- | --- | --- |
   | 取详情 | `get_item` | `version=2`，`model`/`notes` 空 |
   | 写入 | `update_item`（`changes={model, notes, category}`，`request_key=book-isbn-proto-2`，reason `书籍条码补全：ISBN 9787111636151（模拟封底扫码 + 书目核对）`） | `replayed=false`，`version=3`，history **#45**（before `model/notes` 空，after 含作者等） |
   | 幂等验证 | 同参数再次 `update_item` | `replayed=true`，同一 `operation_id`，不新增写入 |
   | 撤销 | `revert_change(history_id=45, request_key=book-isbn-undo-1)` | 恢复 `model/notes` 为空，`version=4`，history 新增撤销记录（共 3 条） |

5. 结果：写入的候选为
   `model = "ISBN 9787111636151 · 2019年10月第1版"`；
   `notes = "作者：张在旺\n出版社：机械工业出版社\n出版年：2019-10\nISBN：9787111636151\n来源：Open Library 未收录该 ISBN；作者/出版社/出版年经豆瓣书目核对（原型，2026-10-09）"`。
   撤销后物品回到补全前状态。

**结论**：写入路径（幂等、history、`[agent]` 原因、撤销）完全复用现有机制，行为符合预期。真正的不确定性在**查询源**，不在写入。

## 8. 试跑中发现的问题

1. **中文书覆盖不足**：Open Library 未收录《有效竞品分析》，按书名搜《物候心语》《名人励志语录》也是 0。合规主源对用户的实际书架不够用。
2. **最有用的源不能自动化**：豆瓣中文覆盖最好，但没有公开 API，使用条款禁止抓取，只能人工核对。
3. **Google Books 无 key 不可用**：匿名请求当天直接 429（共享配额）。要作补充源，需要用户申请 key 并接受配额。
4. **快照旧书没有照片**：无法真实验证「从照片读 ISBN」。需要用户实拍封底/版权页后才能验证视觉读数和校验。
5. **没有结构化字段**：作者/出版社只能塞进 `notes`，不能按作者/出版社检索，也难用 ISBN 判重；这是最影响长期体验的一点。
6. **`reason` 上限 220 字**：ISBN + 来源要精简。
7. **封面不能当实拍**：必须走展示图的参考图候选，并标注「非实拍」和来源。
8. **版本判定**：ISBN 只能定位到具体版次；同一书名的不同印次/装帧仍需人工确认，不能只凭书名合并。

## 9. 需要用户确认

1. 推荐做法是否认可：**skill 形态 + Open Library 主源 + Google Books（需用户 key）可选 + 豆瓣仅人工核对**。
2. 书籍属性**先写 `model`/`notes`**（本原型），还是**直接并入 F4 做结构化字段**（键值表 / JSON 列）。
3. 是否愿意申请 Google Books API key；是否接受「豆瓣只人工核对、不自动抓取」。
4. 封面用展示图的**参考图候选**是否可以（标注非实拍 + 来源）。
5. 是否要继续做服务端只读 `lookup`（方案 B），还是先只用 skill 跑一段时间。
