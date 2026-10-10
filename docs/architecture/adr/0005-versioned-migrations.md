# ADR-0005 版本化迁移

> 2026-10-10 #64：版本迁移已实现。完整 v0 库只登记版本；不完整旧库正常启动零改动报错，显式 `manage.py migrate --legacy` 先备份再补齐。项目域下线并入冻结的 legacy 升级，原 remove-projects 维护命令保留。见 [内核迁移约定](../../../inventory/AGENTS.md#结构迁移)。

- 状态：已接受（2026-10-09，用户在 #13 批复）
- 相关：[assessment.md](../assessment.md) 第 7 节；[target.md](../target.md) 迁移第 5 步

## 背景

表结构由四个 `install()` 和 `create_app` 中的 `CREATE TABLE IF NOT EXISTS` 维护，新列用 `PRAGMA table_info` 判断后 `ALTER TABLE`（`batches.py` 两段，PR #9 再加一段）。`PRAGMA user_version` 一直是 0。

后果：

- 无法知道一个数据库或一份备份处于哪个结构版本；`manage.restore` 只能探测某张表是否存在。
- 建表与业务模块绑定，`install()` 的调用顺序隐含依赖（`photo_jobs` 必须先建）。
- 打开数据库就会建表、改列、恢复任务状态并启动线程。`manage.py normalize-categories` 为此专门绕开 `create_app`。
- 并行 PR 同时加列时，不会产生文本冲突，也不会被发现，直到两边的 `ALTER` 逻辑在某个旧库上相互作用。

## 决策

1. **迁移文件**：`inventory/migrations/NNNN_描述.sql`（必要时 `.py`，接收连接）。编号连续。
2. **版本记录**：使用 SQLite 内置的 `PRAGMA user_version`，不额外建表。
3. **执行时机**：`inventory.db.migrate(path)` 在服务启动时、`manage.py` 需要写库时显式调用。每个迁移在 savepoint 内执行并更新 `user_version`，外层事务覆盖本次所有待执行迁移，任一步失败整体回滚。
4. **迁移前备份**：`user_version` 小于目标版本且数据库非空时，先沿用 remove_projects 的锁内一致快照做法，写到 `data/backups/pre-migration-<版本>-<时间>-<随机编号>.sqlite3`，权限 0600；照片不改动，完整带照片 zip 仍由 `manage.py backup` 提供。
5. **baseline**：`0001_baseline.sql` 等价于当前全部建表语句（含 `ALTER` 追加的列）。对已有数据库：检测到表已存在且列齐全时只把 `user_version` 设为 1，不改表。
6. **启动副作用分离**：任务恢复（running→queued）移到 jobs runner 启动；`create_app` 不再建表。`manage.py` 的只读命令以只读方式打开，不迁移。
7. **检查命令**：`manage.py migrate --dry-run` 列出待执行的迁移；`manage.py migrate` 执行。
8. **并行开发规则**：每个 PR 最多新增一个迁移文件。编号冲突由测试发现（编号必须唯一且连续）；后合并的一方改编号。备份的 `backup.json` 记录 `schema_version`，恢复时检查。
9. **只前进**：不写降级脚本。回退靠迁移前备份。

## 备选方案

1. **Alembic**。功能完整，但依赖 SQLAlchemy 的元数据或手写 op，对十张以内的表、手写 SQL 的项目偏重，并且 SQLite 的 `ALTER` 限制仍需手工处理。
2. **独立的 `schema_migrations` 表**（记录每个迁移的名称和时间）。可以容忍非连续编号，但对单库单写者来说 `user_version` 已经够用，而且备份时天然带上。
3. **保持 `IF NOT EXISTS` + `ALTER` 探测**。无需一次性改造，但上述问题都留着，并且每个新列都增加一段探测代码。
4. **用时间戳作迁移编号**以避免并行冲突。可以免去改号，但失去「连续」这个简单的完整性检查；冲突改号的成本很低，测试会明确指出。

## 后果

- 收益：数据库和备份都有明确版本；结构变化集中可审；打开数据库不再有隐藏副作用，命令行工具不必绕路；真实库存的每次升级都有自动备份。
- 成本：一次 baseline 迁移；`install()` 中的建表代码删除；恢复逻辑增加版本检查。
- 风险：baseline 在真实库存上判断失误。对策：baseline 对已有库只写版本号；先在 worktree 的数据快照上运行并比对 `sqlite_master`；按 `orchestration.md` 规则备份后再在主 checkout 运行。

## 对 Agent 的影响

### 开发层

- 加列就是加一个文件，位置固定，不需要理解各模块 `install()` 的顺序。
- 两个并行 PR 都加迁移时，测试会直接报出编号冲突，冲突从「运行时才暴露」变成「合并前就暴露」。
- 测试可以从任意旧版本的库升级，验证迁移本身（替代现在零散的「旧表迁移」测试）。

### 操作层

- Agent 可以查询当前结构版本（`GET /api/meta` 返回 `schema_version`），判断某个能力是否可用。
- 命令行工具可以安全地以只读方式打开数据库做预览，不会意外改变任务状态或启动线程。
- 任何结构升级前都有自动备份，降低 agent 操作真实库存的风险。
