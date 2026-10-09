# 有物 个人库存

手机优先的个人物品库，先完成边整理边盘点。数据保存在这台 Mac，浏览器保存尚未上传的草稿与照片。

## 当前能力

- 统一照片收集、后台按实物归组、紧凑待整理清单，核对后入库。
- 填写修改意见重新识别，保留意见和来源；关闭详情后继续留在待整理。
- 手机相机与相册上传，多张照片，精确、估计、未知数量。
- 分层位置、位置改名、可打印二维码，用手机系统相机打开位置内容。
- IndexedDB 草稿恢复与持久上传队列，重试和并发提交不重复入库。
- 名称、型号、类别、位置与备注搜索；手动确认身份和实物状态。
- 编辑、整条记录移动与数量修正，版本冲突保护和修改历史。
- Obsidian 只读导入，保留原文和来源，重复导入跳过已有记录。
- SQLite 与原照片备份、恢复检查、访问口令登录。

尚未实现：项目推荐与配料、部分移动、预留领用归还、完整离线浏览同步。AI 建议需人工核对后保存。无图片的历史条目可查询编辑，新录入需要照片。

## 启动

需要 Python 3.11 或更新版本。当前环境在 `.venv`，可直接双击 `start.command`。它监听本机 8765 端口，同 Wi-Fi 手机通过终端显示的局域网地址访问。Mac 休眠或进程退出后服务不可访问。

访问口令位于 `data/access-code.txt`，首次运行自动生成。二维码不包含口令，首次访问需要登录。默认先使用家庭局域网 HTTP 试用，尚未提供 HTTPS；正式长期部署需增加可信 HTTPS 反向代理并设置 `INVENTORY_HTTPS=1`。不要将当前 HTTP 端口转发至公网。

在新环境安装：

```sh
uv venv .venv --python python3
uv pip install --python .venv/bin/python -r requirements.lock.txt
.venv/bin/python app.py
```

直接运行默认为 `127.0.0.1:8765`。`start.command` 绑定 `0.0.0.0` 并设置 `INVENTORY_PUBLIC_URL`，保证电脑上打印的标签也指向手机可访问的地址。地址变化需重印标签；建议固定 DHCP 租约。`INVENTORY_DATA` 可覆盖数据目录。

## 开发模式（自动重启）

双击 `start-dev.command`。它沿用普通启动的端口、访问配置与数据目录，监听项目根目录的 Python 文件及 `static/` 下的 HTML、JS、CSS；保存、添加或删除代码文件后自动重启。也可以运行：

```sh
.venv/bin/python app.py --reload
```

终端会显示重启提示；浏览器需手动刷新。按 Ctrl+C 会同时停止监听和服务。普通 `start.command` 仍不自动重启。开发模式继续使用 Waitress，不开启交互式调试器；监督进程不初始化数据库和后台任务，避免重复识别。数据、照片和依赖目录不在监听范围内。修改依赖后需自行安装并重新启动。

重启会中断正在上传的请求和模型调用，持久后台任务会在新进程恢复；测试上传时请等保存完成再修改代码。

## 导入与备份

```sh
.venv/bin/python manage.py import-obsidian '/Users/kun/Documents/ideaverse/2 Resources/05 库存'
.venv/bin/python manage.py import-obsidian '/Users/kun/Documents/ideaverse/2 Resources/05 库存' --apply
.venv/bin/python manage.py backup /绝对路径/库存备份.zip
.venv/bin/python manage.py restore /绝对路径/库存备份.zip /绝对路径/全新恢复目录
```

导入先预览再执行；空位置进入未定位，所有历史条目待复核。原文件只读，完整原文保存在本地数据库，不会被后续重复导入覆盖。恢复只允许写入全新目录。备份包含原照片、预览图及一致数据库快照，不包含访问口令和会话密钥；恢复后首次运行会生成新口令。

数据目录默认权限为仅当前系统用户访问，且被 Git 忽略。上传照片保留原文件，预览图自动缩小并校正方向。照片识别默认经代理 `https://api.concertcalendar.cloud`（可由 `INVENTORY_ANTHROPIC_BASE_URL` 更改）发给云端 Claude；图片使用预览图，不发送原图。重新整理还会发送修改意见与所选候选信息，详见下方“云端 AI 识别”。

## 分类与存量归一

分类和旧值映射以 [taxonomy.json](taxonomy.json) 为准，人读说明见 [分类体系](.agents/skills/inventory-intake-classification/references/taxonomy.md)。`GET /api/categories` 返回 `[{"name":"一级","children":["二级"]}]`，沿用访问认证。核对页和编辑页提供完整分类候选，仍允许手填。模型表外分类会归一为表内建议，原分类写入不确定点或备注并标记需确认；库存写入 API 保留自由文本。

```sh
.venv/bin/python manage.py normalize-categories --data /绝对路径/库存快照
.venv/bin/python manage.py normalize-categories --data /绝对路径/库存快照 --confirmed /绝对路径/确认清单.json
.venv/bin/python manage.py normalize-categories --data /绝对路径/已核对的库存副本 --confirmed /绝对路径/确认清单.json --apply
```

