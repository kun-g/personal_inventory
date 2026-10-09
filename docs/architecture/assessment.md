# 架构现状评估

2026-10-09，Issue #13 第一步。基线为 `main` 的 `b983815`，同时参考进行中的 PR #7（MCP，`agent_api.py`、`inventory_mcp.py`）、#9（照片说明）、#10（云端识别），以及已合并的 #2（两级分类）的评审记录。本文只描述现状和根因，目标架构见 [target.md](target.md)，决策见 [adr/](adr/)。

评估以 Issue #13 的核心目标为准绳，即「对 Agent 友好」的两层含义：

- **开发层**：Agent 容易在代码上并行开发。
- **操作层**：Agent 容易通过程序操作这个系统。

## 1. 总体判断

对单用户、单机、43 条库存、一台 Mac 的规模来说，现有技术选型是合适的：Flask + Waitress、SQLite WAL、原生 JS、无构建步骤、守护线程跑后台任务。这些不需要换。

问题集中在**代码组织**，不在技术栈：

1. 同一条业务规则（写库存的事务、幂等回放、history、候选校验）没有唯一的归属位置，每个新入口都复制一份，然后分叉。
2. 每个模块通过 `install(app, ...)` 把路由、建表、后台线程、业务规则一起挂到 `app` 上，所以任何功能改动都会落到这几个大文件里。
3. 对外契约（API 字段、错误、任务状态）只存在于实现代码和 `docs/requirements.md` 第 9 节的手写表里，没有可以被机器读取或校验的形式。

这三点同时伤害开发层和操作层：开发者 Agent 改一处会撞到别人；操作者 Agent 拿到的是中文错误串和不一致的幂等语义。

## 2. 模块划分

| 文件 | 行数 | 实际职责 |
| --- | --- | --- |
| `app.py` | 371 | 应用工厂、配置与口令、数据目录、`items/locations/operations/history` 建表、请求守卫与安全头、登录限流、位置 CRUD 与二维码、物品校验 `validate_item`、写事务 `transaction_item`、物品路由、入口参数解析，最后按顺序 `install` 其他模块 |
| `batches.py` | 334 | 批量识别提示词、模型输出归一、原始输出日志、`batches`/`batch_feedback` 建表与 `ALTER`、批次公开视图（每次扫全部 items 推导照片关联）、候选校验、草稿保存与入库（自带一份 items 插入、history、operation 回执）、修改意见、两种任务的 worker 与重试状态机 |
| `recognition.py` | 141 | 单件识别提示词、模型 HTTP 调用 `vision_json`（批量也用它）、模型全局锁、`recognition_jobs` 建表、入队、路由、worker |
| `photo_processing.py` | 123 | 上传校验与原文件落盘、`photo_jobs` 建表、预览生成 worker、占位图 |
| `categories.py` | 91 | 读 `taxonomy.json`、分类建议、模型输出归一、说明表生成。**纯函数，无副作用**，是目前边界最清楚的模块 |
| `manage.py` | 256 | 命令行：Obsidian 导入（自己写 SQL，不写 history/operation）、备份恢复、分类归一（复用 `transaction_item`） |
| `dev_reload.py` | 69 | 开发模式监督进程 |
| `static/*.js` | 约 530 | 无模块系统，全部挂在全局作用域；`app.js` 提供 `api()`、`$`、`store()` 等公共函数，其余文件依赖加载顺序 |
| PR #7 `agent_api.py` | 175 | agent 专用 HTTP 端点：回执查询、agent 新建、候选入库、撤销、识别。复制了回执逻辑三遍、候选入库一遍、识别入队一遍 |
| PR #7 `inventory_mcp.py` | 约 450 | stdio MCP 进程，作为 HTTP 客户端访问 Flask，不直接读写 SQLite |

依赖关系（箭头表示 import 或注入）：

```text
app.py ──install()──> photo_processing.py
       ──install()──> recognition.py ──> categories.py
       ──install(validate_item, item_dict, now)──> batches.py ──> recognition.vision_json, categories.py
manage.py ──> app.create_app, app.transaction_item, app.now
agent_api.py (PR #7) ──> app.identifier, app.text；install(transaction_item, validate_item, item_dict, body, now)
                     ──> app.view_functions['detail']（借用批次路由的视图函数拿公开视图）
inventory_mcp.py (PR #7) ──HTTP──> Flask
```

