# F11 书籍 ISBN 补全

2026-10-09，Issue #38 / PR #44。原型已转为应用能力：现有书籍按 ISBN 查询，结果先保存为候选，用户核对并选择字段后才写属性。原型的 `model` / `notes` 拼接写法已停用，旧记录不自动迁移。

## 查询与来源

只处理 `书籍与资料/书籍`，分类仍以 `taxonomy.json` 为准。ISBN 先做 NFKC 字符归一，去掉 ISBN / ISBN-10 / ISBN-13 前缀、空格和 Unicode 连字符（含 ‐、–），校验 ISBN-10（支持末位 X）或 ISBN-13（978/979）；ISBN-10 转为 ISBN-13。错误号码返回 HTTP 400 / `invalid_isbn`，不会发起网络请求或保存候选。

1. **Open Library**：[Books API](https://openlibrary.org/dev/docs/api/books) 的 `bibkeys=ISBN:<号码>&jscmd=data&format=json`，按 ISBN 获取书目，避免把作品首版年份当作手上版次的出版年。每进程最多每秒一次请求，带应用 User-Agent。
2. **Google Books**：[Volumes API](https://developers.google.com/books/docs/v1/using) 的 `q=isbn:<号码>`，必须配置 `INVENTORY_GOOGLE_BOOKS_API_KEY`。只接受返回 ISBN 与输入等价的条目，多条匹配全部作为候选。缺 Key、网络失败、HTTP 错误和查无结果分别记录。
3. **照片兜底**：前两者没有可用候选时，调用现有 `recognition.extract_attributes` / `vision_json`，只发送该书已保存的实拍 JPEG 预览，抽取模式来自书籍分类。补拍封面、封底与版权页能提高识别率。照片没有可读内容、预览未生成、模型失败、ISBN 校验失败或与输入不符，都有明确结果。照片没读到 ISBN 时，输入号码标为 `note/read`，并提示核对实物号码；模型读到的 ISBN 必须通过校验且与输入一致。

书目成功结果按规范 ISBN 在进程内缓存 10 分钟，最多 128 个号码；失败不缓存。限速锁与缓存锁独立，公共书目网络请求不占用缓存锁。每次查询仍产生独立候选编号。公共书目使用现有依赖 HTTPX：每次 socket 等待超时 12 秒，单次请求另有覆盖响应头和完整响应体的 20 秒总截止时间（`deadline_exceeded`），响应最多 2 MiB；超时取消并关闭响应，不留下后台请求。不跟随重定向；默认读取环境代理（如 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY`）。Google Key 和代理凭据不进入候选、证据、日志消息或回执；封面 URL 仅保留允许的公共参数。现有云端照片识别的代理和超时规则不变。

Google Key 仅通过 `X-Goog-Api-Key` 请求头发送，不放入 URL，避免 HTTPX 的请求 URL 日志泄漏密钥。INFO/DEBUG 日志验证覆盖直连、环境代理、HTTP 错误和代理错误；测试只替换底层 socket I/O，保留真实 HTTPX/httpcore 日志。配置 SOCKS 代理但未安装 `socksio` 时，返回 `network_error` 并继续后续来源。

JSON 解析递归溢出归为 `invalid_response`。Google Books 损坏条目和照片模型的容器/事实类型错误、归一化异常也标为 `invalid_response`，与格式正确的空结果分开。Google Books 合法但没有等价 ISBN 的结果标为 `isbn_mismatch`；混合返回中有合法匹配条目时保留这些候选并报告损坏条目错误，没有合法匹配时继续照片回退。

照片识别复用云端配置、20 MiB 编码图片上限和 240 秒超时。查询目前同步完成，MCP 为此接口设置 300 秒超时；网络和模型调用全部在写事务以外。查询中修改过物品或属性时，保存候选返回 409，需重新查询。进程中断后的查询可以重新发起，尚未确认的库存不受影响。

## 候选与确认

字段只定义在 `attribute_schemas.json`，本次在已有书籍模式补充 `title`（书名）、`edition`（版次）；沿用作者、出版社、出版年、ISBN。公开书目没有版次就留空，不拿印次或版次数量猜版次。超出属性长度限制的值省略并提示人工核对。

- 书目事实：`datasheet/unverified`，证据包含来源与无 Key 的书目链接。
- 照片事实：`photo/read`，保留照片原文证据，丢弃推测和不受支持的字段。
- 书籍按校验通过的 ISBN 作为查资料的版本标识，允许物品 `model` 为空；其他分类仍要求型号。ISBN 不再复制进型号。
- 用户选择候选中的字段（必须包含 ISBN），确认按钮或 MCP 确认工具才会写入。未选择的原属性原样保留。
- 已有 `source=user` 或 `confidence=confirmed` 的事实优先：值相同就完整保留原值、来源、置信度和证据，ISBN 的不同格式和 10/13 等价表示也视为相同；值冲突时网页显示现有值与来源、默认不勾选，用户明确勾选覆盖后才写入。MCP 不能覆盖已确认事实。
- 其他确认写入保留候选的来源和置信度，不升级为 `user/confirmed`；代理没有提交这两项元数据的参数。普通属性接口继续执行 #39 的代理限制。
- 不改物品名称、型号、备注、数量、位置、状态、身份或照片。完整书名进入 `title` 属性；需要改显示名称时，另走已有物品编辑。
- 封面只返回参考链接，不下载、不作为实拍照片，也不会自动设置展示图。

## HTTP 与 MCP

| 方法 | 路径 | 参数 / 返回 |
| --- | --- | --- |
| POST | `/api/items/<id>/book-lookup` | `{isbn}`；返回 `id`、规范 ISBN、物品/属性版本、`status`、`candidates`（含 `conflicts` 字段键）、`current_parameters`、`attempts`、提示 |
| GET | `/api/items/<id>/book-lookup/<lookup_id>` | 读取持久候选，进程重启后仍可取回 |
| POST | `/api/items/<id>/book-lookup/apply` | `operation_id`、`lookup_id`、`candidate_index`（从 0 开始）、`fields`（所选属性键）、`overwrite_fields`（网页明确覆盖的冲突键，默认空）、`reason` |

写接口均有 `/api/agent/` 对应入口，actor 由路由决定。全部沿用登录与同源检查。

`status=ready` 表示有待核对候选；`not_found` 表示已查询来源均未找到可用信息；`unavailable` 表示至少一个来源存在缺配置、网络、模型或 ISBN 不一致等问题。`attempts` 始终逐来源说明原因，即使后续回退成功也不隐藏前面失败。

MCP 新增：

- `lookup_book_isbn(item_id, isbn)`：查询并保存候选，不写库存属性；会访问外部书目或模型，每次调用产生新候选。
- `apply_book_candidate(item_id, lookup_id, candidate_index, fields, reason, request_key)`：用户核对后写所选字段。相同请求重试复用 `request_key`。

现有 `set_item_attributes` 是整份文档替换，不能保证写入的事实来自服务端保存的某个候选；现有识别工具不提供 ISBN 书目查询。这两个工具单独表达查询和接受候选，避免让调用方自行拼文档、版本和来源。

## 持久化、审计与撤销

`book_lookups` 只保存查询候选、来源尝试及查询时的版本，不是库存。新增表由 `inventory/items/` 拥有，在 `tests/test_write_pipeline_layers.py` 的 OWNERS 登记；建表在 `inventory/migrations/book_lookup.py`。启动时仅做幂等建表，不改变已有物品或属性。

每次保存查询或确认候选时，在同一 apply 事务内清理这本书不能再确认的查询记录：无候选的失败记录，以及物品或属性版本已失效的 `ready` 记录，合计保留最近 20 条（创建时间相同时按写入顺序）。确认成功总会递增属性版本，因此已经应用过的候选也进入这个上限；普通物品或属性编辑造成的失效，在下次保存查询或确认时清理。版本仍有效、尚未应用的 `ready` 候选全部保留，不计入上限，避免删除另一客户端正在等待用户确认的候选。操作回执和属性历史继续保留，清理不影响确认重试或撤销；数据库仍可随待确认候选、回执和历史增长。已清理记录返回 404 并提示重新查询。

纯属性模式与校验已集中到 `inventory/items/attribute_schema.py`，根目录 `attributes.py` 仅保留 HTTP 与兼容转发；物品域不再依赖带 Flask 的根属性模块。

`SaveBookLookup` 和 `ApplyBookCandidate` 都经 `inventory.operations.apply`。确认命令检查目标物品、候选索引、字段白名单和两个版本，再组合现有 `SetAttributes`，写 `item_attributes` / `attribute_history`。一个事务覆盖属性、历史与操作回执。查询本身也有查询回执；客户端的查询重试会得到新的候选，确认重试则复用原回执。

确认成功返回 `history_id` 和属性版本，撤销沿用 `revert_change(item_id, history_id, entity="attributes", reason, request_key)`。MCP 写入按现有规则记录 `[agent]` 原因和 mcp actor。actor 是入口审计标签，不是独立的代理认证边界，见 ADR 0002。

## 最小前端与部署

书籍详情有「按 ISBN 补全」入口，展开后输入号码、查询、显示逐来源结果与候选字段，最后点击「确认并写入所选属性」。未保存的照片变化需要先保存。确认请求丢失响应时保留操作编号，重试不会重复写历史。完整界面留给 #52 选定的前端。

`.inventory.secrets.env` 只放引用，不放实际密钥：

```dotenv
INVENTORY_GOOGLE_BOOKS_API_KEY="op://Shared with Grok Bot/Google Books API/credential"
```

沿用启动器的 `op run --env-file .inventory.secrets.env`。**合并后必须用启动器重启服务，加载新环境变量和建表逻辑；自动重载不会重新注入密钥。** 开发与验证只用临时数据或 worktree 端口，未连接真实库存 8765。

验证记录：[2026-10-09-issue-38.md](../validation/2026-10-09-issue-38.md)。
