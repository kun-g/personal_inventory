# ADR-0006 模型调用抽象：云端、本机与假模型

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 8 节；[target.md](../target.md) 迁移第 7 步

## 背景

`recognition.vision_json` 同时负责读配置、组装请求、HTTP 调用、全局锁、解析 JSON 和去掉代码围栏。批量识别和重新整理也调用它。提示词一份在 `recognition.py`，一份在 `batches.py`。

真实发生的问题：

- PR #10 把提供方从本机 oMLX 换成云端 Anthropic，需要改 `recognition.py` 的传输，同时改 `batches.py` 的失败文案（新增 `recognition_error` 导入），并遗漏了 `static/recognition.js`、`static/index.html` 和决策记录里的「本机模型」说法（PR #10 评审必须修改第 1 条及建议 1、5）。
- PR #9 往 `batches.py` 的提示词里拼接照片说明。PR #2 往两份提示词里加分类表，同时 main 改了批量输出的解析，结果 `recognize_groups` 发生语义冲突。
- 测试替身有四个注入点（`RECOGNIZER`、`GROUP_RECOGNIZER`、`BATCH_RECOGNIZER`、`PREVIEW_PROCESSOR`），粒度不同，新测试作者需要先弄清用哪个。

## 决策

`inventory/models/` 分出三层：

1. **传输协议**：

   ```python
   class VisionModel(Protocol):
       name: str
       def complete(self, images: list[Path], prompt: str, *, max_tokens: int) -> str: ...
   ```

   实现：`anthropic.py`（PR #10 的 Messages API 调用，原样迁移）、`omlx.py`（原本机调用，保留作为可选）、`fake.py`（测试用，按规则或预设返回）。具体用哪个由环境变量选择，默认与 PR #10 一致。传输层把失败统一转换为 `DomainError('model_unavailable', details={'reason': 'not_configured'|'timeout'|'http_<code>'|'network'})`，不带服务端原文。

2. **调用工具**（`vision.py`）：`complete_json(model, images, prompt, max_tokens)` 负责串行化（模型通道，见 ADR-0004）、去代码围栏、解析 JSON、无法解析时写 `model-output.jsonl` 并抛 `DomainError('model_unavailable', reason='unparseable')`。

3. **领域提示词与归一**：`recognition/prompt.py`、`batches/prompt.py` 各自持有提示词构造和输出归一（现 `normalize_groups`、`normalize_model_result` 的调用）。提示词构造是纯函数，输入为分类表、说明、修改意见；有全文快照测试。

测试只用一个注入点：`Context.model`。`fake.py` 支持按照片名或调用顺序返回预设 JSON，覆盖现有四个注入点的用法。预览生成（`PREVIEW_PROCESSOR`）不属于模型调用，作为 `photos/preview.py` 的普通依赖注入保留。

前端不再写死「本机模型」「云端」，按任务的 `error_code` 和 `GET /api/meta` 返回的 `model.name` 显示。

## 备选方案

1. **直接使用 Anthropic Python SDK**。减少手写 HTTP，但 PR #10 有意不用 SDK，以避免读取通用 `ANTHROPIC_*` 环境变量；而且仍需要一层抽象来支持本机模型和测试替身。
2. **LiteLLM 等多提供方网关库**。提供方切换更省事，但依赖较重，单用户只有一到两个提供方，自己写一个协议加两个实现更透明。
3. **保持现状**。每次换模型或改提示词都要碰 `recognition.py` 和 `batches.py`，冲突持续。

## 后果

- 收益：换提供方只改一个文件和一个环境变量；提示词修改与传输修改不再冲突；一种测试替身；错误分类明确。
- 成本：搬迁 `vision_json`；统一四个测试注入点需要改写相关测试的准备代码。
- 风险：搬迁时意外改变提示词或请求格式。对策：搬迁前给两份提示词和请求体各加一个快照测试，搬迁 PR 不改动快照。

## 对 Agent 的影响

### 开发层

- 「改提示词」「换模型」「改输出解析」是三个不同文件，三个 issue 可以并行。
- 写识别相关测试只需要了解 `fake.py` 一个替身，并且永远不会碰到真实网络（与 PR #10 的 `conftest.py` 护栏一致）。

### 操作层

- 识别失败时，agent 从 `error_code` 和 `details.reason` 就能区分「没配置密钥」（需要人处理）、「超时」（稍后重试）和「模型输出无效」（换照片或手动整理）。
- `GET /api/meta` 告诉 agent 当前使用哪个模型，便于判断照片是否会离开本机。