模块之间的协作靠往 `app` 对象上挂属性完成：`app.db`、`app.photo_exists`、`app.photo_placeholder`、`app.enqueue_recognition`、`app.run_photo_job`、`app.run_recognition_job`、`app.run_batch_job`。这些属性没有类型、没有文档，调用方必须先读实现才知道签名。`install` 的调用顺序也是隐式约定：`batches` 必须在 `recognition` 之后安装，因为 `photo_jobs` 表要先存在。

## 3. 数据流

```text
手机 ──POST /api/photos──> 原文件落盘(sha256) + photo_jobs(queued)
                              └─ preview worker ──> <sha>.preview.jpg, photo_jobs(ready|failed)

手机 ──POST /api/batches──> batches(queued, candidates='[]')
                              └─ batch worker（等本批照片预览就绪）
                                   └─ vision_json(全部照片) ──> candidates JSON 写回 batches(ready)

手机 ──PUT /api/batches/:id──> 整个 candidates 数组覆盖（batch.version+1）
手机 ──POST /feedback──> batch_feedback(queued) ──> 同一个 batch worker 优先处理
                                                     └─ vision_json(相关照片, 意见) ──> 替换指定候选
手机 ──POST /commit──> 选中候选 INSERT items + history + operations(batch_commit)

手机 ──POST /api/items──> transaction_item ──> items + history + operations(create)
                              └─ identity=pending ──> recognition_jobs(queued)
                                   └─ recognition worker ──> candidate（只是建议，不改 items）
手机 ──PUT /api/items/:id──> transaction_item(editing) ──> 版本检查 + history + operations(edit)
```

几个结构性事实：

- **候选以 JSON 数组整体存在 `batches.candidates` 里**。每次草稿保存、入库、重新整理都重写整个数组并递增批次版本。所以「用户在改候选 A」和「worker 在替换候选 B」会互相造成版本冲突，只能靠「重新整理中禁止保存」这条规则回避。
- **照片与物品的关联是推导出来的**：`batches.public()` 每次都扫描全部 `items` 的 `photos` JSON 来生成 `existing_links`。规模小时无碍，但这段规则只能在 `batches.py` 内部拿到，PR #7 只好通过 `app.view_functions['detail']` 借用路由函数。
- 真实库存（只读查看，未记录具体内容）：items 43、locations 4、history 43、operations 43（create 2、edit 41）、batches 1（候选 12）、`PRAGMA user_version` 为 0。数据量不构成任何性能压力。

## 4. 后台任务

| 任务 | 表 | 线程 | 空闲轮询 | 唤醒 | 前置条件 | 重试 | 启动恢复 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 预览 | `photo_jobs` | `inventory-previews` | 2s | 本模块 `wake` | 无 | 手动 `/retry` | running→queued |
| 单件识别 | `recognition_jobs` | `inventory-vision` | 5s | 本模块 `wake` | 本条照片预览不在 queued/running | 手动再触发 | running→queued |
| 批量识别 | `batches` | `inventory-batches` | 3s | 本模块 `wake` | 同上，逻辑另写一份 | 自动 3 次（5s、15s），然后 failed | running→queued |
| 修改意见 | `batch_feedback` | 与批量共用线程，优先 | 3s | 批量的 `wake` | 无 | 手动 | running→queued |

问题：

- 四份「领取任务 → 标记 running → 执行 → 写结果 → 失败处理」的循环各写一遍，状态名相同但语义各异（批次有 `retrying`，其他没有；`attempts` 只有两张表有）。
- 唤醒是模块私有的 `threading.Event`。其他模块插入任务后无法唤醒对应 worker。PR #7 的 `agent_start_recognition` 自己插入 `recognition_jobs`，没有 `wake.set()`，结果最多延迟 5 秒（评审第 6 条）。
- 「等预览就绪」这个依赖关系在 `recognition.py` 和 `batches.py` 各写一份。
- 没有统一的任务状态查询。前端分别轮询 `/api/photos/status`（返回全部照片任务）、`/api/items/:id/recognition`、`/api/batches`（返回全部批次及候选）。Agent 想知道「我刚才提交的东西做完没有」，必须知道它属于哪一类任务、去哪个端点查、哪个字段代表完成。
- 测试通过 `app.run_*_job()` 手动驱动，这一点是好的（确定、不依赖线程时序）。

