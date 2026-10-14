# personal_inventory agent 指南

有物：个人库存。先读 [README.md](README.md)、[CONTEXT.md](CONTEXT.md) 和 [docs/requirements.md](docs/requirements.md)。

- **多 Issue 并行开发**：按 workspace 的 `skills/orca-issue-orchestration` 执行，项目参数见 [docs/agents/orchestration.md](docs/agents/orchestration.md)。
- **入库识别与分类**：agent 处理库存照片、视频时优先使用 Grok，分工与分类规则见 [.agents/skills/inventory-intake-classification](.agents/skills/inventory-intake-classification/SKILL.md)，分类表以 `taxonomy.json` 为唯一来源。
- **批量初始化**：照片或视频整理为带定位框的清单、连续核对、新保存一批后执行增量，见 [inventory-bulk-intake](.agents/skills/inventory-bulk-intake/SKILL.md)。
- **库存维护**：已有库存查询、分类和位置纠错、补属性或重复核对，见 [inventory-maintenance](.agents/skills/inventory-maintenance/SKILL.md)。
- **代码分层**：领域规则在 `inventory/`，改动前先读 [inventory/AGENTS.md](inventory/AGENTS.md)。架构方案见 [docs/architecture/target.md](docs/architecture/target.md)。
- **验证记录**：每个 issue 或 PR 在 `docs/validation/` 新建自己的文件，不再追加 `docs/validation.md`，见 [docs/validation/README.md](docs/validation/README.md)。
- **真实库存**：主 checkout 的 `data/` 是真实库存。worktree 里的 agent 只连自己的端口（`.inventory.env`）或临时数据目录，不得连接 `127.0.0.1:8765`。写入真实库存前先备份。
- **隐私**：`data/`、`artifacts/` 和原始视频都不进 Git。用户已同意照片和视频发送给云端模型处理。

- **数字家当**：订阅、域名、服务器和号码在 `inventory/digital/`，不复用物品、份额和位置表；字段、汇总规则和收件箱格式见 [数字家当](docs/features/digital-holdings.md)。
- **库存份额移动**：`inventory.items.service.MoveStock` 经 `inventory.operations.apply`，规则与迁移见 [库存份额移动](docs/features/stock-moves.md)。物品快照撤销保留移动和候选合并的原子性守卫。
