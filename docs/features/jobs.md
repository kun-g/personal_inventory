# 后台任务

`inventory/jobs/runner.py` 统一领取、状态转换、依赖、重试、启动恢复与唤醒。运行器本身不迁移数据库；录像补充使用迁移 `0003_live_backfill.sql` 的 `live_backfill_jobs`。错误码继续保存在原 `error` 列的 JSON 信封中；旧纯文本错误仍可读取。

| kind | 编号 / 原表 | 通道 | 失败处理 |
| --- | --- | --- | --- |
| `preview` | photo_id / photo_jobs | preview | 停住，可手动重试 |
| `showcase` | photo_id / showcase_jobs | showcase | 保留租约、工具安装后一次重试和手动重抠 |
| `recognition` | job id / recognition_jobs | model | 一次失败后停住 |
| `batch` | batch id / batches | model | 最多 3 次，退避 5 / 15 秒 |
| `feedback` | feedback id / batch_feedback | model，优先于 batch | 一次失败后停住，保留意见与候选 |
| `backfill` | recording id / live_backfill_jobs | backfill，独立线程 | 最多 3 次，退避 5 / 15 秒；失败可手动重试，不影响实时批次 |

四条通道各一个线程。录像整理走自己的 `backfill` 线程，转写和读帧不会占住识别、批次和反馈。展示图不会阻塞新照片预览，保持 main 原有的独立处理语义。model 通道优先领取 `feedback`；同优先级的 `batch` 与 `recognition` 按最近领取顺序轮转，单种任务内部保持 FIFO。没有反馈插队时，持续有批次积压也会在最多两轮内领取已就绪的单件识别。模型抽象中的调用锁继续保护同步书籍补全等非后台入口，避免它们与 model 通道并行调用模型。文件不存在或不可重试的模型错误不自动重试。展示图继续等待预览修复；识别和批次遇到已失败的预览则开始一次尝试，沿用缺图错误处理。

服务在 `START_WORKERS=True` 时才恢复 running→queued；测试模式仍可以执行恢复，但不创建线程。普通连接、CLI 工厂和状态查询均不恢复任务。测试使用 `app.jobs.run_one(kind=None)`；可指定 kind，也可指定 `lane='preview'`、`lane='model'`、`lane='showcase'` 或 `lane='backfill'`。旧 `app.run_*_job()` 暂作转发，`run_batch_job()` 仍优先处理反馈。生产 worker 的异常日志包含任务 kind/id，只记录异常类型和栈帧，不记录异常原文。

## 查询

登录后 `GET /api/jobs/<kind>/<id>`（MCP `get_job(kind, job_id)`）只读返回：

```json
{
  "kind": "batch", "id": "批次编号", "status": "retrying", "attempts": 1,
  "progress": {"completed": 0, "total": 3},
  "error_code": "model_unavailable", "error": "已保存的错误文案",
  "retry": "wait", "details": {"reason": "network"},
  "retry_at": 1791600005.0, "result_ref": "/api/batches/批次编号"
}
```

状态为 queued / waiting / running / retrying / ready / failed / cancelled。waiting 由照片依赖推导，不写库；展示图 fallback 对应 ready，结果仍为实拍；反馈 superseded 对应 cancelled。批次转手动整理时，在现有错误信封记录取消标识，旧批次接口仍返回 ready，迟到的模型结果不能覆盖人工候选。升级前已转手动的旧记录没有取消标识，仍返回 ready。

批次 progress 按照片计数，录像补充按提取、切分、分类、写入四步计数，其余任务按一个完整工作单元计数。录像补充在提取、切分、分类结束时写入当前步，并且只在这一次尝试仍是 running、attempts 仍匹配时写入；失去租约的旧尝试不能改进度。分类结束之后才读取抓拍。此后再关联的批次会把已经完成、失败，或仍在运行但已越过分类的任务重新排队。还在排队、等待重试，或尚未分类的任务会在写入步骤读到新抓拍，不另起一条任务。指纹写在补充批次的元数据上，和替换、删除以及 batch_ids 在同一次写入里提交。重试读取这份指纹：只有仍与它一致、且没有人改过的补充批次会被这次重跑替换。改过名称、勾选、移除、备注或正在整理的草稿保持原样，并记下原因。重跑后不再出现的、仍是原样的补充批次会从待核对中撤回。已经删除的批次不会再回到 batch_ids。已经有候选入库的批次保留，并注明不要把剩下的建议重复入库。recognition、feedback 原表没有 attempts 列，单次尝试策略下以 queued=0、已开始/完成=1 推导；superseded 反馈只有保留 result 或 error 时才计为 1，否则为 0。这不是跨崩溃的执行审计。其余任务返回持久计数。无错误时 error_code / error / retry 为 null；旧纯文本错误无法补出可靠错误码，仍保留文案。retry_at 为 Unix 秒，无预约重试时为 null。`model_rejected` / never 表示需要修正输入或配置；`model_unavailable` / wait 表示临时失败；批次尝试上限独立于这个提示。

MCP 图片下载的不可重试 HTTP 4xx 返回 `photo_download_rejected` / never；超时、限流、5xx 和 DNS 失败返回 `transport_unavailable` / wait。DNS 错误无法可靠区分永久不存在与临时离线，包含 macOS 离线时的 EAI_NONAME，因此保留等待重试提示。

照片上传、显式识别、批次收集/重试/修改意见和展示图重抠响应增加 `job: {kind,id,status}`。回执中的 job 是提交时快照，查询最新状态使用 GET /api/jobs。旧状态查询端点继续保留。

新增 MCP 工具的理由：`get_item` 和 `list_review_queue` 都需要先知道业务主体，也无法查询尚未关联物品的预览任务。独立只读 `get_job` 可直接消费写响应的 job 引用，避免给已有工具加入互斥的实体参数。

## 注册与事务

处理函数只执行一次业务工作，返回 `JobResult`；runner 在事务外调用处理函数，在事务中验证仍持有 running 状态/attempt 后发布结果。`JobResult.publish(conn, current)` 用于原子写入其他业务表或发布预览、展示图，旧 attempt 不能写入新任务的文件路径；`close` 总会清理本次临时产物，包括失去租约的迟到结果。批次反馈候选校验和写入由 `inventory.batches.service.finish_feedback` 持有。

反馈发布遇到 SQLite 错误时，候选更新与任务完成一起回滚，runner 再以独立事务标记 failed、`storage_unavailable` / wait。原候选与修改意见保留，用户可立即重新提交反馈，无需重启服务；不会自动重跑模型。若数据库持续不可写，失败标记也无法提交，则仍依赖服务启动恢复。

`JobKind.prepare` 只用于展示图的脏标记发现及工具就绪检查；空闲轮询无写锁、无库存全表扫描。租约恢复归 runner，仍以 attempts 隔离迟到展示图。写操作通过 apply 提交后统一通知；预览完成或失败后唤醒依赖通道。查询不会调用 prepare、领取任务或运行模型。