## 5. 事务与幂等

各写入路径的现状：

| 写入 | 位置 | 事务 | 幂等方式 | 版本检查 | history | 错误 |
| --- | --- | --- | --- | --- | --- | --- |
| 新建物品 | `app.transaction_item` | `BEGIN IMMEDIATE` | `operations` 回执，比较 kind 与 payload 哈希 | — | 「首次登记」 | 409 中文串 |
| 编辑物品 | 同上 | 同上 | 同上 | 有 | 调用方原因 | 409 中文串 |
| 分类归一 | `manage.py` 调 `transaction_item` | 逐条 | 每条新 operation id；重跑靠「已归一则跳过」 | 有 | 有 | 捕获 `HTTPException` 转 JSON |
| 批次入库 | `batches.save` | `BEGIN IMMEDIATE` | `operations` 回执（kind `batch_commit`），**另写一份** | 批次版本 | 「批量整理后确认入库」，**另写一份 INSERT** | 409 |
| 批次草稿保存 | `batches.save` | 同上 | 无（版本检查兜底） | 批次版本 | — | 409 |
| 新建批次 | `batches.create` | 同上 | 按批次 id，或「同一组照片」去重 | — | — | 409 |
| 修改意见 | `batches.feedback` | 同上 | 用 operation_id 当 `batch_feedback.id` | 批次版本 | 写在候选的 `feedback_history` | 409 |
| 新建位置 | `app.create_location` | 默认 | 按位置 id | — | **无** | 409 |
| 位置改名 | `app.rename_location` | 默认 | **无** | **无** | **无** | 404 |
| 上传照片 | `photo_processing.upload` | — | 内容哈希 | — | — | 400/413 |
| 识别入队 | `recognition.enqueue` | `BEGIN IMMEDIATE` | 同一物品版本已有任务则复用 | — | — | 400/404 |
| Obsidian 导入 | `manage.import_notes` | 单事务 | 按来源路径 | — | **无**（直接 INSERT） | 异常 |
| PR #7 agent 新建 / 候选入库 / 撤销 / 识别 | `agent_api.py` | 各自 `BEGIN IMMEDIATE` | **回执逻辑复制三遍** | 部分 | `[agent]` 前缀写进原因字符串 | 409 / 未捕获 500 |

### 根因：规则没有唯一归属

`transaction_item` 是唯一一个被抽出来复用的写事务，而且是在 PR #2 为了 `manage.py` 才提到模块级的。它只覆盖「单个物品的新建或编辑」。凡是不完全符合这个形状的写入，都复制一份再改，于是出现了真实分叉：

- **PR #7 漏掉「候选编号已使用」**（评审第 5 条）。`agent_commit_candidates` 复制了 `batches.save` 的入库循环，但 `validate_candidates` 里的 `SELECT 1 FROM items WHERE id=?` 没有跟过来。冲突时 SQLite 抛 `IntegrityError`。评审记录为无结构的 500，MCP 会一直重试；按 main 上 `app.py` 的 handler，也只是通用的 409「记录冲突」。两种情况下 agent 都分不清该重试、该重新读取，还是该换 id。
- **PR #2 与 PR #7 的语义冲突**（Grok 第 1 条）。PR #7 在旧的闭包版 `transaction_item` 上加了 `creation_reason` 参数，PR #2 把闭包提到模块级并改了签名。文本合并会产生两种都能运行、但行为错误的结果：要么现有 `POST /api/items` 把连接对象当请求体，要么 agent 新建丢掉 `[agent]` 前缀导致撤销失败。
- **识别入队复制**（评审第 6 条）。`agent_start_recognition` 复制 `enqueue` 的查询和插入，漏了唤醒。
- **回执重放的语义不一致**（评审第 7 条）。重放返回首次的结果快照，没有标记这是重放。撤销后用原参数重放 `update_item`，返回的是撤销前的值，调用方会以为写入刚刚生效。
- **审计主体靠字符串前缀**（评审第 6 条）。「是谁做的」写成 `reason` 里的 `[agent] `，撤销逻辑又反过来解析这个前缀做权限判断。`create_location`、`collect_photos`、`start_recognition` 收到的原因直接丢弃。

