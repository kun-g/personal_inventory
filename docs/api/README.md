# API 契约

[openapi.json](openapi.json) 是当前 API 的 OpenAPI 3.1 描述；登录后的 `GET /api/openapi.json` 返回相同字节。覆盖全部 `/api/*` 方法，排除 Flask 自动生成的 HEAD / OPTIONS，以及页面、静态资源和 `/photos/*` 文件服务。位置二维码的 PNG、照片的 multipart 上传仍在契约中。

## 更新

1. 修改所属领域的 `inventory/*/schema.py`；会话、元信息等放在 `web/schema.py`，共享信封在 `inventory/schema.py`。
2. 在 `web/contracts.py` 登记方法、路径、请求模型、结果模型、状态码、查询模型和领域错误码。自动 agent 别名由登记表展开；独立的 agent 命令保留自己的模型与状态码。
3. 生成并提交契约：

```sh
.venv/bin/python -m web.openapi
.venv/bin/python -m web.openapi --check
.venv/bin/python -m pytest tests/contract -q
.venv/bin/python -m pytest -q
node --test tests/*.test.cjs
```

生成器只导入模型和登记表，不启动应用、访问库存、初始化数据库或启动任务。使用锁文件已有的 Pydantic 2.14.0 和 jsonschema 4.26.0，无新增依赖。

## 第一版兼容边界

模型用于文档与测试；生产请求仍由原有领域服务处理。不得将 `model_dump()` 的默认值写回命令、用于幂等哈希或替换历史回执。收紧字段校验是后续行为变更，需要独立评审和可见的契约 diff。

请求保留未知字段、数字字符串数量、可省略字段与现有宽松分支：例如未知精度时忽略 quantity、无正文操作忽略请求体、已入库候选沿用保存的快照。schema 描述字段形状；资源存在、版本、照片来源、数量关系等状态规则继续由服务校验，失败返回登记的错误信封。模型的默认值用于说明与验证，不改变 HTTP 行为。

响应保留扩展字段、旧回执缺少的新任务引用、旧书目快照缺少的 message，以及 SQLite 读投影可能返回的历史异常数量文本。历史快照与任意模型输出等开放 JSON 部分在模型旁注明；这不表示写入口接受异常数据。

`error`、`code`、`retry`、`details` 是统一错误信封。每个操作在 `x-error-codes` 和对应 HTTP 错误响应中列出领域及共享错误；状态码和 retry 从 `inventory/errors.py` 生成。`default` 描述框架/协议错误，保留 `http_<status>` 扩展。旧客户端所需的顶层 version、batch_id 等镜像字段继续接受。任务响应里的 error_code 是任务失败信息，不是此次 HTTP 请求失败。

所有受保护操作继承会话认证；写请求仍需 `X-Inventory-Client: web`，提供 Origin 时须与当前 Host 相同。显式本机 NO_AUTH 模式仍按原实现工作。回执命中通过 `X-Inventory-Replayed: true` 表示。

自动 agent 别名使用 `x-inventory-alias-of`，表示共享 handler/schema 而采用 mcp actor。既有创建物品、收批次、选候选入库、识别等独立命令使用 `x-inventory-agent-variant-of`，不得当成完全相同的请求。只存在于 agent 路径的操作回执查询也被登记。第 11 步负责入口合并及 MCP 工具输入 schema 同源，本次保留所有路径和行为。

## 测试样本

`tests/contract/` 检查 Flask API 路由与登记表双向一致、operationId 唯一、schema 引用、提交文件新鲜度和登录保护。`tests/conftest.py` 的测试钩子校验全套测试实际产生的 API 响应，并校验成功请求的正文与查询参数；错误场景的无效请求以错误信封为契约。它同时覆盖 Flask test client、MCP 的 WSGITransport 和临时 HTTP 服务。

校验同时使用 Pydantic 模型与原始 JSON Schema，避免 Pydantic 类型转换掩盖线上 JSON 类型差异。错误信封单元测试明确声明人为注入任意异常，此时仍校验信封、状态和 retry，不将伪造错误计入被替换路由的错误码集合。

`frontend-requests.cjs` 直接执行 `static/*.js` 中现有的物品、位置、属性、书籍、批次、反馈、合并与撤销请求构造代码，Python 契约测试接收这些合成样本；不复制请求实现，也不访问网络。既有 Python/MCP 测试提供其他操作和负例的实际交换样本。未由样本覆盖的状态规则仍由原领域测试与服务负责；契约不是数据库或领域校验器。
