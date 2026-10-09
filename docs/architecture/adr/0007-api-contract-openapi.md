# ADR-0007 API 契约：由 schema 生成 OpenAPI

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 10、11 节；[target.md](../target.md) 迁移第 10、11、12 步

## 背景

- `docs/requirements.md` 第 9 节是一张手写的 API 速查表，前端多分支实验（第 10 节）以它为基线。表格与代码靠人同步，字段的类型、可选性、长度上限、错误情况都没有写全。
- PR #7 的 MCP 工具描述是另一份手写契约。PR #9 和 PR #7 的 `note`、`photo_notes` 字段是否一致，靠评审人分别阅读两边代码确认。
- 前端要用多个模型在多个分支上重做，需要一份可以校验的稳定契约，否则各分支会各自猜测后端行为。

## 决策

1. **schema 是唯一来源**：用 pydantic v2 为每个操作的命令（请求）和结果（响应）建模，放在各领域的 `schema.py`。pydantic 已经随 PR #7 的 `mcp` 依赖进入锁文件（2.14），不是新增依赖。
2. **生成 OpenAPI 3.1**：一个小的生成器遍历「路由 → 命令模型 → 结果模型 → 可能的错误码」登记表，输出 `docs/api/openapi.json`。文件提交进 Git，评审时可以看到契约的 diff。同一内容由 `GET /api/openapi.json` 提供（需要登录，与其他 API 一致）。
3. **契约测试**（`tests/contract/`）：
   - 每个 Flask 路由都在登记表中，反之亦然。
   - 提交的 `openapi.json` 与生成结果一致（过期即失败，提示运行生成命令）。
   - 测试中实际产生的响应符合对应 schema（在 test client 上挂一个校验钩子）。
4. **先描述现状，再收紧**：第一版 schema 必须接受现有前端发送的所有请求；收紧校验另开 PR，并在契约 diff 中可见。
5. **MCP 同源**：`inventory_mcp.py` 的工具输入 schema 由测试与 `openapi.json` 中对应操作比对，或直接从中生成。
6. **前端**：`docs/requirements.md` 第 9 节改为指向契约文件；可选提供 `static/api.js` 封装请求和错误码（是否在前端重做前引入，由用户决定）。

## 备选方案

1. **手写 OpenAPI YAML**。不引入生成器，但仍是与代码分离的第二份真相，会像第 9 节一样漂移。
2. **flask-smorest / apispec / SpecTree 等框架**。可以自动从路由生成，但会把 marshmallow 或另一套 schema 体系引入路由层；我们的 schema 需要在服务层复用（命令对象），放在路由框架里反而绑死了入口。
3. **换成 FastAPI**。原生 OpenAPI，但要替换 Flask + Waitress、会话认证、请求守卫和全部路由，并引入 ASGI 服务器；收益不抵迁移成本，见 ADR-0010。
4. **JSON Schema 手写字典**。不需要 pydantic，但校验、默认值、序列化都要自己写；pydantic 已在依赖里。

## 后果

- 收益：前端各分支、MCP、将来的视频流程共用一份可校验的契约；字段改动在 PR diff 中显式出现；命令模型同时承担服务层的输入校验，替代散落的 `validate_item`、`validate_candidates` 手写检查（可逐步替换）。
- 成本：为约 30 个端点建模；维护生成器和契约测试。
- 风险：schema 与现有宽松行为不一致，导致旧前端请求被拒绝。对策：第一版以「描述现状」为准，契约测试用现有前端测试和浏览器测试的请求作为样本。

## 对 Agent 的影响

### 开发层

- 前端开发者 Agent 只读 `openapi.json` 就能写对请求，不用读 Python。
- 后端改字段时，契约测试会立即指出所有受影响的路由；契约 diff 让评审者一眼看到对外影响。
- 并行 PR 对同一字段的约定（例如 `photo_notes`）有了可比较的单一位置。

### 操作层

- Agent 可以通过 `GET /api/openapi.json` 发现全部能力、参数约束和错误码，不依赖文档是否更新。
- MCP 工具与 HTTP API 不会出现参数含义不一致的情况。