此外，`payload_hash` 对整个请求体取哈希，包括 `operation_id` 本身和客户端附带的任意字段。哪些字段参与幂等比较，没有明确定义。

## 6. 错误

所有错误都是 `abort(状态码, 中文说明)`，响应体 `{"error": "中文"}`。`batches.py` 有 12 处 `abort(409, ...)`，含义包括：批次版本过期、操作编号复用、候选编号已使用、照片已关联库存、正在重新整理、批次已有结果。对网页用户，读中文就够了；对 Agent，409 无法区分「重新读取后重试即可」「换一个 id」和「等一会儿」。未预期异常是 Flask 默认的 500 HTML 页面。

PR #10 为了让云端错误显示准确，新增 `recognition_error` 并改了 `batches.py` 的失败文案，另外「本机模型」这个说法散落在 `static/recognition.js`、`static/index.html`、`docs/intake-review-decision.md`（PR #10 评审第 1 条和建议 1、5）。错误语义和展示文案混在一起，换一个提供方要改五个地方。

## 7. 迁移方式

- 建表散落在四个 `install()` 和 `create_app` 里：`CREATE TABLE IF NOT EXISTS` 加上 `PRAGMA table_info` 判断后 `ALTER TABLE`（`batches.py` 已有两段，PR #9 为照片说明又加一段，并为「旧表迁移」写了专门测试）。
- `PRAGMA user_version` 为 0，库里没有任何版本标记。无法回答「这份备份是哪个版本的结构」。
- `manage.restore` 用 `sqlite_master` 探测 `photo_jobs` 表是否存在，以兼容旧备份；这类兼容判断会随表增多而扩散。
- 启动时顺带把 running 改回 queued，这属于任务恢复，和结构迁移混在同一段代码里。
- `manage.normalize_categories` 为了不触发这些副作用，专门绕开 `create_app` 用只读连接（代码注释写明「startup changes job states and starts worker threads」）。也就是说，**打开数据库这个动作本身有副作用**，命令行工具必须知道并规避。

## 8. 模型调用

- `vision_json` 同时负责：读配置、组装请求、HTTP 调用、全局锁、解析 JSON、去掉代码围栏。PR #10 把它整体换成 Anthropic Messages API。
- 提示词分在两处：单件识别在 `recognition.py`，批量与重新整理在 `batches.py`。PR #9 往 `batches.py` 的提示词里拼接照片说明，PR #10 改 `recognition.py` 的传输；两者都要改到识别失败文案。
- 测试替身有四个注入点：`RECOGNIZER`、`GROUP_RECOGNIZER`、`BATCH_RECOGNIZER`、`PREVIEW_PROCESSOR`，粒度各不相同（有的替换整个识别函数，有的替换单张照片的结果）。PR #10 另加了 `tests/conftest.py` 挡住未替换的 `urlopen`。

## 9. 测试结构

- `pytest`：112 个，约 6 秒，确定性好，不依赖真实模型和网络。这是现有架构里最值得保留的部分。
- `tests/test_app.py` 523 行，覆盖登录、物品、位置、照片、识别、批次、导入、恢复，几乎每个 PR 都会改它（近一个月 4 次）。fixture 定义在这个文件里，其他测试文件无法复用。
- 测试几乎全部走 HTTP（Flask test client）。业务规则没有不经 HTTP 的单元测试入口，所以想测「候选编号已使用」必须构造一个完整批次。
- `tests/browser_*.py` 是 Playwright 脚本，不在默认 `pytest` 中，需要手动指定浏览器。三次评审记录里，它们的等待语句是反复出现的合并冲突点（PR #2、#7、#9）。
- `node --test` 只覆盖前端的少量纯函数。
- 没有「改了这个模块会影响哪些测试」的映射；没有 API 契约测试。

## 10. 并行开发的冲突热点

