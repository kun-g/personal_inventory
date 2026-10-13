# API 契约

[openapi.json](openapi.json) 是当前 HTTP API 的 OpenAPI 3.1 描述；登录后的 `GET /api/openapi.json` 返回相同字节。覆盖全部 143 个 `/api/*` 操作（含旧 `/api/agent/*` 转发别名）及需要登录的 `GET /photos/<name>` 文件服务，共 144 个操作。位置二维码 PNG、照片 multipart 上传、照片原图/预览/抠图和处理中的 SVG 占位图均在契约中。照片文件按文件名决定媒体类型，列出 JPEG、PNG、WebP、HEIC、SVG，并用 `*/*` 保留文件服务既有的其他类型；包括 Range 的 206/416、条件请求的无正文 304、未登录 401 和不存在 404。

路由检查遍历全部 Flask 路由。只把页面 `GET /` 和 Flask 静态文件 `GET /static/<path:filename>` 列在测试的 `EXCLUDED_ROUTES` 白名单中，因为它们交付应用界面资源；Flask 自动支持的 HEAD / OPTIONS 按协议处理。任何其他未登记路由（无论是否以 `/api/` 开头）或失效的白名单项都会让测试失败。

## 更新

1. 修改所属领域的 `inventory/*/schema.py`；会话、元信息等放在 `web/schema.py`，共享信封在 `inventory/schema.py`。
2. 在 `web/contracts.py` 登记方法、路径、请求模型、结果模型、状态码、查询模型和领域错误码。旧 agent 别名由登记表展开；同一普通端点的 MCP 请求差异由 `mcp_request` 声明。
3. 生成并提交契约：

```sh
.venv/bin/python -m web.openapi
.venv/bin/python -m web.openapi --check
.venv/bin/python -m pytest tests/contract -q
.venv/bin/python -m pytest -q
node --test tests/*.test.cjs
```

生成器只导入模型和登记表，不启动应用、访问库存、初始化数据库或启动任务。使用锁文件已有的 Pydantic 2.14.0 和 jsonschema 4.26.0；分别在 `requirements.in` 和 `requirements-dev.in` 显式声明直接依赖，锁定版本不变。

## 第一版兼容边界

模型用于文档与测试；生产请求仍由原有领域服务处理。不得将 `model_dump()` 的默认值写回命令、用于幂等哈希或替换历史回执。收紧字段校验是后续行为变更，需要独立评审和可见的契约 diff。

请求按既有行为保留未知字段，巡检写入是例外：顶层及嵌套 lines / extras 均禁止额外字段，与服务的 audit_invalid 一致。数字字符串数量、可省略字段与现有宽松分支继续接受：例如未知精度时忽略任意 quantity 并存储/返回 null，无正文操作忽略请求体，已入库候选沿用保存的快照。schema 描述字段形状；资源存在、版本、照片来源、数量关系等状态规则继续由服务校验，失败返回登记的错误信封。模型的默认值用于说明与验证，不改变 HTTP 行为。

物品文本上限为 name/model 150、unit 20、category 80、notes 5000 字符，照片最多 8 张。位置版本必须为正整数，不接受 true、数字字符串或 1.0；其他仍使用宽松比较的入口保留原语义。物品 usage_frequency 和位置局部编辑字段不声明替换默认值：省略保持原值，usage_frequency 显式 null 才清空。使用频率接受英文编码与中文标签，输出归一化英文编码；巡检 usage 的省略/null 均保持原值。

数字家当的号码沿用同一规则：列表和详情默认只展示末 4 位，浏览器 GET `reveal=1` 返回完整号码，MCP 请求始终打码；汇总、提醒和写入结果都不含完整号码，见 [数字家当](../features/digital-holdings.md)。

标记 mask 的属性 value / evidence 默认仅展示末 4 位，较短字符串保持不变；GET `reveal=1` 返回原文（也兼容去空白、不区分大小写的 true/yes）。把原样打码的 value / evidence 写回时，保留库中原文；任意改造的打码圆点内容会被拒绝。这些规则也写入对应字段的 description。