默认通过 SQLite 只读连接输出全部物品的 JSON 核对清单：id、名称、原分类、建议分类、依据、是否需确认、是否改值。不会初始化应用或运行后台任务。预览未传 `--data` 时使用 `INVENTORY_DATA` 或 `data/`；`--apply` 必须显式传 `--data`，环境变量不能代替。

`--confirmed` 文件格式为 `{物品id: 分类}`，分类必须是表内二级分类或没有二级的一级分类；id 必须存在于本次数据目录且不能重复。文件错误在任何写入前报告。确认值优先于所有自动建议，包括原本映射明确的条目。没有列在文件里的、映射明确的改动仍然会写入；未列出的需确认项仍跳过。预览也会显示覆盖结果及 `confirmed: true`。确认文件应保存在本地忽略目录或仓库外，不提交 Git。

`--apply` 写入用户确认或映射明确的变化，其余需确认项跳过。逐件复用编辑事务、版本检查、operation 和 history；原因记录原分类，确认文件指定的条目额外注明“用户确认”。重跑跳过已归一项。单条版本冲突等 HTTP 错误回滚该条并继续；数据库锁定、只读、磁盘满等存储错误及其他意外异常立即停止后续写入，先前成功提交保留。两种情况都会输出 JSON 汇总：`applied` / `failed` 为成功/失败条数；`aborted` 和 `fatal_error` 表明是否因系统错误中止及原因；每行 `attempted` 表示是否已尝试写入，`error` 为 null 或带 `code`（conflict / write_failed）与 `message` 的失败原因。只要 `failed > 0` 或 `aborted`，进程以非零码退出。

分类新增需用户确认后修改 JSON，再同步生成说明表。当前真实库存迁移仍另行安排执行。归一命令只处理库存物品，已有批次草稿候选不在范围内。

## 验证

```sh
.venv/bin/python -m pytest -q
node --test tests/*.test.cjs
CHROME_PATH='/浏览器可执行文件绝对路径' .venv/bin/python tests/browser_smoke.py
```

浏览器测试使用临时数据库，验证手机尺寸下的登录、位置创建、拍照上传、刷新恢复草稿、失败重试、查询、编辑、二维码和页面宽度。实际手机系统相机、照片格式转换、相册权限与真实扫码仍需真机验证。

架构：Flask + Waitress、SQLite WAL、Pillow、原生 HTML/CSS/JavaScript、IndexedDB，无前端构建步骤。服务端使用数据库事务和操作编号保证幂等；数据修正保留前后快照。设计见 [设计文档](docs/design.md)，术语见 [领域术语](CONTEXT.md)。

