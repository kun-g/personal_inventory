# 有物 个人库存

手机优先的个人物品库，先完成边整理边盘点。数据保存在这台 Mac，浏览器保存尚未上传的草稿与照片。

## 当前能力

- 统一照片收集、后台按实物归组、紧凑待整理清单，核对后入库。
- 填写修改意见重新识别，保留意见和来源；关闭详情后继续留在待整理。
- 手机相机与相册上传，多张照片，精确、估计、未知数量。
- 分层位置、编辑层级与短编号、归档和空位置删除、可打印二维码，用手机系统相机打开位置内容。
- IndexedDB 草稿恢复与持久上传队列，重试和并发提交不重复入库。
- 名称、型号、类别、位置与备注搜索；手动确认身份和实物状态。
- 按分类记录属性。能按能力和参数筛选；序列号默认只显示后 4 位。
- 编辑、整条记录移动与数量修正，版本冲突保护和修改历史。
- Obsidian 只读导入，保留原文和来源，重复导入跳过已有记录。
- SQLite 与原照片备份、恢复检查、访问口令登录。

精确数量支持部分移动到另一位置，生成独立库存份额，见 [库存份额移动](docs/features/stock-moves.md)。

尚未实现：完整离线浏览同步。AI 建议需人工核对后保存。无图片的历史条目可查询编辑，新录入需要照片。

## 启动

需要 Python 3.11 或更新版本。当前环境在 `.venv`，可直接双击 `start.command`。它监听本机 8765 端口，同 Wi-Fi 手机通过终端显示的局域网地址访问。Mac 休眠或进程退出后服务不可访问。

访问口令位于 `data/access-code.txt`，首次运行自动生成。二维码不包含口令，首次访问需要登录。默认先使用家庭局域网 HTTP 试用，尚未提供 HTTPS；正式长期部署需增加可信 HTTPS 反向代理并设置 `INVENTORY_HTTPS=1`。不要将当前 HTTP 端口转发至公网。

在新环境安装：

```sh
uv venv .venv --python python3
uv pip install --python .venv/bin/python -r requirements.lock.txt
.venv/bin/python app.py
```

直接运行默认为 `127.0.0.1:8765`。`start.command` 默认绑定 `0.0.0.0`；未配置 `INVENTORY_PUBLIC_URL` 时使用局域网地址，保证电脑上打印的标签也指向手机可访问的地址。已配置的对外地址会保留。地址变化需重印标签；建议固定 DHCP 租约。`INVENTORY_DATA` 可覆盖数据目录。

### 外网访问（Cloudflare Tunnel + Access）

外网入口使用 `https://inventory.guokun.xyz`，由本机 cloudflared 转发到应用的 HTTP 端口。隧道、DNS 和 Cloudflare Access 需要另外配置；配置下方 Access team 和 AUD 后，通过 Access 的请求无需再输入应用访问口令。未配置或 JWT 校验失败时仍可用访问口令登录。不要把应用端口直接转发到公网。

在被 Git 忽略的 `.inventory.env` 中加入以下普通配置；已有 `INVENTORY_PORT` 保持不变，cloudflared 的本机目标端口与它一致（正式服务为 8765，开发 worktree 必须用自己的端口）：

```dotenv
INVENTORY_TRUSTED_PROXY=1
INVENTORY_HTTPS=1
INVENTORY_PUBLIC_URL=https://inventory.guokun.xyz
INVENTORY_ALLOWED_ORIGINS=https://inventory.guokun.xyz
INVENTORY_NO_AUTH=0
INVENTORY_HOST=127.0.0.1
# 可选：两项同时填写才启用 Access 免口令（AUD 从 Access 应用 Overview 读取）
INVENTORY_CF_ACCESS_TEAM_DOMAIN=kugege.cloudflareaccess.com
INVENTORY_CF_ACCESS_AUD=替换为应用的AUD_tag
```

用 `start.command` 或 `start-dev.command` 完整重启，启动器会导出 `.inventory.env` 配置，并保留已有的 1Password 密钥注入。直接执行 `app.py` 不读取该文件，需先 `set -a; source .inventory.env; set +a`，再按自己的端口运行。二维码使用 `INVENTORY_PUBLIC_URL`，切换地址后重印标签。

| 配置 | 行为 |
| --- | --- |
| `INVENTORY_TRUSTED_PROXY=1` | 仅信任本机连接（`127.0.0.1` / `::1`）的一层 `X-Forwarded-Proto`，取最右一项；默认关闭。主机始终使用 Cloudflare 路由后传来的 `Host`，忽略 `X-Forwarded-Host`、`X-Forwarded-For`、端口和路径前缀头，登录限流仍按连接地址计数 |
| `INVENTORY_ALLOWED_ORIGINS` | 可选，逗号分隔的完整 origin（协议、主机和可选端口），逐字精确匹配；不写末尾 `/`、路径、通配符或用户信息。同源写入始终允许；不自动把 `INVENTORY_PUBLIC_URL` 当作允许项。不改变口令、写入标记和 CORS 行为 |
| `INVENTORY_HTTPS=1` | 所有会话 cookie 固定带 Secure，继续使用 HttpOnly、SameSite=Strict；不根据请求头降级 |
| `INVENTORY_HOST` | 启动器绑定地址；默认局域网为 `0.0.0.0`，开启代理信任时默认 `127.0.0.1`。直接运行用 `--host` |
| `INVENTORY_CF_ACCESS_TEAM_DOMAIN` | 可选，`<team>.cloudflareaccess.com` 主机名，不带协议、端口或路径；与 AUD 同时设置，只设置一项会在初始化数据前报错 |
| `INVENTORY_CF_ACCESS_AUD` | 可选，Access 应用的 AUD tag，必须与 JWT 的 aud 匹配；不是签名密钥的 kid，不是应用域名 |

可复制的配置模板见 [.inventory.env.example](.inventory.env.example)。Access 认证只接受 `Cf-Access-Jwt-Assertion` 中通过 RS256 签名、精确 issuer、aud、必需的 exp/nbf 校验的 JWT，允许 30 秒时钟偏差，不信任邮箱等明文头。应用只向配置团队的 `https://<team>/cdn-cgi/access/certs` 获取公钥，不转发 JWT 或 cookie，不跟随重定向，也不使用环境代理。每个进程缓存公钥 1 小时；kid 未命中或缓存过期时刷新，成功和失败的刷新尝试共用至少 60 秒间隔，并发请求合并刷新。轮换恰好遇到限频时可稍后重试或用访问口令；过期缓存刷新失败时不使用旧公钥放行。

JWT 按请求验证，不建立 Flask 登录会话；JWT 缺失、过期、无效，或获取所需公钥失败时回落到访问口令认证，`/api/session` 如实返回状态。独立通过访问口令建立的会话仍然有效。页面内退出只清除应用口令会话；只要浏览器仍通过 Access，后续请求仍会认证成功，需要结束 Access 登录时从 Access 侧退出。Origin 允许列表、写入标记和 cookie 安全设置仍生效，浏览器 actor 仍为 web。

**推荐在家和外出都使用 HTTPS 外网地址。** 开启 Secure cookie 后，普通局域网 HTTP 地址不能保持登录；本次选择保留固定 Secure cookie，不支持同一实例同时通过局域网 HTTP 和外网 HTTPS 登录。仅局域网使用时取消上述外网配置，继续沿用原来的 HTTP 登录。不要为了同时使用两个地址关闭外网服务的 `INVENTORY_HTTPS`。

