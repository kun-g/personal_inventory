# 编排配置

本项目按 workspace 的 `skills/orca-issue-orchestration` 推进多 Issue 并行开发。本文件是该 skill 要求的项目参数，2026-10-09 经用户确认。

## 角色

协调者负责调度、判断和验收，包括把需求写成 Issue、派发 worktree、安排评审、合并与操作真实库存，不写产品代码。开发和修复默认交给 Claude Code（Orca agent id `claude`），cursor-agent（`cursor`）作为后备；Codex 只做用户点名的任务，例如 computer use 采集（2026-10-13 用户要求）。

## 并发与派发

- 并发上限为 4 个开发 worktree。
- 派发前检查文件重叠。`batches.py`、`recognition.py`、`static/` 是热点文件，改到同一处的任务排先后，或者在任务说明里划清各自修改的范围。
- 每个 worktree 由 `orca.yaml` 的 setup 钩子复制一份 `data/` 快照，并分配固定端口（`.inventory.env`）。agent 只能连自己 worktree 的端口或临时数据目录，不得连接 `127.0.0.1:8765`。
- 依赖其他 PR 的任务，等被依赖的 PR 合并后再从新的 main 开工。
- 改表任务遵守 [内核迁移约定](../../inventory/AGENTS.md#结构迁移)：新增表或列只写编号迁移文件，每个 PR 最多新增一个；后合并的 PR 处理编号冲突，唯一且连续检查必须通过。`legacy.py` 是冻结的旧备份升级桥接，不承接新功能。首次 baseline 先核对 worktree 快照的 sqlite_master、逐表行数和内容哈希，再由协调者操作主库；完整已有库仅登记版本，不在 baseline 改表。
- 依赖关系在 GitHub issue 的 Relationships 中标注为 blocked by（`gh api -X POST repos/<owner>/<repo>/issues/<n>/dependencies/blocked_by -F issue_id=<被依赖 issue 的数据库 id>`）。被依赖的 PR 合并、issue 关闭后，依赖关系自动解除，再开工（2026-10-09 用户要求）。

## 评审

- 每个 PR 由 Grok（在开发者的 worktree 里新开终端；Grok 额度用完时改用 cursor-agent，Orca agent id `cursor`）和 `/code-review`（以 subagent 形式在后台运行）两路并行评审，节约协调者的上下文。
- 两路完成后，协调者对比意见，合并成一份修改清单，交回原开发终端一次改完。修复轮按同样方式再审：Grok 核对上一轮意见的落实情况，`/code-review` 审本轮新增的 diff。
- 收敛规则（2026-10-09 用户同意）：第二轮起，只有正确性、安全、数据丢失、隐私描述类问题算「必须修改」，其余一律为建议，开发者可以说明理由后跳过。第三轮只修必须项。
- 从第一轮起只按「必须修改」开修复轮（2026-10-10 用户要求）：必须修改＝正确性、安全、数据丢失、隐私描述类问题，以及明显偏离用户选择的地方。其余建议不再单开修复轮，PR 合并后统一收进一个清理 issue（例如 #79），攒够一批再派一次。
- 用户批准一个多步计划后，协调者按顺序推进到底，每步合并后直接开下一步，不再逐步询问（2026-10-10 用户要求）；只有遇到需要用户拍板的设计取舍才停下来。
- 按风险决定评审路数（2026-10-10 用户批准）：
  - **单路**（只派 /code-review 子代理）：只动 `docs/`、`*.md`、AGENTS 和注释；只改测试且只会让测试更严格；前端文案和纯 CSS 布局，不涉及请求或数据逻辑；`.orchestration/`、`scripts/` 下的编排脚本，但不包括导入或迁移真实数据的脚本。
  - **两路**：`inventory/migrations/` 或表结构；写入路径（`inventory.operations.apply`、各领域 service）；登录、权限、安全检查（`protect`、actor、打码）；MCP 工具、后台任务、模型调用；读写 `data/`、密钥、环境变量、依赖。
  - 一个 PR 同时涉及两类时按两路评审；单路评审发现必须修改的，补上第二路。
- 两路的分工：Grok 合并到最新 main 后再验证，擅长发现合并语义冲突；`/code-review` 擅长从故障场景挑问题，但只看指定范围的 diff。

## 验收与合并

验收全部通过后，协调者直接合并，无需等待用户。验收要求：

1. 两路评审都没有未解决的「必须修改」。
2. 在项目 `.venv` 中跑通全量 Python 测试和 `node --test tests/`。
3. `git merge-tree` 确认与最新 `origin/main` 能干净合并。
4. 亲自确认「必须修改」项已经修好。

合并方式为 merge commit。合并改动如果涉及启动方式、环境变量或密钥注入（例如 #10 的 1Password 注入），合并后用 `start.command` 或 `start-dev.command` 重启 8765 上的服务，并确认新配置已经生效（例如确认进程环境里存在所需变量，但不读取变量的值）。自动重载只会载入新代码，不会重新执行启动器。合并后快进主 checkout（`git pull --ff-only`），保留 worktree 和分支。合并后，或者 issue 只剩用户节点时，用 `orca terminal close --worktree <selector> --all` 关闭该 worktree 的全部 agent 终端以节约资源；以后需要返工再开新终端。

删除 worktree 的条件：PR 已合并，且分支已推送到远端。删除前把 `artifacts/` 归档到 `~/workspace/raw/personal_inventory/worktree-archives/<worktree>/`，并在同一目录写一份 `SESSIONS.md`，列出 Codex（`~/.codex/sessions`）、Grok（`~/.grok/sessions`）、Claude Code（`~/.claude/projects`）的会话日志路径，然后执行 `orca worktree rm`。会话日志存放在 worktree 之外，删除 worktree 不影响复盘。

## 真实库存（主 checkout 的 `data/`）

- 用户基线备份：`data/backups/user-baseline-20261009.zip`，另存一份在 `~/workspace/raw/personal_inventory/backups/`。任何时候都能从这里恢复到用户确认过的状态。
- 测试时可以写入真实库存。每次写入前另做一份带日期的备份；批量修改先预览，再执行。
- 分类表已经定稿（`taxonomy.json`）。新增或调整分类需要用户确认。

## 需要用户的事项

- 对外暴露服务（远程 MCP、公网访问）：暂不做。本机 HTTP 能跑通即可，运维部署等用户回来再定。
- 分类表的新增或调整。
- 产品方向的取舍，例如采用哪个前端方案。前端多分支重做的启动时机已经确定（2026-10-09）：#13 的架构方向确认、PR #7、#9、#10 都合并之后，从同一个基线开出各模型的分支。
- 需要用户判断标准的数据，例如「待识别物品」需要看照片才能定。

需要用户处理的 issue，assign 给 `kun-g`，并发一条以「需要你处理」开头的评论，写明逐步操作（在哪里打开、看什么、回复什么），以及用户回复后协调者会做什么。

用户不在时，只有需要用户决定或出现故障才推送通知；常规进展攒到用户回来时一起汇报。

## 记录

- 用户的决定写进 Issue 评论；跨 Issue 的长期规则写进本文件。
- 编排状态放在 `.orchestration/<run_id>/`（不进 Git），由 skill 自带的 `orch_state.py` 维护。
- 阶段性进展同步到 workspace 的 `contexts/projects/personal_inventory/pm.md`，验证结果写进 `docs/validation/` 下该 issue 自己的文件（`<日期>-issue-<N>.md`），不再追加 `docs/validation.md`。
