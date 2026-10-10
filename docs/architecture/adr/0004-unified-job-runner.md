# ADR-0004 统一任务机制与状态查询

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 4 节；[target.md](../target.md) 迁移第 8 步

## 背景

四种后台任务（预览、单件识别、批量识别、修改意见）各有一张表、一段领取循环、一个私有唤醒事件、一种轮询间隔（2s/3s/5s），以及各自的重试规则。「等本批照片预览就绪」在两个模块各写一份。插入任务的代码必须拿到对应模块的私有 `wake` 才能及时唤醒；PR #7 的 agent 识别入口拿不到，于是最多延迟 5 秒。

状态查询也分散：`/api/photos/status` 返回全部照片任务，`/api/items/:id/recognition` 返回某物品最新的识别任务，`/api/batches` 返回全部批次连同候选。Agent 想确认「我刚提交的东西做完没有」，要先知道它属于哪类任务。

## 决策

`inventory/jobs/` 提供统一的任务机制，**保留各任务自己的表**（它们的业务列差异很大），统一的是机制和对外状态：

1. **任务类型注册**：

   ```python
   @job_kind('recognition', lane='model', depends_on=previews_ready, retry=Retry(max_attempts=1))
   def run_recognition(ctx, job): ...
   ```

   每种任务声明：表名、所属通道、前置条件、重试策略、处理函数。

2. **runner** 负责：在事务中领取（`queued` 或到期的 `retrying`，且前置条件满足）→ 标记 `running` 并递增 `attempts` → 事务外执行处理函数 → 在事务中写结果或失败（`error_code` 用 ADR-0003 的错误码）→ 按策略进入 `retrying` 或 `failed`。启动时把 `running` 恢复为 `queued`。

3. **三条通道**（#72 评审修正）：`preview`（图片预览）、`showcase`（本地抠图）和 `model`（模型调用，串行）。各一个线程，保持展示图与预览独立，避免最长 60 秒的抠图阻塞上传预览。修改意见与批量、单件识别同在 `model` 通道；修改意见优先，批量与单件轮转，避免持续批次积压饿死单件识别。模型调用锁继续保护同步模型入口。

4. **唤醒**：`ctx.jobs.notify(kind)`，任何服务函数插入任务后调用；runner 按 kind 找到通道唤醒。写操作提交后才唤醒（避免 worker 读不到未提交的行）。

5. **统一状态词表**：`queued`、`waiting`（前置条件未满足，由 runner 推导，不落库）、`running`、`retrying`、`ready`、`failed`、`cancelled`（批次转手动整理）。

6. **统一查询**：`GET /api/jobs/<kind>/<id>` 返回 `{kind, id, status, attempts, error_code, error, retry_at, result_ref}`。触发任务的写操作在响应中带 `job: {kind, id, status}`。现有的三个查询端点保留不变。

7. **测试**：`app.run_*_job()` 改为 `jobs.run_one(kind=None)`，测试继续手动驱动，不启动线程。

## 备选方案

1. **一张通用 `jobs` 表**（kind、payload JSON、status……）。查询最统一，但要迁移四张表的存量数据，而且批次的候选、识别的 candidate 等业务数据仍需要放回各自的表；收益主要在查询端，用统一端点就能拿到。
2. **Celery / RQ / Huey + Redis**。需要额外进程和服务，单机单用户没有必要，见 ADR-0010。
3. **asyncio 事件循环**。现有代码是同步的（Flask + Waitress + 同步 HTTP 调用），引入 async 等于重写。
4. **保持现状，只给每个模块暴露 `notify()`**。修好唤醒问题，但四份领取循环和状态差异仍在。

## 后果

- 收益：新任务类型（例如视频抽帧）只写处理函数；跨模块插入任务都能及时唤醒；重试、恢复、依赖规则一处实现；agent 有统一的状态查询。
- 成本：重写各段 worker；保留既有任务列，缺失计数从状态推导，错误码使用原 error 信封（#69 未改表）。
- 风险：调度变化引入时序问题（例如预览和识别的先后）。对策：通道划分与现在的线程划分相同；前置条件逻辑保持与现有代码等价并有测试；测试继续用 `run_one` 确定性驱动。

## 对 Agent 的影响

### 开发层

- 加一种后台任务是「写一个处理函数 + 一段注册」，不用复制线程、领取、恢复代码，也不用改别人的 worker。
- 测试驱动方式统一，不必记住每个模块暴露了哪个 `run_*_job`。

### 操作层

- 任何长任务都可以用 `GET /api/jobs/<kind>/<id>` 查询，状态词表一致；`retrying` 和 `retry_at` 告诉 agent 系统会自己重试，不需要介入。
- 失败带错误码：`model_unavailable` 意味着等待，`model_rejected` 意味着修正输入或配置，`invalid` 意味着输入有问题，agent 可以据此决定下一步。

## 第 8 步实现说明（2026-10-10，#69）

本步按 Issue 保留全部表结构，未新增迁移：既有计数/重试列继续使用，recognition 与 feedback 的单次 attempts 从状态推导为 0/1，错误码复用第 7 步的 error JSON 信封。#72 评审将原先的两通道方案修正为三通道，展示图独立并保留原租约与工具就绪行为；修改意见是独立的 feedback kind，与 batch、recognition 共用 model 通道且优先领取。模型调用锁仍保护同步书籍补全等非后台入口。取消、旧状态映射、任务引用、计数精度、反馈保存失败恢复和注册契约见 [后台任务](../../features/jobs.md)。`model_rejected` / never 与 `model_unavailable` / wait 分别表示必须修正的错误与临时失败。