本机代理必须覆盖或清理客户端传入的 `X-Forwarded-Proto`，保留路由后的 `Host`，且只转发已通过 Access 的请求。应用不信任可能由客户端传入的 `X-Forwarded-Host`；若用 `httpHostHeader` 改写了 Host，需通过 `INVENTORY_ALLOWED_ORIGINS` 显式允许外网 origin。转发协议只信任本机这一跳，本机其他进程也在此代理信任边界内；Access 身份另按上面的 JWT 校验，不因连接来自本机而放行。Waitress 入口在显式启用代理信任时保留转发头，由应用按连接来源筛选；使用其他 WSGI 服务器时也需保留 `X-Forwarded-Proto`，避免重复代理改写。若确实额外绑定局域网地址，局域网直连的转发头仍不受信任。

`INVENTORY_NO_AUTH=1` 不能与 Access JWT 配置、代理信任、非空 Origin 允许列表、`INVENTORY_HTTPS=1` 或外网 `INVENTORY_PUBLIC_URL` 同时使用，应用会在初始化数据前报错退出。这里仅 HTTP 的 localhost / 私有或本机 IP 地址被视为局域网配置；DNS 名称按外网处理。应用无法检测未声明的隧道，部署者仍必须关闭免口令模式。配置错误或登录失败时先查看启动终端。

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

## 数据库升级

服务启动和写库维护命令显式执行版本化迁移；普通数据库连接、导入预览和分类预览不迁移，也不恢复后台任务。可独立检查或升级：

```sh
.venv/bin/python manage.py migrate --data /绝对路径/库存副本 --dry-run
.venv/bin/python manage.py migrate --data /绝对路径/库存副本
```

完整的旧库存在 baseline 这一步只把 `PRAGMA user_version` 从 0 设为 1，原有表结构和内容保持原样；随后的编号迁移会继续执行。当前版本是 2，增加边拍边录的录像表。核对完成满 30 天后，用 `manage.py purge-live-recordings --data <目录>` 删除原始视频（删除前写入该目录的 `live-recordings/purge.log`）。非空数据库升级前自动生成 `backups/pre-migration-<目标版本>-<时间>-<随机编号>.sqlite3`（权限 0600）；任一步失败，整次升级的表结构、数据和版本一起回滚，备份保留。此备份仅含数据库，照片未改动；完整库存备份仍用上面的 `backup` 命令。`backup.json` 记录 `schema_version`，恢复时拒绝超出程序支持范围或与数据库不一致的版本，旧版无该字段的备份仍可读取。

缺表、缺列或仍含已下线项目表的旧备份，正常启动会报错且不改库。普通 `migrate --dry-run` 对这类旧库仍输出 JSON，包含 `legacy_objects`、`extra_objects`、`retired_tables` 和 `validation_error`；需要人工处理时以非零码退出，不创建备份或改动源库。

确认使用恢复副本后，可显式执行冻结的历史升级逻辑：

```sh
.venv/bin/python manage.py migrate --data /绝对路径/恢复副本 --legacy --dry-run
.venv/bin/python manage.py migrate --data /绝对路径/恢复副本 --legacy
```

