# personal_inventory agent 指南

有物：个人库存。先读 [README.md](README.md)、[CONTEXT.md](CONTEXT.md) 和 [docs/requirements.md](docs/requirements.md)。

- **多 Issue 并行开发**：按 workspace 的 `skills/orca-issue-orchestration` 执行，项目参数见 [docs/agents/orchestration.md](docs/agents/orchestration.md)。
- **入库识别与分类**：见 [.agents/skills/inventory-intake-classification](.agents/skills/inventory-intake-classification/SKILL.md)，分类表以 `taxonomy.json` 为唯一来源。
- **真实库存**：主 checkout 的 `data/` 是真实库存。worktree 里的 agent 只连自己的端口（`.inventory.env`）或临时数据目录，不得连接 `127.0.0.1:8765`。写入真实库存前先备份。
- **隐私**：`data/`、`artifacts/` 和原始视频都不进 Git。用户已同意照片和视频发送给云端模型处理。

- **项目库存**：修改项目、预留/领用/归还/消耗或部分移动时，先读 [模块边界与迁移条件](docs/features/reservations.md#模块边界与-pr-22-迁移)。写入只提交 `CreateProject` / `ProjectStock` / `MoveStock` 给 `apply(ctx, command)`；普通物品编辑和撤销保留领域守卫。当前 `project_operations.py` 是 #22 未合并时的适配层，删除条件和公开接口以该文档为准，不为其他领域扩展它。