响应保留扩展字段、旧回执缺少的新任务引用、旧书目快照缺少的 message，以及 SQLite 读投影可能返回的历史异常数量文本。历史快照与任意模型输出等开放 JSON 部分在模型旁注明；这不表示写入口接受异常数据。

`error`、`code`、`retry`、`details` 是统一错误信封。每个操作在 `x-error-codes` 和对应 HTTP 错误响应中列出领域及共享错误；状态码和 retry 从 `inventory/errors.py` 生成。`default` 描述框架/协议错误，保留 `http_<status>` 扩展。旧客户端所需的顶层 version、batch_id 等镜像字段继续接受。任务响应里的 error_code 是任务失败信息，不是此次 HTTP 请求失败。

所有受保护操作继承会话认证；写请求仍需 `X-Inventory-Client: web`，提供 Origin 时须与当前 Host 相同。显式本机 NO_AUTH 模式仍按原实现工作。回执命中通过 `X-Inventory-Replayed: true` 表示。

MCP 在所有普通端点请求上附加 `X-Inventory-Actor: mcp`，浏览器无需加头。创建物品、收批次、选候选入库、识别保留按 actor 区分的原请求与回执语义；`x-inventory-request-by-actor` 指向精确模型，requestBody 的 anyOf 列出两种形状。其他端点使用同一请求模型。历史 kind 和幂等编号不改，旧路径与新路径可以交叉重放。

全部 `/api/agent/*` 使用 `deprecated: true` 和 `x-inventory-alias-of` 指向普通端点，保留一个版本。它们转发至同一 handler 并固定 mcp actor，即使请求头自称 web。回执查询已在 `/api/operations/<operation_id>` 提供。MCP 客户端固定 mcp 头，但直接持有库存会话的 HTTP 调用者可以自称 web；actor 不是权限边界，安全现状与迁移前路径绕过的对照见 [ADR 0002](../architecture/adr/0002-write-operation-pipeline.md#actor-的审计语义写管线迁移补充)。

## 测试样本

`tests/contract/` 检查全部 Flask 路由与登记表/明确白名单双向一致、operationId 唯一、schema 引用、提交文件新鲜度和登录保护。`tests/conftest.py` 的测试钩子校验全套测试实际产生的 API 和照片文件响应，并校验成功请求的正文与查询参数；错误场景的无效请求以错误信封为契约。已知结构合法的 4xx 样本可用 `api_contract['validate_error_requests'] = True` 同时校验请求，本轮覆盖了版本过期写入。它同时覆盖 Flask test client、MCP 的 WSGITransport 和临时 HTTP 服务。

校验同时使用 Pydantic 模型与原始 JSON Schema，避免 Pydantic 类型转换掩盖线上 JSON 类型差异。错误信封单元测试明确声明人为注入任意异常，此时仍校验信封、状态和 retry，不将伪造错误计入被替换路由的错误码集合。

`frontend-requests.cjs` 直接执行 `static/*.js` 中现有的物品、位置、属性、书籍、批次、反馈、合并与撤销请求构造代码，Python 契约测试接收这些合成样本；不复制请求实现，也不访问网络。既有 Python/MCP 测试提供其他操作和负例的实际交换样本。未由样本覆盖的状态规则仍由原领域测试与服务负责；契约不是数据库或领域校验器。

`test_mcp_schema.py` 将全部 48 个工具的输入逐字段绑定到提交的 OpenAPI 普通操作，比较传递字段的类型、数组元素、字典值和枚举，并覆盖撤销等分支。照片上传、布尔 reveal→字符串查询、客户端 request_key→operation_id、补版本、局部修改及本地过滤有显式适配说明；不把 MCP 的开放 dict 改为新模型，以保持已有工具 schema。实际发出的完整请求继续由全套集成测试的 HTTP 契约钩子校验。