该入口先备份，再统一补齐历史表列、回填审计主体与默认展示图、删除旧项目专用表，核对结构后登记版本；所有操作同事务。预览和执行结果均在 `retired_tables` 列出待删 / 已删项目表及原行数；`--legacy --dry-run` 会在一致的内存副本上试跑，`rehearsal.success` 表示能否成功，失败时显示原因并返回非零码，源库不变。额外的表、列、索引或视图会列在 `extra_objects` 并提示人工清理，legacy 不会自动删除这些未知对象。`GET /api/meta` 在登录后返回 `schema_version`。开发迁移约定见 [inventory/AGENTS.md](inventory/AGENTS.md#结构迁移)。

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

## 购买参考资料

订单采集产生的结构化 `report.json` 可通过 `manage.py purchase-import` 导入购买资料表，再用 `purchase-match` 按实物名称、型号、规格或平台 SKU 查询候选。结果保留匹配理由、冲突和字段来源；`purchase-correct` 的修正不会被后续导入覆盖。当前提供本地命令行，照片识别与核对界面尚未联动。详情及证据备份边界见 [购买参考资料](docs/features/purchase-references.md)。

## 书籍 ISBN 补全

书籍详情的「按 ISBN 补全」依次查询 Open Library、Google Books，查不到时识别已保存的封面和版权页实拍照片。结果先作为候选，核对并选择字段后才写入结构化属性；保留来源和置信度，可撤销。缺 Key、网络失败、查无结果、ISBN 校验错误均显示原因。Google Key 通过 `INVENTORY_GOOGLE_BOOKS_API_KEY` 由现有 `op run` 注入，新增变量后需用启动器重启服务。接口、密钥引用及限制见 [书籍补全](docs/features/book-isbn.md)。

书籍的公共书目查询会使用环境代理（`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY`）；照片识别仍沿用下方的云端配置。

## 云端 AI 识别

新登记且身份为“待确认”的物品自动排队识别；旧记录在“找东西 → 点开物品 → 识别照片”手动启动。候选包含名称、类别、可读型号、证据、可能用途及不确定点。点击“填入编辑表单”，核对后“保存修改”；需要时手动将身份改为“已人工确认”。不会自动更改数量、位置、可用状态或拆分混装物品。

单件识别、批量整理和按修改意见重新整理共用 Anthropic Messages API（`POST /v1/messages`），默认模型为 `claude-sonnet-5-5`。图片发送已缩小、方向校正的 JPEG 预览，不发原图；请求还包含识别提示词，以及填写的整批说明、单张说明（如有）。默认经代理 `https://api.concertcalendar.cloud`（可由 `INVENTORY_ANTHROPIC_BASE_URL` 更改）发给云端 Claude。按修改意见重新整理时，还会发送修改意见和所选候选信息，包括名称、型号、类别、备注、数量等字段，以及位置/照片标识和反馈历史。

识别失败不影响库存保存；任务持久化到 SQLite，服务重启后继续排队。预览缺失、缺少密钥、无效地址、证书校验失败、重定向、不可重试的 HTTP 4xx 或图片总量过大时直接标记失败，可修正后手动重试；连接失败、超时、HTTP 408/429/5xx 等临时错误沿用批量最多三次尝试。发送前限制所有图片 base64 数据合计不超过 20 MiB；超过上限的批次可转为手动整理，或分成较小批次重新收集，直接重试原批次不会减少发送量。

非流式请求的网络超时随输出预算调整：至少 240 秒，较大预算按 `60 + max_tokens / 30` 秒等待（24,000 tokens 为 860 秒）。这是客户端等待额度，代理或模型提供方仍可能更早超时。

收集页的「边拍边录」用摄像头给出短提示。低分辨率画面会发送到云端模型识别（`POST /api/live/hints`），只在内存中传给模型，不写入库存照片，也不入库；每个会话最多每 2 秒接受一帧，超时或正在处理的旧帧直接丢掉。模型不可用、超时或缺少密钥时仍返回一条可显示的提示，不中断拍摄。用户留下的静帧和提示摘要结束后走原来的批次上传与草稿恢复。提示词在 `inventory/live/prompt.py`。请求、录像事件和页面操作记在数据目录的 `logs/`，可用 `manage.py timeline` 按本地时间回看，字段和保留期见 [日志与复盘](docs/features/activity-log.md)。

模型实现位于 `inventory/models/anthropic.py`，JSON 解析和私有输出诊断统一在 `inventory/models/vision.py`；提示词分别位于 `inventory/recognition/prompt.py`、`inventory/batches/prompt.py`、`inventory/items/prompt.py` 和 `inventory/live/prompt.py`。测试通过 `Context.model` 注入 `FakeVisionModel`（应用测试为 `app.model_context.model`），支持预设文本/JSON、调用顺序及照片文件名；不再配置独立的单件、批次或属性假识别器。`GET /api/meta` 返回当前 `model.name`，新失败任务增加 `error_code`、`retry`、`details.reason`，并继续保留原 `error` 文案。提示词与请求体的全文快照见 `tests/snapshots/`。

配置使用应用专用环境变量：

| 变量 | 用途 |
| --- | --- |
| `INVENTORY_ANTHROPIC_BASE_URL` | API 根地址，默认 `https://api.concertcalendar.cloud`，不包含 `/v1/messages`；远程地址必须为 HTTPS，HTTP 仅限 localhost/127.0.0.1/::1 本机调试；不跟随重定向 |
| `INVENTORY_ANTHROPIC_API_KEY` | 必填，启动时从 1Password 注入 |
| `INVENTORY_GOOGLE_BOOKS_API_KEY` | 可选，书籍 ISBN 补全的 Google Books 回退查询密钥，通过 1Password 注入 |
| `INVENTORY_VISION_MODEL` | 可选，覆盖默认模型 `claude-sonnet-5-5` |
| `INVENTORY_LIVE_MODEL` | 可选，覆盖边拍边录提示模型，默认 `claude-sonnet-5-5`。不影响上面的识别模型 |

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

物品详情支持“补拍照片”“从相册添加”和右上角 × 删除照片，每条最多 8 张。增删随“保存修改”一起提交，关闭详情会放弃未保存的照片变更；上传失败时保持详情打开可重试。可删除全部照片，之后仍可补充。删除的是当前物品的照片关联，历史记录与原文件保留。新增照片后保存会自动排队识别更新后的照片；仅删除或重排照片直接沿用剩余照片的评估，不再调用模型。

详情里默认折叠的「补全建议」提供拍摄角度、背景与反光改善建议，以及按分类属性模式计算的参数缺口；没有列表角标、汇总计数或待办页。照片质量随现有识别一并判断，读取建议不调用模型。补拍保存后自动重新评估，补填保存后对应建议消失。HTTP 为 `GET /api/items/<id>/completion`，MCP 为只读的 `get_completion(item_id)`，详见 [补全建议](docs/features/completion.md)。

详情补图保存显示真实上传字节百分比、服务器处理阶段和已等待秒数。可点击“停止上传，保留照片”后重试；连续 30 秒无进展/回复或总计 120 秒停止等待。上传 100% 仅表示数据已发送，收到服务器确认后才保存物品记录。编辑照片失败后的内容仍在当前页面，请勿刷新或关闭。

图片处理已与保存解耦：上传请求只做大小/文件头检查、原文件落盘和任务登记；解码校验、方向校正、预览生成均在独立后台任务执行。物品可引用已保存但尚无预览的照片，页面显示占位并自动更新。处理失败不会回滚库存，原文件保留，可在详情重试生成预览。任务随数据库备份，服务重启后恢复；AI 等待预览就绪，保存不等待 AI。统一状态查询为 `GET /api/jobs/<kind>/<id>`，MCP 为只读 `get_job(kind, job_id)`；任务编号取提交结果中的 `job`，详见 [后台任务](docs/features/jobs.md)。上传发送完成后的等待只用于原文件保存确认。

## 批量整理（试用版）

底部“收集”入口：选择统一存放位置，一次选最多 20 张照片或连续补拍，点击“保存照片并开始整理”。原文件和批次草稿先保存，预览生成和云端 AI 整理在后台执行；候选不计入库存。进度显示已处理照片数，可停止等待转为手动整理。

候选可改名称、型号、类别、位置、数量精度、单位和备注；说明未提数量时默认精确 1 件（混装为 1 袋或 1 盒），含糊数量保持未知，身份默认待核对，默认不勾选。相同物品的不同角度可勾选合并（最多 8 张来源照片），数量重置为未知以避免重复计数。可“再拆一条”或删除误识别候选。候选共享原照片，暂不自动裁切定位。核对时会按名称、型号和照片相似度提示疑似重复，序列号一致可直接识别同一件；用户确认后才合并到已有物品，照片可取舍至最多 8 张，同一件数量不变、同位置同状态散装追加数量，也可明确新建同款另一件，详见 [候选重复核对与合并](docs/features/candidate-duplicates.md)。

“保存整理草稿”保存到 Mac；“将选中条目入库”原子提交已勾选项，重复重试不重复创建，未勾选项留在草稿。编辑时自动保留本机草稿，刷新后进入原批次恢复；另一端已修改版本时不覆盖服务器。批次列表显示最近 50 批。失败识别保留待确认候选，可手动整理。

临时免口令试用：启动时设置 `INVENTORY_NO_AUTH=1`。界面显示“免口令试用”，可直接访问库存；不设置该环境变量重启即可恢复原口令，口令文件不变。此开关仅按用户明确要求启用，默认启动器仍要求口令。

流程决策与原型归档见 [收集与待整理交互决策](docs/intake-review-decision.md)。

## 并行 worktree

通过 Orca 创建 worktree 时，`orca.yaml` 的 setup 钩子运行 `scripts/worktree_setup.sh`：从主 checkout 写时复制一份 `data/` 快照，软链接 `.venv`，并在被 Git 忽略的 `.inventory.env` 中分配一个固定端口（从 8766 起，跳过其他 worktree 已认领或正在监听的端口）。`start.command` 读取该端口，主 checkout 仍为 8765。快照不会与主干同步，需要刷新时删除 worktree 内的 `data/` 后重新运行脚本。不用 Orca 时可手动执行 `scripts/worktree_setup.sh <主 checkout> <worktree>`。

setup 钩子还会复制主 checkout 的 `.inventory.secrets.env`（仅包含 `op://` 引用），新副本权限固定为 `0600`；只在目标 worktree 已将该文件加入 Git 忽略规则时复制，否则提示并跳过。目标已有文件时保留原配置，不复制或落盘解密后的密钥。自动测试使用临时数据目录和假的 HTTP 响应，不调用真实模型；云端连通性实测应单独通过 `op run` 发送合成图片，不使用库存照片。

## MCP（本机 stdio / Streamable HTTP）

MCP 使用普通 `/api/*` 端点，保留 `X-Inventory-Client: web` 并固定附加 `X-Inventory-Actor: mcp`；浏览器请求不变。旧 `/api/agent/*` 保留一个版本作为 deprecated 转发，固定 MCP actor。actor 是审计标签，沿用单用户会话权限；契约与兼容语义见 [API 契约](docs/api/README.md)。

`inventory_mcp.py` 是独立的 Python 进程，使用[官方 MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)，只通过 HTTP 调用库存应用。先安装锁定依赖并用 `start.command` 启动对应 checkout 的应用，再启动 MCP。MCP 自身不启动 Flask，也不打开 SQLite。当前固定使用 SDK 1.x 维护线；M1 提供 stdio，M2 增加仅本机 Streamable HTTP。OAuth、隧道、公网访问和手机客户端接入暂不提供。

地址按 `INVENTORY_URL` → 进程环境变量 `INVENTORY_PORT` → 脚本所在 checkout 的 `.inventory.env` 中 `INVENTORY_PORT` → `http://127.0.0.1:8765` 解析；`--checkout /绝对路径` 可指定配置归属。启动客户端的工作目录不影响选择。隐式回落到 8765 时会向 stderr 明确警告。显式 URL 必须是 HTTP(S) origin；明文 HTTP 仅允许 loopback 地址（含 localhost），其他主机必须使用 HTTPS。口令从同一 checkout 的 `data/access-code.txt` 读取；自定义数据目录用 `INVENTORY_DATA` 指定（环境变量优先于 `.inventory.env`，相对路径相对 checkout）。指定其他 URL 时也要把 `INVENTORY_DATA` 指向该实例的数据目录。服务端启用免口令模式时，通过 `/api/session` 自动识别，无需读取口令文件。请求附带 `X-Inventory-Client: web` 和与服务地址一致的 `Origin`。

开发验证只用 worktree 端口或临时应用。8765 是真实库存，测试不得访问。不要把不同 worktree 的 MCP 注册为同一个名称；下面示例在目标 checkout 中运行，名称 `inventory-local` 可改成该 worktree 的专属名称。

**stdio（默认）**：客户端自动启动 MCP 进程，原有注册方式保持不变。直接运行 `inventory_mcp.py` 与传 `--transport stdio` 等价。

```sh
inventory_checkout="$(pwd -P)"
uv pip install --python "$inventory_checkout/.venv/bin/python" -r requirements.lock.txt

# Claude Code
claude mcp add --transport stdio --scope local inventory-local -- \
  "$inventory_checkout/.venv/bin/python" "$inventory_checkout/inventory_mcp.py"

# Codex
codex mcp add inventory-local -- \
  "$inventory_checkout/.venv/bin/python" "$inventory_checkout/inventory_mcp.py"
```

需要固定实例时，Claude Code 可在 `--transport` 前加 `--env INVENTORY_URL=http://127.0.0.1:8767 INVENTORY_DATA=/绝对路径/data`；Codex 可加 `--env INVENTORY_URL=http://127.0.0.1:8767 --env INVENTORY_DATA=/绝对路径/data`。端口请以目标 checkout 的 `.inventory.env` 为准。命令语法见 [Claude Code MCP](https://code.claude.com/docs/en/mcp) 和 [Codex MCP](https://developers.openai.com/codex/mcp)。

**Streamable HTTP（仅本机）**：先在独立终端启动并保持运行，客户端通过 `/mcp` 连接。默认监听 `127.0.0.1:8760`，避开 worktree 从 8766 起分配的端口；`--port` 只设置 MCP 端口，禁止选 8765 或与库存后端相同的端口。库存后端仍由上面的 `INVENTORY_URL` / `INVENTORY_PORT` / `.inventory.env` 决定。多个 worktree 同时运行 HTTP MCP 时，分别选不同的空闲 MCP 端口，并使用不同注册名称。

每次成功绑定监听地址后生成随机 bearer token，原子写入对应数据目录下的 `mcp-http-127.0.0.1-8760.token`（文件权限 `0600`，不进 Git）。其他地址/端口使用对应文件名，IPv6 的 `:` 替换为 `_`；启动终端只打印文件路径，不打印令牌。所有 HTTP 请求都必须带 `Authorization: Bearer <token>`，缺失、错误或上次启动的令牌返回 401。库存应用的访问口令仍由 MCP 独立读取并登录。

```sh
# 在目标 checkout 中运行；库存应用须已启动
.venv/bin/python inventory_mcp.py --transport streamable-http --host 127.0.0.1 --port 8760

# 另开终端，把路径改为启动日志显示的 token 文件
inventory_token_file='/绝对路径/data/mcp-http-127.0.0.1-8760.token'

# 注册到 Claude Code，header 保存于客户端的本机配置
claude mcp add --transport http --scope local inventory-http http://127.0.0.1:8760/mcp \
  --header "Authorization: Bearer $(cat "$inventory_token_file")"

# 或注册到 Codex，通过环境变量发送 bearer header
codex mcp add inventory-http --url http://127.0.0.1:8760/mcp \
  --bearer-token-env-var INVENTORY_MCP_TOKEN
export INVENTORY_MCP_TOKEN="$(cat "$inventory_token_file")"
codex
```

重启 HTTP 服务会轮换令牌：Claude Code 需更新 header（例如 `claude mcp remove --scope local inventory-http` 后重新执行上面的注册命令）；Codex 需重新读取文件并从该终端启动新会话。重复启动同一监听地址失败时，不覆盖正在运行服务的令牌文件。不同监听地址/端口使用独立令牌文件。stdio 不生成或要求 token。

正常停止（含 Ctrl+C / SIGTERM）和启动失败会清理本次生成的令牌文件；已被其他启动替换的文件会保留。发布和清理共用跨进程文件锁，避免旧实例退出时误删新实例的令牌；同目录下保留对应的空 `.lock` 文件，不含令牌，运行或重启期间请勿删除。强制终止（如 SIGKILL）可能留下旧令牌文件，下次成功启动仍会轮换令牌。macOS 监听不启用 `SO_REUSEADDR`，已有通配地址监听占用该端口时会拒绝启动；停止后若系统尚未释放端口，请稍候重试或另选端口。端口占用或重复启动会提示停止已有服务或选择其他 `--port`，不打印异常堆栈。无效的后端 URL（包括端口和 IPv6 格式错误）会作为启动参数错误显示。

也可用 `--host ::1 --port 8760` 启动 IPv6，两个客户端的 URL 相应改为 `http://[::1]:8760/mcp`，令牌文件为 `mcp-http-__1-8760.token`。监听地址只接受字面值 `127.0.0.1` 或 `::1`；`0.0.0.0`、`::`、局域网地址和主机名均会在启动前被拒绝。客户端须使用与监听地址、端口一致的 URL（不要替换成 `localhost`）；HTTP 请求的 Host 以及出现时的 Origin 必须匹配该地址，防止 DNS 重绑定和其他网站跨源访问。

HTTP MCP 面向持有本机令牌的客户端，不提供 OAuth，也不对外共享。HTTP 注册不会自动启动服务，也不向服务传递后端的 `INVENTORY_URL` / `INVENTORY_DATA` 等配置；需要固定后端实例时，在启动 MCP 的终端设置这些环境变量。按 Ctrl+C 停止服务；两种传输共用工具、版本检查、history 与持久幂等回执。

两种传输提供相同的 39 个工具。同步工具在线程中执行，共享的库存 HTTP 客户端串行处理请求、登录重试和关闭，避免并发修改登录会话；等待后端时不会阻塞 MCP 事件循环。工具超时结束等待，不会中止已启动的后端请求；持锁线程结束前，后续请求仍排队，已超时的排队请求也可能稍后执行，请用相同参数和 `request_key` 重试。客户端关闭最多等待锁 5 秒，超时会提示并跳过关闭，避免卡住退出；不会强行关闭线程仍在使用的连接，由进程退出回收，嵌入调用方也可稍后再次调用 `close()`。

Orca 中的 **Codex / Claude Code 终端会话**使用各自客户端的 MCP 配置。在对应 Orca worktree 终端执行相应的 stdio 或 HTTP 注册命令，然后开启新的对应客户端会话；使用 HTTP 时保持服务终端运行。HTTP Codex 要在新终端中先执行上述 `export INVENTORY_MCP_TOKEN=...` 再启动 `codex`，Orca 新终端不会自动继承另一个终端 export 的变量；Claude Code 使用已注册的 header。例如，使用 stdio 时完成 Codex 注册后：

```sh
orca terminal create --worktree current --command 'codex' --json
```

这条 Orca 命令启动 Codex 会话；MCP 注册仍由 `codex mcp add` 完成。使用 Claude Code 时把命令中的 `codex` 换成 `claude`，并先执行 Claude Code 的注册命令。

本机 HTTP 端到端测试：`.venv/bin/python -m pytest -q tests/test_mcp_http.py`。测试使用临时库存、动态本机端口和官方 MCP HTTP 客户端，验证令牌与文件权限、只读查询、写入回放、重启后的幂等与令牌轮换、Host/Origin 拒绝、照片路径限制和请求体上限；IPv6 不可用的环境会跳过 IPv6 场景。

| 工具 | 用途 |
| --- | --- |
| `search_items`、`get_item` | 按名称、型号、分类、位置和状态查询；详情包含物品字段、历史及识别状态 |
| `list_locations`、`list_review_queue` | 位置和待整理候选；指定 `batch_id` 可查询收集、重新整理的进展 |
| `list_consumables` | 耗材属性的补货、动态临期和干燥剂提醒清单 |
| `update_consumable` | 记录总余量、已补货、已更换干燥剂；属性版本、回执与可撤销历史 |
| `get_location_audit`、`list_due_location_audits` | 一个位置的应有物品和是否到期；到了周期的位置 |
| `list_missing_findings`、`place_found_item` | 待查清单；找到后一次归位并关闭待查 |
| `get_photo` | 将预览作为 MCP 图片交给 agent；未完成预览时提示稍后重试 |
| `update_item`、`revert_change` | 修改指定字段；按历史编号恢复 before 快照 |
| `create_item`、`commit_candidates` | 直接新建库存；核对选中候选并原子入库 |
| `get_candidate_duplicates`、`merge_candidate` | 只读疑似重复和合并预览；复述方案并获用户确认后，使用预览版本原子合并照片、属性和数量，返回 `merge_id` |
| `collect_photos`、`request_reorganize` | 收集照片进入后台整理；提交候选修改意见 |
| `create_location`、`start_recognition` | 创建位置；触发单件识别，复用已有排队、运行或完成任务 |
| `update_location`、`delete_location`、`archive_location` | 编辑、删除空位置、归档/取消归档；返回位置撤销参数 |
| `record_location_audit` | 提交一次位置巡检，或撤销该位置最近一次。周期由服务端计算；可以顺手记使用频率 |
| `decide_idle_candidate` | 确认巡检小结里的一条闲置候选：保留、送人、卖掉或丢弃 |
| `get_item_attributes`、`search_attributes`、`set_item_attributes` | 按分类读取或整份替换属性，并按能力、参数精确筛选。值和证据默认打码，`reveal=true` 才看原文。写回打码值会保留原值。`set_item_attributes` 必须带 `request_key`。属性撤销走 `revert_change` 且 `entity=attributes` |
| `move_stock` | 将精确库存原子移动到另一个位置的新份额；自动读版本，重试复用 request_key |
| `get_showcase_candidates`、`get_showcase_image` | 只读展示图候选与图片 |
| `submit_showcase_candidate`、`set_item_showcase`、`request_item_cutout` | 提交/选择展示图候选或重新抠图 |

属性按分类模式写在独立的 `item_attributes` 文档里，不进入物品原有字段。写入走统一写操作管线。模式、来源、置信度和试跑见 [docs/features/attributes.md](docs/features/attributes.md)。`search_items` 额外接受 `capability`，以及成对的 `parameter` 和 `value`。

stdio 下，`create_item` 的 `photos` 接受 `[{"path":"/绝对路径/照片.jpg"}]`、`[{"url":"https://…"}]`、`[{"base64":"…"}]` 或 `[{"photo_id":"<sha256>.preview.jpg"}]`，每张只提供一种来源；最多 8 张，单张 20 MiB。`collect_photos` 用相同结构，最多 20 张。HTTP 下默认仅接受 base64 和 URL 来源；只有显式设置非空 `INVENTORY_PHOTO_DIRS` 才接受白名单内的 path，不接受 photo_id 来源。

HTTP 未配置有效白名单时，在解析照片路径和符号链接之前就拒绝 path；配置后仍校验解析后的目标必须位于白名单内。HTTP 的 photo_id 来源限制对入库、收集和展示图候选统一生效，并先于回执查询。base64 在工作线程中每次调用只解码一次，摘要和上传复用这些字节，上传前的摘要复核也在工作线程执行，幂等指纹保持不变；命中回执时仍跳过上传。

**HTTP 单次 JSON 请求体上限为 32 MiB**，计算 base64 编码后的字节及所有照片、其他参数的总量，并非每张照片 32 MiB；超过时返回 HTTP 413，错误明确给出上限并提示缩小照片或分批提交。有 Content-Length 和分块传输都执行同一上限。单张原始照片仍最多 20 MiB；多张大照片需要分次提交，单次可容纳的张数还取决于编码后的总大小。stdio 沿用原限制。两个照片工具的说明同时包含 HTTP 限制。

URL 下载使用独立 HTTP 会话，不携带库存 cookie。下载仅允许公网：检查主机及全部 DNS 地址，连接固定到已检查 IP，每次跳转重新检查（最多 5 跳）；包含 DNS、响应头与正文的总时限为 60 秒。回环、私网、链路本地、未指定、组播及保留地址均拒绝。

本机输入只接受普通文件，拒绝设备、FIFO 与目录。`INVENTORY_PHOTO_DIRS` 可放在进程环境或 checkout 的 `.inventory.env`（环境优先），用系统路径分隔符分隔允许目录（macOS/Linux 为 `:`），例如 `/Users/me/Photos:/Users/me/Scans`；相对目录锚定注册 checkout，符号链接按最终目标判断。stdio 未设置时允许读取任意位置的普通文件，设置为空则禁用本机文件；HTTP 未设置或设为空均禁用，白名单检查发生在文件读取与摘要计算之前。base64 支持空白和 MIME 折行；是否带 data URL 前缀或换行不影响同一内容的重放。两个照片写工具从内容摘要、回执查询到全部上传和最终写入，共用 50 秒总时限；超时后可用相同参数重试。

`create_item.fields`、`update_item.changes` 和 `commit_candidates.changes[候选id]` 支持[需求文档第 9 节](docs/requirements.md#9-api-契约)的物品字段。直接 `create_item` 时数量默认 `quantity=null, precision=unknown`；自动整理候选遵循下方说明数量规则，身份默认 `identity=pending`；明确核实后才可传 `identity_verified=true` 并将身份设为 `confirmed`。分类规则、分类表、领域术语分别以 `inventory://classification`、`inventory://taxonomy`、`inventory://context` 提供。用户可授权 agent 直接核对入库，是否逐次确认交给客户端。

`collect_photos` 支持 `note`（整批说明）与 `photo_notes`。单张说明的键可以是 `photos` 输入数组从 1 开始的字符串序号，例如 `{"1":"正面","2":"包装标签"}`，也可以是本批已知的 photo_id。上传后按输入顺序映射为实际照片 id，再去重保存；同一照片的多个键给出不同说明时会报错，避免丢失原文。`submitted_notes` 保留调用方原始键和文字，`result.note` / `result.photo_notes` 是后端保存的说明。

说明原文保存为识别参考数据，并保留在相关候选的备注中。用户给出的明确数量（如「3 块」「两袋」）写入候选精确数量；带具体数值的估计（如「大概 40 根」）写入估计数量。后端从引文解析唯一数值，核对单位紧随数值、精度和完整原文边界，备注注明「数量来自说明」及原话。同一说明来源中同一数字位置仅供一个候选使用，拆分不能复制数量；不同来源或位置可分别引用。「几十个」、范围、否定、指令式数量或提取校验不通过时保持未知；完全未提实物数量时默认精确 1 件，混装为 1 袋或 1 盒。金额、时长、包装与长度容量尺寸规格、照片张数不算实物数量，也不采纳模型的照片计数。估计、含糊与金额检查只作用于数字所在小句，型号和名称中的数字不参与件数解析。合并多个候选或多张各有说明的照片后，后续重新整理仍保持未知，用户可手动核对数量。讲解转写可作为 `photo_notes` 走同一路径。每段最多 1,000 字，整批与单张说明合计最多 3,000 字。相同照片和说明复用原批次；说明不同时返回 409，不覆盖原批次。已分组照片、每组讲解和视频来源的专用入口仍是后续接口提案，本次不实现视频处理或按组建立候选。

写工具生成稳定 `operation_id`；除 `merge_candidate` 要求显式传入已核对的预览版本外，自动读取所需的最新版本，库存新建、修改、候选入库、撤销的 history 原因均带 `[agent]`。相同服务地址与调用参数默认视为同一操作：本机路径使用路径字符串与文件内容 SHA-256，同一路径换了照片会生成新操作，同一内容重放；base64 使用解码后字节的 SHA-256。URL 使用原始字符串，**同一 URL 换了内容需要新的 `request_key`**。`create_item` 和 `collect_photos` 先读取本机内容摘要/解码 base64，再查询持久回执；命中时跳过 URL 下载和全部上传。收集回执也保留后端按照片去重到其他批次的结果。服务端回执支持丢失响应和 MCP 重启后的重试。若有意再次执行同样的修改，传新的 `request_key`；发生 409 版本冲突时先重新查看。

使用持久操作回执的工具以 `replayed: true` 标记历史回执（包括并发重叠后由服务端返回的回执），不代表本次刚写入或仍然生效；正常写入返回 `replayed: false`。`start_recognition` 重放另附 `current_job`，表示物品最新识别任务（可能是后续任务）；其他当前状态用 `get_item` 或 `list_review_queue` 查询。位置复用稳定 id，重新整理复用反馈 id。`revert_change` 撤销物品或位置都必须提供非空 `request_key`，每次新的撤销使用新值、重试复用原值；它会覆盖目标历史之后的字段修改，并新增历史。撤销 agent 新建或候选入库时标记 `disposed`，不物理删除物品或照片。

候选合并用 `revert_change(entity="candidate_merge", item_id=merge_id, history_id=0, reason=..., request_key=...)` 整次撤销，恢复物品、属性并将候选退回待核对；后续变动仍须先撤回。合并会按取舍写入识别属性（包括序列号，响应保持打码），普通确认入库只保留候选属性。

`create_location`、`collect_photos`、`start_recognition` 不写入物品 history；请求中的 `[agent]` 原因不构成物品历史审计。`request_reorganize` 的意见保存在批次反馈中。位置编辑、归档、删除和撤销写入独立 `location_history`，见下方位置管理。

全部工具有 `readOnlyHint`、`destructiveHint`、`idempotentHint`、`openWorldHint`。可自动允许只读工具，写工具是否自动允许由用户决定。Claude Code 可在项目 `.claude/settings.local.json` 中合并以下名单：

```json
{"permissions":{"allow":[
  "mcp__inventory-local__search_items",
  "mcp__inventory-local__get_item",
  "mcp__inventory-local__list_locations",
  "mcp__inventory-local__list_review_queue",
  "mcp__inventory-local__get_candidate_duplicates",
  "mcp__inventory-local__list_consumables",
  "mcp__inventory-local__get_photo",
  "mcp__inventory-local__get_location_audit",
  "mcp__inventory-local__list_due_location_audits",
  "mcp__inventory-local__list_missing_findings",
  "mcp__inventory-local__get_item_attributes",
  "mcp__inventory-local__search_attributes",
  "mcp__inventory-local__get_showcase_candidates",
  "mcp__inventory-local__get_showcase_image"
]}}
```

支持工具审批配置的 Codex 版本可在 `[mcp_servers.inventory-local]` 下设置 `default_tools_approval_mode = "writes"`，使只读工具自动允许、写工具询问；逐工具覆盖见官方 MCP 文档。`enabled_tools` 只控制工具是否暴露，并不表示自动批准。Orca 终端中的会话沿用该客户端权限设置。

验证命令：`.venv/bin/python -m pytest -q` 和 `node --test tests/`。`tests/test_inventory_mcp.py` 使用临时目录、随机端口和固定假识别器，通过真实 stdio 子进程验证完整收集、核对、撤销、重试流程；不依赖实时模型，也不访问 8765。

## 库存份额移动与项目下线（#58）

`move_stock` / `POST /api/items/:id/move` 将精确现存量拆到另一位置的新份额，源份额数量减少，目标份额数量增加，历史和回执一起提交。项目记录、项目库存动作、可用量投影与两个项目 MCP 工具已移除；当前 MCP 共 38 个工具。

已有数据首次启动会自动备份数据库到 `data/backups/before-remove-projects-*.sqlite3`，随后事务删除项目专用表；照片、物品、历史、回执、移动和候选合并事件保留。维护时可先运行 `manage.py remove-projects --data <目录> --dry-run`，再以 `--apply` 执行。此数据库备份只用于该迁移回退；完整照片备份仍使用 `manage.py backup`。详见 [库存份额移动与升级](docs/features/stock-moves.md)。

## 位置管理（#29）

位置页的「编辑 / 管理」可修改名称、唯一短编号与上级位置，或归档、取消归档、删除空位置。移动到自己或子孙位置会被拒绝；二维码始终使用同一位置 ID。归档仅作用于当前位置，不递归子位置；新建物品和收集照片的位置选择隐藏归档位置，查询、已有物品编辑和待整理仍可显示原位置。草稿和上传队列已选择的归档位置保留并标注「已归档」；已删除位置保留提示，队列收到位置不存在错误后可「改选位置后重试」，保留本机照片与已上传照片。原有物品和批次 API 仍接受明确指定的归档位置，避免破坏既有草稿和客户端。MCP create_item 和 collect_photos 采用结果警告方案：归档位置的成功结果（含重试）附 warnings，代码为 location_archived，请核对位置；写入后查询位置失败或超时则附 location_status_unknown「无法确认位置状态」警告，仍返回成功与原操作回执。

删除要求没有任何物品（含已处理物品）、物品历史、子位置、其他位置历史中的上级引用或批次引用（含候选与反馈快照）；失败返回 HTTP 409、`code=location_not_empty`、`counts: {items, children, batches, history, location_history}` 和非零 `reasons`，提示改用归档。history 和 location_history 分别按物品历史的位置引用与其他位置历史的 parent_id 引用计数，一行 before/after 都引用时计一次，保证移走物品或子位置后仍可直接撤销移动；子位置已删除，其历史引用仍计入。删除保留审计快照；短编号可被新位置使用，原位置 ID 只能通过撤销恢复。MCP create_location 重建已删除位置需新的 request_key，或先撤销删除以保留原 ID。

系统位置「未定位」「随身 / 在用」不能删除、归档或修改短编号，可以改显示名称。身份仅由两个固定 ID 决定，返回 `system_type=unlocated/carry`，未定位筛选按此字段判断；普通位置的名称、编号与历史快照不能赋予系统身份。启动迁移在写事务中补建这两个固定 ID 的位置；POST 创建接口禁止使用这两个保留 ID。若 UNLOCATED 或 CARRY 编号已被普通位置占用，仅记录迁移警告，需改普通位置编号后重启，不自动合并。启动时发现系统位置已归档，会取消归档、递增版本并记录 location_history；重复启动不再改变版本或追加历史。

以下新增写接口都要求 `version`、UUID `operation_id` 和非空 `reason`；结果附 `history_id`，版本逐次递增（包括删除和恢复）。相同编号和请求返回原回执，重复编号用于不同请求返回 409。`GET /api/locations` 增加 `version`、`archived`、`is_system` 和 `system_type`；原 PATCH 仍只需 `name`、返回 `{ok:true}`，同时递增版本并记录改名，避免覆盖新客户端的编辑。

| 方法 / 路径 | 额外字段 / 行为 |
| --- | --- |
| PUT `/api/locations/:id` | 只传要改的 `name`、`code`、`parent_id`；`parent_id: null` 移到顶层 |
| POST `/api/locations/:id/archive` | `archived: true/false` |
| DELETE `/api/locations/:id` | 成功返回 `id`、`deleted: true`、递增的 `version` 和 `history_id` |
| GET `/api/locations/:id/history` | 按新到旧返回位置历史，删除后仍可读取 |
| POST `/api/locations/:id/revert` | `history_id`；恢复该条历史的 before 快照，仍校验短编号、父位置和环；删除后先撤销最近的删除 |

MCP 新增 `update_location(location_id, changes, reason, request_key)`、`delete_location(location_id, reason, request_key)`、`archive_location(location_id, reason, request_key, archived=true)`，均要求非空 `request_key`，自动取版本、持久重试并添加 `[agent]` 原因。结果的 `undo.arguments` 可传给 `revert_change` 并补 `reason` 和新的 `request_key`；`entity="location"` 时，其兼容参数 `item_id` 填位置 ID，默认仍撤销物品。每次新的位置编辑、归档、取消归档、删除或撤销都使用新 request_key，同一次动作的网络重试复用原值；即使原因相同，也不能将上次动作的键用于下一次状态切换。前端以当前版本和请求内容区分新动作。撤销后缀超过原因长度时截断原因为后缀留位，不拒绝合法撤销。撤销会覆盖目标历史之后的字段修改；父位置已删除或短编号被占用时先解决冲突再恢复。新增工具是写工具，沿用 stdio 客户端审批和 HTTP bearer / Host / Origin 权限规则。

## 耗材补货与临期（#35）

「库存 → 补货清单」查看补货、临期和干燥剂待办，可跳转物品详情核对属性。完整卡片与购物清单交互留给前端选型。耗材余量、阈值、有效期、防潮及干燥剂更换日期都存入 #32 的耗材属性，不解析备注，不修改物品库存数量。

`GET /api/consumables` / MCP `list_consumables` 支持 `filter=attention/all/restock/expiry/moisture`，显示预计可用天数和速度来源。有效余量下降段累积满 7 天时估算历史速度，否则先用名称和单位匹配的默认值；同日更正和撤销会修正观测序列，重复记录相同余量仍保留日期。当前估计量随距上次观测的天数递减，用完日固定，临期包含缓冲天数；不能估计时才用 `days` 临期窗口（默认 30）。防潮按上次更换干燥剂满 30 天提醒，卡片固定提示「打印前先烘干」。

`POST /api/consumables/<id>/actions`（及 agent 别名）/ MCP `update_consumable` 支持 `record_remaining`、`restock`、`replace_desiccant`。前两种填写变更后的总余量与精度、单位，后一种记录今天；全部经过 `inventory.operations.apply`，检查属性版本并保存幂等回执和历史。阈值/有效期用既有属性编辑，撤销用 `revert_change(entity=attributes)`。买前仍用 `search_items` 查重。

字段、规则和接口见 [耗材功能说明](docs/features/consumables.md)，验证见 [Issue #35 验证记录](docs/validation/2026-10-09-issue-35.md)。

## 数字家当（#131、#132、#138）

订阅、会员、域名、服务器和手机号单独记，不进物品库存。「库存」页顶部的数字家当卡片显示每月合计和风险条数，点进去看每月折合、未来 30 天要扣的钱（另列不知道扣费日、没算进来的条目，可以直接去补）、风险清单和按分组的全部条目；「＋ 新建」可以直接建号码，号码可以以后补；详情里可以改全部字段、取消订阅、记一笔扣费、显示完整号码和勾掉已换绑的账号。字段、汇总规则、收件箱导入和网页说明见 [数字家当](docs/features/digital-holdings.md)。浏览器测试：`.venv/bin/python tests/browser_digital.py`。

## 位置巡检（#37）

打开一个位置（扫码仍是 `/?location=<位置 id>`，或从位置列表选中）后，`GET /api/locations/:id/audit` 给出**直接**放在这里的应有物品，不含子位置，也不含已处理（`disposed`）和待到货（`incoming`）。用户逐件标 `present`（在）或 `missing`（不在），可以跳过使用频率，并列出多出来的东西。`POST /api/locations/:id/audits` 一次写完：清单必须和当前应有物品一致，否则 `409 audit_stale` 并返回当前编号。不在只新增一条待查，不删除、不改实物状态、不改位置。频率没填或没变时不写物品 history；频率变了才写。多出来的物品带上已上传的实拍预览编号才入库（身份待确认、数量未知，history 原因即本次巡检原因）；没有照片只记待拍照，下次带同一 `observation_id` 和照片再入库。相同 `operation_id` 和相同的原因、清单、多出物品返回原回执。`POST .../audits/:audit_id/revert` 只能撤销该位置最近一次，把这次新建且仍未被修改的物品标为已处理；把这次写下且之后没再改过的频率恢复回去，并重新打开这次关掉的待查。撤销回执包含位置，同一个 `operation_id` 换位置不会当成重放。

巡检周期不由调用方指定。默认 90 天；该位置在 30 天内有 5 次及以上物品搬入、搬出或在此新建时，缩短为 30 天。计划上的 `interval_days`、`change_count` 和 `next_due_at` 按这个规则现算。`GET /api/audits/due` 只列出到期或从未巡检的位置。未定位和随身 / 在用没有周期，也不出现在待巡检里。没有推送。

`GET /api/audits/findings` 是待查清单。`POST /api/audits/findings/:id/place` 一次把物品放到指定位置并关闭这件上所有未关闭的待查；位置有变化时返回 `history_id`，位置没变时不写物品 history。未定位不能作为归位处。超过 180 天才在清单上提示确认处理，不改 `condition`。已处理的物品不能靠归位自动恢复。

提交结果里的 `idle_candidates` 是本位置的闲置候选：使用频率为很少或没用过，入库已满 90 天，这次又在位。`POST /api/audits/idle` 在用户确认后写入保留、送人、卖掉或丢弃。送人、卖掉、丢弃都是现有的 `disposed`，去向写在备注一行里。备注或状态有变化时返回的 `history_id` 可以用物品撤销恢复；同一天重复保留且没有变化时不写 history。不记录上次使用时间。

确认位置、记使用频率、归位、撤销和闲置处理都通过 `inventory.operations.apply` 写入。物品列仍由物品领域在同一事务里更新，不另开一条回执。

交互原型（内存数据，不写库存）在 [static/prototypes/audit/index.html](static/prototypes/audit/index.html)，手机宽度 390px。正式界面会并入前端重做。详情见 [docs/features/location-audit.md](docs/features/location-audit.md)。

MCP：`get_location_audit` 读计划，`list_due_location_audits` 看待巡检，`list_missing_findings` 看待查，`record_location_audit` 提交或撤销，`place_found_item` 归位，`decide_idle_candidate` 确认闲置候选。写操作要非空 `request_key`（新的一次用新值，重试复用），原因自动加 `[agent]`。照片不在巡检工具里上传。

## 物品展示图（#18）

物品的实拍预览就绪后，独立持久队列自动用本机 Swift Vision 生成 `<sha>.cutout.webp`（透明、裁到主体、最长边 1024）和 `<sha>.showcase.jpg`（1024 方形合成图）。先填补封闭空洞，保留预览图中的原像素；环形物品的真实孔洞也可能被填上。没有主体记为 `fallback`，工具缺失、超时或处理错误记为 `failed`，原图、预览和入库不受影响。失败可通过 MCP 请求重新抠图；运行任务记录开始时间，超过 120 秒的任务由 worker 回收重排，数据库恢复后无需重启。迟到的旧尝试不能覆盖新任务的产物或状态。预览未就绪时等待，预览失败需先重试预览。存量物品自动补任务，参考/生成候选不会进入实拍抠图队列。只有服务入口 `app.py` 显式使用 `create_app(start_workers=True)` 才启动后台线程并恢复 running 状态；默认工厂供 `manage.py` 等维护调用，不启动或重置任务。自定义 WSGI 服务也需显式开启该参数。物品照片/分类变化用事务内标记保留，写入响应和预览完成后唤醒展示图 worker；无任务、输入变化或过期任务时仅只读检查，不持写锁扫描库存。

macOS 14 或以上安装 Xcode Command Line Tools 后编译（只编译一次；服务不在请求中调用编译器）：

```sh
mkdir -p scripts/cutout/bin
xcrun swiftc -O -target "$(uname -m)-apple-macosx14.0" scripts/cutout/cutout.swift -o scripts/cutout/bin/cutout
# 可选：使用另一个已编译工具的绝对路径
export INVENTORY_CUTOUT_TOOL=/绝对路径/cutout
```

二进制目录被 Git 忽略。非 macOS 或没有已编译工具时，展示图任务失败并显示说明，其他功能照常运行。因工具缺失或无法启动而失败的任务在可执行工具出现后自动重试一次，仍失败需手动重试；输入/遮罩产物缺失与工具缺失分开提示，其他失败仍由用户手动重试。工具协议为 `cutout <preview.jpg> <output-directory>`，输出 `{"instance_count":N}`；N>0 时写与预览同尺寸的 `mask.png`。后台工具限时 60 秒，不联网。自动化测试使用假工具；可选真实用例用 `INVENTORY_TEST_VISION=1 .venv/bin/python -m pytest tests/test_showcase.py -k real_vision -q`，只处理临时合成图，不读取真实库存。

背景按分类选：电子元器件、开发板与模块、电子工具与耗材、数码设备、电脑与配件、家电为深色；书籍与资料、衣物和配饰为暖色；其余浅灰。分类名称和旧值仍来源于 `taxonomy.json`。共享照片仅保留一个 JPEG，使用最早创建的关联物品分类（同时间按 id）；分类变化后后台重新生成。每件物品的 CSS 背景始终按自身分类决定。

`GET /photos/<sha>.cutout.webp` 和 `GET /photos/<sha>.showcase.jpg` 是新增变体，未就绪、失败或文件丢失时返回原预览；预览也未就绪时沿用占位图。列表卡片用透明图叠 CSS 背景；确认采用的参考/生成图显示其预览及固定标记。本次没有新增候选选择界面，详情大图沿用已选择的展示图，照片管理仍显示实拍；完整候选栏和来源链接界面留待后续。

物品级选择独立保存 `cutout / reference / generated / original`、版本、确认状态和选择历史，默认 cutout（未就绪则显示实拍）。候选永远不写入 `items.photos`，不会被用于识别、数量判断或身份确认。照片来源持久记录为 `user / reference / generated`：`/api/photos` 固定为 user，候选图片通过专用入口上传，且来源必须与候选类型相同。所有用户上传照片（含未关联、批次和历史照片）及无来源元数据的旧照片均按实拍处理；同一内容不能换入口改来源。物品新建、编辑、撤销和批次收集／入库只接受 user 来源，且拒绝旧库中已作为 A/C 候选的照片。已有候选继续可查看和选择，迁移不会把旧实拍重新归类。A 只用官方参考图，保存官方页面、图片 URL 和来源名称；API 中的 `official_source=true` 是提交者核对声明，服务端不自动判断站点归属。C 只接受用户明确要求生成的候选，来源固定为「AI 生成」。A/C 候选提交不自动生效，选择需 `confirmed_by_user=true`。选择后的实拍被删除时回退当前第一张实拍，不悄悄选择另一张抠图。

新增接口（登录和同源规则沿用；原接口的 JSON、版本和 history 行为不变）：

| 方法 / 路径 | 内容 |
| --- | --- |
| GET `/api/items/showcases` | 所有物品当前选择和解析后的 URL / 类型 / 标签 / 分类背景，供卡片使用 |
| GET `/api/items/:id/showcase` | `current`、`candidates`、独立选择 `history`；B 包含 `job`、`available`、`preview_status` |
| POST `/api/showcase/photos/:kind` | `kind` 为 reference/generated，multipart `photo`；只存原图与不可变来源，预览后台生成；同内容、同来源重试返回原 id |
| POST `/api/items/:id/showcase/candidates` | `kind`、通过对应专用入口上传的 `photo_id`、`note?`；reference 另需 `source_url`、`image_url`、`source`、`official_source=true`；generated 需 `generation_requested_by_user=true` |
| PUT `/api/items/:id/showcase` | `kind`、当前展示图 `version`、`confirmed_by_user=true`；B/实拍传 `photo_id`，A/C 传 `candidate_id` |
| POST `/api/items/:id/showcase/retry` | `photo_id`；重排已完成/失败任务，复用排队或运行任务，不改变选择 |

物品的三个展示图写接口都需 `operation_id` 和 `reason`，使用持久操作回执重放，并与变更原子提交。选择的版本号独立于物品编辑版本，来源元数据没有修改接口，生成标记无法通过选择清除。候选图片尚未生成预览时不能采用。

MCP 新增 `get_showcase_candidates`、`get_showcase_image`、`submit_showcase_candidate`、`set_item_showcase`、`request_item_cutout`。看图工具同时返回 JPEG 和类型、标签、来源 URL、回退状态（文本及 structuredContent），原 `get_photo` 仍只看实拍预览。新增同步工具也在线程中执行，避免阻塞 HTTP MCP 事件循环。提交候选通过专用上传入口记录来源，沿用现有文件校验与公网 URL 下载校验；stdio 的 photo_id 也必须来自相同类型的专用上传，HTTP 模式在读取、摘要和回执查询之前检查来源：拒绝 photo_id，path 默认禁用且仅显式白名单内可用，支持 base64/URL；设置选择的工具说明要求先取得用户对具体图片的明确确认。流程见 [.agents/skills/item-showcase/SKILL.md](.agents/skills/item-showcase/SKILL.md)：A 官方候选与 B 自动抠图一起给用户挑，不满意且明确要求后才生成 C，再由用户挑选。
