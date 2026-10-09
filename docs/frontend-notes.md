# 前端实验：ui/deepseek

多模型前端实验分支，模型 **DeepSeek V4.1 Flash（deepseek/deepseek-flash，孪生工作由 deepseek/deepseek-v4-pro 完成）**。
同一份需求（`docs/requirements.md`）由不同模型各自实现，最终由用户比较挑选。本分支遵循需求第 10 节：
只改 `static/`、`frontend/`（未使用）、`tests/` 中的前端测试，以及本文件。

交付清单：可运行前端（`static/`，无构建）；本文件；五区域 390px 截图（`artifacts/ui-deepseek/`，因 `.gitignore` 约定本地留存、不入 Git）；
主流程浏览器自动化测试 `tests/browser_frontend.py`；全量测试 `.venv/bin/python -m pytest -q` 与 `node --test tests/` 通过。

## 1. 设计思路

- **气质**：暖纸底（`#f4f2ec`）× 墨色文字 × 松绿主色，标题用宋体栈（`--font-display`）营造器物感，避免与常见
  Arial/Inter 同质化。整体克制、留白有节奏，靠层级与状态说话。
- **信息密度**：手机端两列物品网格、紧凑候选清单；关键字段直接可见，不藏折叠区。
- **状态自解释**：照片/批次/候选/物品的状态都用徽标、进度、颜色表达，几乎不写解释性小字；
  校验只把后端返回的中文 message 呈现出来。
- **去问题化**：对照需求 §5，全部避免——无装饰英文标语、无实现细节小字、核对页名称/位置/数量直接可见、
  不使用原生 dialog 叠提示、编辑不强制手写原因（由改动自动生成）、只有唯一收集入口（无旧版单件登记页）。
- **可点击性**：统一 `--tap-min: 44px`，底部导航/顶栏用 `env(safe-area-inset-*)`，390px 无横向滚动。

## 2. 架构与取舍

- **无构建步骤**：原生 HTML/CSS/JS，入口 `/`，运行时只需要 Python。理由：需求评估标准含「是否需要构建步骤」，
  且既有 README 以「无前端构建步骤」为约定，最少工具链更易维护。
- **模块划分**：
  - `static/photos.js`、`static/upload.js`：沿用并保留原测试的照片自持与上传进度原语（字节存 `ArrayBuffer`、
  30s 停滞超时、字节级进度）。
  - `static/js/core.js`：共享运行时——API 客户端、IndexedDB `store`、全局状态、位置/物品派生文案、
  CSP 安全的视图路由与弹层（浏览器返回手势关闭）、分类建议缓存、通知。
  - `static/js/app.js`：外壳启动、登录、导航、待整理角标、网络状态。
  - `static/js/views/*.js`：`collect` / `review` / `inventory`（含详情）/ `locations` 四个视图，各自 `registerView`，
  内部状态封装在 IIFE，避免跨文件全局命名冲突。
  - `static/css/app.css` + 各视图 CSS：设计系统与视图特有布局，全部基于同一套 token 与组件类。
- **弹层即历史**：`openSheet` 每次 `history.pushState`，返回手势按深度逐层关闭，满足 §6 的「支持浏览器返回手势关闭」。
- **CSP 约束**：服务端 CSP 为 `script-src/style-src 'self'`，故全部外链资源、零内联脚本/样式/事件属性；
  动态样式只走 class 或 CSSOM。

## 3. 硬约束落实

| 约束 | 落实 |
| --- | --- |
| 后端冻结 | 只用第 9 节现有 API；封面展示图用 `/api/items/showcases` 解析出的 cutout 变体。 |
| 部署不变 | 前端由 Flask 从 `static/` 提供，无构建；`frontend/` 未使用。 |
| iPhone Safari 390px | 设计基准 390px，无横向滚动，点击区 ≥44px，桌面 1365px 可用。 |
| 照片字节自持 | 选中后立即 `snapshotBatchPhoto()` 读入 `ArrayBuffer` 存 IndexedDB（清单键 `batch-upload` + 每张 `draftKey`），再清空 input。 |
| 保存只等落盘 | 拿到 `POST /api/photos` 的 id 即视为已保存；批次创建后进入待整理，预览/识别后台进行。 |
| 写操作幂等 | 批次 `id`、提交 `operation_id` 由客户端 UUID 生成，按载荷签名复用，重试不重复入库。 |
| 版本冲突可恢复 | 收集 409 保留草稿并可「打开原批次」；物品编辑 409 保留表单、提示重新打开；位置编辑 409 保留输入。 |
| AI 只是建议 | 候选默认不勾选，识别结果需「填入表单」后仍要保存；数量默认按 §7.2/#20 规则。 |
| 测试数据隔离 | 所有测试用临时目录，绝不访问 `127.0.0.1:8765`。 |

「随身 / 在用」与「未定位」通过 `GET /api/locations` 的 `system_type`（`carry`/`unlocated`）识别
（`core.isCarry/isUnlocated`），不按短编号判断。

## 4. 未完成项

- 单张照片说明（`photo_notes`）本轮未在前端开放，仅整批说明 `note`（与 §7.2「#6 实现范围」一致）。
- 展示图的候选选择界面（A 官方参考图 / B 抠图 / C 生成图）留待后续；本轮卡片按当前选择显示。
- 物品详情的照片增删不落 IndexedDB：按需求「未保存关闭即放弃」，无需草稿恢复。
- 照片预览就绪轮询（`/api/photos/status`）：收集用本地缩略图、待整理候选在预览就绪后才产生，故未额外轮询；
  极端慢预览下卡片会短暂显示占位 SVG，刷新即更新。
- 浏览器自动化只覆盖「收集→入库」主流程；断网/冲突等更多分支由 node 测试与手工验证覆盖。
- 真实手机系统相机、HEIC 转换、相册权限与扫码仍未在真机验证（需真机）。

## 5. API 缺口

- 无新增后端接口。以下为前端侧限制的记录：
  - **「合并为一件」通过 `POST /api/batches/:id/feedback` 走 AI 重新整理实现**（后端无直接的候选合并接口），
    结果依赖模型是否正确合并，非确定性。属可接受的降级；若后续提供直接合并接口，可移除该路径。
  - 核对弹层遇到 409 时保留表单内容并提示，但未提供像物品详情那样的「重新打开最新版本」按钮（编辑内容未被静默丢弃）。
  - `core.api()` 的错误对象只保留 `error/status/code/batch_id`，丢弃了位置删除失败时的 `counts` 等附加字段，
    位置视图因此用局部 `fetch` 包装以保留这些字段。若后端错误结构继续扩展，建议统一在 `core.api` 透传未知字段。
  - 位置删除失败依赖后端 `counts` 提示改为归档；前端已按 `location_not_empty` 展示关联数量。
  - 展示图候选选择、单张照片说明为已知的前端范围外项，非后端缺口。
