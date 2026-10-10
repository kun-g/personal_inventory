# ADR-0003 结构化错误：错误码加重试提示

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 6 节；[target.md](../target.md) 第 2.4 节、迁移第 6 步

## 背景

错误只有 `abort(状态码, 中文说明)` 一种形式，响应 `{"error": "中文"}`。`batches.py` 的 12 处 409 至少代表六种情况：批次版本过期、操作编号复用、候选编号已使用、照片已关联库存、正在重新整理、批次已有结果。处理方式完全不同：有的刷新后重试，有的等一会儿，有的必须换 id，有的不应重试。

- 网页靠中文提示让人判断，基本够用。
- MCP（PR #7）只能按状态码猜，评审中出现过 MCP 对不可恢复的冲突一直重试的情况。
- 未预期异常返回 Flask 默认的 HTML 500 页面。
- 识别失败的原因（缺少密钥、超时、模型输出无效）只体现在中文文案里，PR #10 为此改了后端和三处前端文案。

## 决策

`inventory/errors.py` 定义：

```python
class DomainError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None): ...
```

错误码是一张有限的表，每个码绑定 HTTP 状态和重试提示：

| code | HTTP | retry | 含义 |
| --- | --- | --- | --- |
| `invalid` | 400 | `never` | 输入不合法，`details.field` 指出字段 |
| `auth_required` | 401 | `never` | 需要登录 |
| `forbidden` | 403 | `never` | 请求守卫拒绝 |
| `not_found` | 404 | `never` | 记录不存在 |
| `version_conflict` | 409 | `refresh` | 版本过期，`details.current` 为当前版本 |
| `operation_reused` | 409 | `never` | 同一 `operation_id` 已用于不同内容，换编号 |
| `id_taken` | 409 | `never` | 客户端生成的 id 已被占用，换 id |
| `already_linked` | 409 | `never` | 照片已关联库存，`details.items` 列出物品 |
| `busy` | 409 | `wait` | 相关任务进行中，`details.job` 指出任务 |
| `not_ready` | 409 | `wait` | 前置状态未满足（批次未整理完） |
| `rate_limited` | 429 | `wait` | `details.after` 秒后再试 |
| `model_unavailable` | 503 | `wait` | 模型超时或临时服务错误，`details.reason` 细分 |
| `model_rejected` | 503 | `never` | 配置缺失、非法 URL、截断、图片超限及不可重试的提供方错误 |
| `transport_unavailable` | 503 | `wait` | MCP HTTP 连接、临时下载或无法区分永久/临时原因的 DNS 失败 |
| `storage_unavailable` | 503 | `wait` | 反馈结果保存失败，原候选已回滚，可重新提交 |
| `photo_download_rejected` | 400 | `never` | 图片下载的不可重试 HTTP 4xx（不含 408/429） |
| `internal` | 500 | `same` | 未预期错误；同一请求可原样重试一次 |

`retry` 的取值：`never` 不要重试；`refresh` 重新读取后再决定；`wait` 等待后原样重试；`same` 可以立即原样重试（依赖幂等编号）。

HTTP 响应格式保持向后兼容：

```json
{"error": "记录已被修改，请重新打开后编辑", "code": "version_conflict", "retry": "refresh", "details": {"current": 5}}
```

`error` 仍是给人看的中文，前端不用改；新字段只增不减。未预期异常也返回这个格式（`internal`），服务端日志记录异常类型，不把异常文本返回给客户端。

后台任务的失败也用同一套错误码存入任务记录（当前复用 `error` 列的 JSON 信封，对外投影 `error_code`），前端按错误码选择文案；「本机模型」「云端」这类与提供方相关的说法只出现在错误码对应的文案表里。

## 备选方案

1. **RFC 9457 Problem Details**（`application/problem+json`，`type`/`title`/`detail`）。标准化程度更高，但会改变现有 `error` 字段的含义，需要同步改前端；对一个单用户应用，兼容现有格式更实际。可以在 `details` 外层保留将来切换的余地。
2. **只细分 HTTP 状态码**（例如 412 表示版本冲突、422 表示校验失败）。状态码数量有限，「换 id」和「等一会儿」都会落在 409，仍不够区分。
3. **错误码不带重试提示，由客户端维护映射**。每个客户端（网页、MCP、将来的视频流程）都要维护一份映射，容易不一致。

## 后果

- 收益：机器可判断；测试可以断言错误码而不是中文串；中文文案可以自由调整而不影响程序。
- 成本：替换约 65 处 `abort`；新增错误码要更新表（集中在一个文件）。
- 风险：替换时误改中文文案。对策：替换 PR 中的测试同时断言 `error` 原文和新的 `code`，文案调整另开 PR。

## 对 Agent 的影响

### 开发层

- 写测试时断言 `code`，不必复制中文文案；文案调整不会打碎测试。
- 错误码表是一份可读的「这个系统会怎样失败」清单，新开发者 Agent 读一个文件就知道全部失败模式。

### 操作层

- Agent 根据 `retry` 决定行为：`refresh` 重新读取，`wait` 退避重试，`never` 停下来报告。不会对不可恢复的冲突无限重试，也不会因为一次超时就放弃。
- `details` 给出下一步需要的信息（当前版本、占用的任务、已关联的物品），不必再发一次请求去猜。
