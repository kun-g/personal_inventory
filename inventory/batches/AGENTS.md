# 批次写入

先读 [内核约定](../AGENTS.md)。service 中 CollectBatch/AgentCollectBatch、SaveDraft、CommitBatch/CommitCandidates、RetryBatch、ManualBatch、GiveFeedback 都经 apply。

网页与 agent 共享 `_commit`，物品写入调用 items.service；候选编号已占用的规则只有 items.validate_candidate 一处。`candidates.py` 负责原有数量/来源归一规则，同时供写命令和旧识别 worker 使用。模型调用、任务运行与恢复仍在根目录 batches.py，本步没有更换 runner。

验证：`test_app.py`、`test_agent_api.py`、`test_quantity_rules.py`、`test_batch_quantity.py`、`test_pipeline_boundaries.py`；依赖例外见内核 AGENTS。