最近一个月 `main` 上的改动频次（按文件被提交次数）：`docs/validation.md` 8、`README.md` 5、`batches.py` 5、`static/review.js` 5、`recognition.py` 4、`tests/test_app.py` 4。评审记录里真实发生的冲突：

| 冲突 | 文件 | 性质 | 根因 |
| --- | --- | --- | --- |
| PR #2 ↔ main（两次） | `docs/validation.md` | 文本：两边都在文末追加一节 | 所有验证记录追加到同一个文件末尾 |
| PR #9 ↔ PR #10 | `docs/validation.md` | 同上 | 同上 |
| PR #2 ↔ main | `batches.py` 的 `recognize_groups` | **语义**：一边加分类归一，一边改宽松解析，任选一边都会丢功能 | 提示词、解析、归一、日志在一个函数里，两个独立需求只能改同一处 |
| PR #7 ↔ PR #2 | `app.py` 的 `transaction_item` | **语义**：签名变化，合并后能运行但行为错 | 共享规则以闭包或位置参数暴露，没有稳定接口 |
| PR #7 ↔ main ↔ PR #9 | `tests/browser_batch.py`、`tests/browser_smoke.py` | 文本：等待语句 | 浏览器脚本是一个长流程，没有共享的等待辅助函数 |
| PR #7 / PR #9 字段约定 | `note`、`photo_notes` | 跨 PR 靠评审人读两边代码人工核对 | 没有共享的请求 schema |

`docs/agents/orchestration.md` 已把 `batches.py`、`recognition.py`、`static/` 列为热点并要求派发前排序。这是对症的临时措施，但它把架构问题转成了调度成本：可并行的 issue 数量被这几个文件限制住。

## 11. 对照「对 Agent 友好」

### 开发层

| 要求 | 现状 | 主要原因 |
| --- | --- | --- |
| 模块小、边界清楚，一个 issue 改一两个模块 | 否。识别相关的需求要改 `batches.py` + `recognition.py` + `static/` + `tests/test_app.py` + `docs/validation.md` | 按「技术环节」而非「领域」划分；路由、规则、存储、任务混在 `install` 里 |
| 并行任务少热点冲突 | 否，见第 10 节 | 同上，另有追加型文档 |
| 关键约定写在代码旁 | 部分。模块 docstring 只有一行；`AGENTS.md` 只在根目录 | 幂等、版本、history、`app.*` 属性约定只存在于实现里 |
| 测试快、确定、能单独跑 | 快且确定；不便单独跑 | fixture 集中在 `test_app.py`；规则只能经 HTTP 测 |
| 改动能马上知道影响面 | 否 | 没有依赖规则检查，`app.*` 属性是隐式依赖 |

### 操作层

| 要求 | 现状 | 主要原因 |
| --- | --- | --- |
| 同一套可编程入口 | 否。网页走 HTTP；MCP 走 HTTP 加一套 `/api/agent/*` 平行端点；命令行直接调 `transaction_item` 或直接写 SQL | 没有领域服务层 |
| 写操作幂等、带版本、可撤销、有审计 | 物品新建与编辑做到了；位置改名、导入、手动整理、重试不做；撤销只在 PR #7 的 agent 端点 | 规则复制而非复用 |
| 结构化错误 | 否。只有状态码加中文串 | `abort(code, text)` 是唯一的错误机制 |
| 能力可发现 | 否。契约在 `docs/requirements.md` 第 9 节手写表和 MCP 工具描述里，两者靠人同步 | 无 schema |
| 长任务统一查询 | 否。四种任务三个端点、三种字段 | 任务机制各写各的 |

## 12. 值得保留的部分

- SQLite WAL + `BEGIN IMMEDIATE` 的串行写，对单机足够，且简单可靠。
- 客户端生成 id 和 `operation_id`，后端用回执表保证幂等。这个方向正确，只是没有统一实现。
- 原文件先落盘、预览和识别异步，保存不等 AI。
- AI 结果只是建议，必须人工确认才入库。
- `categories.py` 这种纯函数模块，以及 `taxonomy.json` 作为唯一来源。
- 测试用 `run_*_job()` 手动驱动后台任务，确定且快。
- 无前端构建步骤、只需 Python 运行。