实现参考：[Flask 文件上传](https://flask.palletsprojects.com/en/stable/patterns/fileuploads/)、[MDN IndexedDB](https://developer.mozilla.org/en-US/docs/Web/API/IndexedDB_API)。

## 云端 AI 识别

新登记且身份为“待确认”的物品自动排队识别；旧记录在“找东西 → 点开物品 → 识别照片”手动启动。候选包含名称、类别、可读型号、证据、可能用途及不确定点。点击“填入编辑表单”，核对后“保存修改”；需要时手动将身份改为“已人工确认”。不会自动更改数量、位置、可用状态或拆分混装物品。

单件识别、批量整理和按修改意见重新整理共用 Anthropic Messages API（`POST /v1/messages`），默认模型为 `claude-sonnet-5-5`。图片发送已缩小、方向校正的 JPEG 预览，不发原图；请求还包含识别提示词，以及填写的整批说明、单张说明（如有）。默认经代理 `https://api.concertcalendar.cloud`（可由 `INVENTORY_ANTHROPIC_BASE_URL` 更改）发给云端 Claude。按修改意见重新整理时，还会发送修改意见和所选候选信息，包括名称、型号、类别、备注、数量等字段，以及位置/照片标识和反馈历史。

识别失败不影响库存保存；任务持久化到 SQLite，服务重启后继续排队。预览缺失、缺少密钥、无效地址、证书校验失败、重定向、不可重试的 HTTP 4xx 或图片总量过大时直接标记失败，可修正后手动重试；连接失败、超时、HTTP 408/429/5xx 等临时错误沿用批量最多三次尝试。发送前限制所有图片 base64 数据合计不超过 20 MiB；超过上限的批次可转为手动整理，或分成较小批次重新收集，直接重试原批次不会减少发送量。

配置使用应用专用环境变量：

| 变量 | 用途 |
| --- | --- |
| `INVENTORY_ANTHROPIC_BASE_URL` | API 根地址，默认 `https://api.concertcalendar.cloud`，不包含 `/v1/messages`；远程地址必须为 HTTPS，HTTP 仅限 localhost/127.0.0.1/::1 本机调试；不跟随重定向 |
| `INVENTORY_ANTHROPIC_API_KEY` | 必填，启动时从 1Password 注入 |
| `INVENTORY_VISION_MODEL` | 可选，覆盖默认模型 `claude-sonnet-5-5` |

API 根地址需有有效端口（如有），不能包含用户信息、查询参数或片段。请求不使用环境或系统配置的 HTTP/HTTPS 代理，仅连接 `INVENTORY_ANTHROPIC_BASE_URL` 指定的服务，避免本机 HTTP 调试请求绕经外部代理。

不读取 shell 中的 `ANTHROPIC_*` 变量，也不读取 opencode 配置。安装并登录 1Password CLI（`op`）后，在项目根目录创建被 Git 忽略的 `.inventory.secrets.env`，内容只写密钥引用，不写实际密钥：

```dotenv
INVENTORY_ANTHROPIC_API_KEY="op://Shared with Grok Bot/CPA/credential"
```

`start.command` 检测到该文件时通过 `op run --env-file .inventory.secrets.env` 注入密钥；`start-dev.command` 也沿用此流程。文件不存在时使用已有的应用专用环境变量启动；缺少密钥时识别任务显示明确提示，仍可保存和手动整理。引用文件存在但 `op` 不可用或解密失败时，启动器会报错退出。

直接运行也需显式注入，并为 worktree 指定它自己的端口（见 `.inventory.env`）：

```sh
source .inventory.env
op run --env-file .inventory.secrets.env -- .venv/bin/python app.py --port "$INVENTORY_PORT"
```

物品详情支持“补拍照片”“从相册添加”和右上角 × 删除照片，每条最多 8 张。增删随“保存修改”一起提交，关闭详情会放弃未保存的照片变更；上传失败时保持详情打开可重试。可删除全部照片，之后仍可补充。删除的是当前物品的照片关联，历史记录与原文件保留。变更照片后先保存，再点击识别更新后的照片。

详情补图保存显示真实上传字节百分比、服务器处理阶段和已等待秒数。可点击“停止上传，保留照片”后重试；连续 30 秒无进展/回复或总计 120 秒停止等待。上传 100% 仅表示数据已发送，收到服务器确认后才保存物品记录。编辑照片失败后的内容仍在当前页面，请勿刷新或关闭。

图片处理已与保存解耦：上传请求只做大小/文件头检查、原文件落盘和任务登记；解码校验、方向校正、预览生成均在独立后台任务执行。物品可引用已保存但尚无预览的照片，页面显示占位并自动更新。处理失败不会回滚库存，原文件保留，可在详情重试生成预览。任务随数据库备份，服务重启后恢复；AI 等待预览就绪，保存不等待 AI。上传发送完成后的等待只用于原文件保存确认。

## 批量整理（试用版）

底部“批量”入口：选择统一存放位置，一次选最多 20 张照片或连续补拍，点击“保存照片并开始整理”。原文件和批次草稿先保存，预览生成和云端 AI 整理在后台执行；候选不计入库存。进度显示已处理照片数，可停止等待转为手动整理。

候选可改名称、型号、类别、位置、数量精度、单位和备注；数量默认未知，身份默认待核对，默认不勾选。相同物品的不同角度可勾选合并（最多 8 张来源照片），数量重置为未知以避免重复计数。可“再拆一条”或删除误识别候选。候选共享原照片，暂不自动裁切定位，也不自动跨照片去重。

“保存整理草稿”保存到 Mac；“将选中条目入库”原子提交已勾选项，重复重试不重复创建，未勾选项留在草稿。编辑时自动保留本机草稿，刷新后进入原批次恢复；另一端已修改版本时不覆盖服务器。批次列表显示最近 50 批。失败识别保留待确认候选，可手动整理。

临时免口令试用：启动时设置 `INVENTORY_NO_AUTH=1`。界面显示“免口令试用”，可直接访问库存；不设置该环境变量重启即可恢复原口令，口令文件不变。此开关仅按用户明确要求启用，默认启动器仍要求口令。

流程决策与原型归档见 [收集与待整理交互决策](docs/intake-review-decision.md)。

## 并行 worktree

通过 Orca 创建 worktree 时，`orca.yaml` 的 setup 钩子运行 `scripts/worktree_setup.sh`：从主 checkout 写时复制一份 `data/` 快照，软链接 `.venv`，并在被 Git 忽略的 `.inventory.env` 中分配一个固定端口（从 8766 起，跳过其他 worktree 已认领或正在监听的端口）。`start.command` 读取该端口，主 checkout 仍为 8765。快照不会与主干同步，需要刷新时删除 worktree 内的 `data/` 后重新运行脚本。不用 Orca 时可手动执行 `scripts/worktree_setup.sh <主 checkout> <worktree>`。

setup 钩子还会复制主 checkout 的 `.inventory.secrets.env`（仅包含 `op://` 引用），新副本权限固定为 `0600`；只在目标 worktree 已将该文件加入 Git 忽略规则时复制，否则提示并跳过。目标已有文件时保留原配置，不复制或落盘解密后的密钥。自动测试使用临时数据目录和假的 HTTP 响应，不调用真实模型；云端连通性实测应单独通过 `op run` 发送合成图片，不使用库存照片。
