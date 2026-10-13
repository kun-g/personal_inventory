# 数字家当（一）：订阅、域名与号码（Issue #131）

2026-10-13 实现。有物原本只管实物。数字家当是单独的领域，先覆盖周期扣费（订阅、会员、域名、服务器）和手机号，回答三个问题：每月花多少钱，接下来要扣哪些钱，哪些东西断了会出事。推送、自动连 Gmail、联网取汇率、软件安装清单、自己的项目和 GitHub 收藏不在本轮。网页在 #132 加上，见第 7 节。

## 1. 存储与边界

- 代码在 `inventory/digital/`：`rules.py` 字段规则和日期、金额计算，`store.py` 读写表，`reports.py` 只读视图，`inbox.py` 收件箱导入计划，`service.py` 公开命令和查询，`schema.py` HTTP 契约。入口适配器是根目录的 `digital_holdings.py`（HTTP 路由和 `manage.py digital-import`）。
- 迁移 `0008_digital_holdings.sql` 新建四张表：`digital_holdings`（条目）、`digital_phones`（号码另记，完整号码只在这里）、`digital_charges`（扣费记录）、`digital_history`（每次写入前后的快照）。不复用 items、库存份额和位置表。
- 唯一和实物连起来的是可选的 `item_id`，例如 AppleCare+ 关联它保的那台电脑。物品存在与否通过 `inventory.items.service.item_brief` 判断，不读物品表。
- 所有写入走 `inventory.operations.apply`，命令 kind 为 `digital.create`、`digital.update`、`digital.status`、`digital.charge`、`digital.import`。
- 分组是本领域自己的固定列表，不写进 `taxonomy.json`。

## 2. 条目字段

枚举字段存英文代码。输入也接受中文名，例如 `"kind": "号码"`、`"group": "开发与云"`。响应里的 `labels` 给出中文名。

| 字段 | 说明 |
| --- | --- |
| `name` | 名称，必填，最多 120 字 |
| `kind` | `subscription` 订阅 / `domain` 域名 / `server` 服务器 / `phone` 号码 / `other` 其他；默认 `subscription` |
| `group` | `ai` AI / `design` 设计 / `dev_cloud` 开发与云 / `tools_storage` 工具与存储 / `media_reading` 影音阅读 / `other` 其他；默认 `other` |
| `amount` | **每个周期实际扣的总额，已经包含数量**，原币种，入库时不换算。数字或数字字符串，最多 4 位小数；`null` 表示未知。「浮动 20–98」这类文字会被拒绝 |
| `currency` | 三位字母代码，默认 `CNY` |
| `cycle` | `monthly` 月 / `quarterly` 季 / `yearly` 年 / `multi_year` N 年 / `usage` 按量 / `one_time` 一次性；必填 |
| `cycle_years` | 只有 `multi_year` 需要，2–20 |
| `quantity` | 数量，例如 2 个席位；只作说明，不再乘到金额上。默认 1 |
| `last_charged_on` / `next_charge_on` | 最近一次扣费日、下次扣费日，`YYYY-MM-DD`，可为空。响应里的 `next_charge_on` 只是保存的值，推算值在单独的字段里，见下 |
| `channel` | 扣费渠道：卡尾号、Apple、支付宝、微信、平台余额等，最多 60 字。连续 7 位以上数字会被拒绝，避免存完整卡号 |
| `used_by` | 谁在用：`personal` 个人 / `company` 公司；默认个人 |
| `paid_by` | 谁付钱：`personal` 个人 / `company` 公司 / `unknown` 未知；默认未知 |
| `status` | `active` 在扣 / `cancelled` 已取消 / `failed` 扣款失败 / `stopped` 已停；号码另有 `arrears` 欠费 / `suspended` 停机 / `reclaimed` 已回收。已取消必须写 `ends_on` |
| `ends_on` | 已取消时写用到哪天；其他状态可写到期日，例如域名注册到期日。从已取消改回在扣时会清空，见第 5 节 |
| `impact` | 断了会怎样：`rejoin` 随时可重订 / `data_loss` 会丢数据 / `taken_back` 会被收走 / `irreplaceable` 断了买不回。默认按类型：域名和号码为会被收走，服务器为会丢数据，其余为随时可重订 |
| `notes` | 备注，最多 2000 字 |
| `evidence` | 证据列表，每条只有 `file`（来源文件）、`email_date`、`sender`，不保存邮件原文或标题；最多 20 条 |
| `item_id` | 可选，关联的实物编号 |
| `phone` | 只用于号码，见下 |

号码另外记：

| 字段 | 说明 |
| --- | --- |
| `phone.number` | 完整号码，国际格式。去掉空格、横线、括号；`00` 开头换成 `+`；不带 `+` 的 11 位以 1 开头的数字补 `+86`。校验只要求 `+` 后 7–15 位数字，不限定 `1[3-9]` 号段，可以填 `+852` 等境外号码和测试用的 `+86 100 0000 000N` 占位号段。同一号码只能登记一次 |
| `phone.carrier` / `phone.purpose` | 运营商、用途 |
| `phone.payment` | `auto` 自动扣费 / `manual` 手动充值；默认自动 |
| `phone.last_topup_on` | 最近一次充值日 |
| `phone.bound_accounts` | 绑定账号清单，例如银行 App、微信、支付宝；号码丢失时用来逐个换绑 |

**打码**：沿用序列号的先例，号码默认只显示末 4 位（`••••••••••0001`），另给 `number_tail` 和 `number_masked`。只有浏览器读列表或详情时带 `reveal=1`（也接受 true / yes）才返回完整号码；MCP 请求即使带 `reveal` 也打码。命令结果、操作回执、汇总、未来 30 天、风险清单和查重一律打码。完整号码只在服务端的 `digital_phones` 和 `digital_history` 里。

**扣费记录**：每笔有日期、金额、原币种和来源。详情返回全部扣费记录，以及按月、按币种合计的 `monthly_charges`，用来看金额浮动的订阅每月怎么变。记一笔比 `last_charged_on` 更新的扣费时，会把它写成最近扣费日；如果保存的下次扣费日不晚于这笔扣费，就清空它，改由周期推算。

**锚定日**：只读字段 `cycle_anchor_on`，周期扣费的基准日期。第一次保存的扣费日（最近扣费日或下次扣费日）或第一笔扣费记录成为锚定日。之后保存的日期或新记的扣费，如果正好是锚定日加整数个周期（月末按月份天数截断，例如 1-31 加一个月是 2-28），锚定日不变；对不上，说明扣费日变了，就以这个新日期为锚定日。改周期后，原锚定日到不了保存的日期时也会换。早于锚定日的补记扣费不改锚定日。

**下次扣费日推算**：只对在扣、周期固定（月、季、年、N 年）的条目推算。保存的下次扣费日在今天或以后，就用保存的值，不推算。否则取「锚定日 + k 个周期」里第一个不早于今天、并且晚于最近扣费日的日期。每次都从锚定日算，月末不会漂移：1-31 起算是 2-28、3-31、4-30；2-29 的年付在平年是 2-28，闰年回到 2-29。

响应里这几个字段分开：

| 字段 | 含义 |
| --- | --- |
| `next_charge_on` | 只放用户保存的下次扣费日，没有就是 `null`。不会被推算值替换 |
| `next_charge_inferred_on` | 推算出的下次扣费日；没有推算时为 `null`。只读，不要写回 |
| `next_charge_is_inferred` | 是否用了推算值 |
| `cycle_anchor_on` | 锚定日，只读 |

页面显示「下次扣费」时，`next_charge_is_inferred` 为真就用 `next_charge_inferred_on` 并标「推算」，否则用 `next_charge_on`。修改接口只接受第 2 节的字段，把只读字段写回会返回 400。

## 3. 汇总与提醒（只读）

三个报告和列表、详情都接受 `as_of=YYYY-MM-DD`，默认服务器本地日期，便于复现和测试。

**每月折合**（`GET /api/digital/summary`）：月付按原额，季付除以 3，年付除以 12，N 年付除以 12×N，按量把 `amount` 当作典型月额，一次性不计入。折合成基准币种用配置里的固定汇率，响应里 `approximate: true` 并附 `note` 和所用的 `rates`，标明是粗算，不联网取汇率。

- 总额、`by_used_by`、`by_paid_by`、`by_group`、`ai_subtotal` 和 `reimbursable` 只算 **在扣** 的条目；`by_status` 给每种状态的折合，用来看已取消、扣款失败的金额。
- 公司在用、个人付钱的条目单独列为「待报销」（`reimbursable`），条目视图里也有 `reimbursable: true`。
- 在扣但金额未知、币种没有汇率的条目列在 `unpriced`，不计入总额。

**未来 30 天要扣的钱**（`GET /api/digital/upcoming?days=30`）：只列在扣的条目，按日期排列，包括推算的下次扣费日（`inferred: true`）；窗口内同一条目的多次扣费都会列出，后面几次同样从锚定日算。早于 `as_of` 的日期不会出现：按量、一次性条目保存的下次扣费日已经过去时不推算，也不列入、不计入合计。给出按原币种的合计和折合后的 `base_total`。手动充值的号码没有固定扣费日，不在这里，见风险清单。

**风险清单**（`GET /api/digital/risks?days=30&topup_days=60`），每条带 `type`、中文 `label` 和 `reason`：

| type | 规则 |
| --- | --- |
| `lapse_soon` | 「会被收走」或「断了买不回」、仍在持有（在扣、扣款失败、欠费、停机）的条目，到期日在窗口内或已经过期；或下次扣费日在窗口内。**月付和按量的条目只看到期日**，否则每个月都会出现在清单里 |
| `cancelled_ending` | 已取消、截止日在窗口内，提醒确认真的不要了 |
| `charge_failed` | 扣款失败，换卡以后可能恢复扣费 |
| `phone_status` | 号码欠费或停机 |
| `phone_topup` | 在扣、手动充值的号码，距最近一次充值超过 `topup_days` 天（默认 60），或没有记录充值日 |
| `phone_rebind` | 已回收、还有绑定账号的号码，附 `bound_accounts`，作为换绑待办。换绑一个就从 `bound_accounts` 去掉一个，清空后不再出现 |

**买前查重**（`GET /api/digital/similar?name=&group=&keyword=`）：回答「想订 X，我是不是已经有同类了」。名称去掉空格和标点、不区分大小写后相同记「同名」（3 分），一方包含另一方记「名称相近」（2 分）；关键词出现在名称、备注或分组名里记「关键词」（1 分）；同分组记「同分组」（1 分）。已取消的也列出，按分数和在扣优先排序。

**配置**：默认值在 `inventory/digital/config.json`：基准币种 CNY、固定汇率、`phone_topup_days`（60）和 `window_days`（30）。数据目录里放 `digital-config.json` 可以覆盖，`rates` 按币种合并，例如 `{"rates": {"USD": "7.00"}, "phone_topup_days": 45}`。请求里的 `days`、`topup_days` 优先于配置。

## 4. 收件箱格式与导入

外部 agent（例如读 Gmail 的 Dots）按下面的格式写一个 JSON 文件，再由有物导入。格式要求结构化：金额、日期、枚举都按第 2 节的规则填写，导入时不解析自由文本。

```json
{
  "format": "digital-holdings-inbox",
  "version": 1,
  "source": "mail-agent-2026-10",
  "holdings": [
    {
      "source_id": "ai-assistant-plus",
      "name": "示例 AI 助手 Plus",
      "kind": "subscription",
      "group": "ai",
      "amount": "20.00",
      "currency": "USD",
      "cycle": "monthly",
      "used_by": "personal",
      "paid_by": "personal",
      "channel": "卡尾号 0000",
      "impact": "rejoin",
      "evidence": [{"file": "receipts/2026-10-01.eml", "email_date": "2026-10-01", "sender": "billing@example.com"}],
      "charges": [
        {"source_id": "2026-09", "charged_on": "2026-09-01", "amount": "20.00"},
        {"source_id": "2026-10", "charged_on": "2026-10-01", "amount": "23.40", "source": "receipts/2026-10-01.eml"}
      ]
    },
    {
      "source_id": "phone-0005",
      "name": "已回收号码",
      "kind": "phone",
      "cycle": "monthly",
      "status": "reclaimed",
      "phone": {"number": "+86 100 0000 0005", "carrier": "电信", "payment": "manual",
                "bound_accounts": ["示例银行 App", "支付宝", "示例游戏账号"]}
    }
  ]
}
```

- 顶层：`format` 固定为 `digital-holdings-inbox`，`version` 为 1，`source` 是来源名（最多 120 字），`holdings` 最多 2000 行。顶层不对时整份拒绝，不建库、不迁移。
- 每行：第 2 节的条目字段，加上必填的 `source_id`（同一来源内唯一、稳定，最多 120 字）、可选的 `charges` 和 `not_duplicate_of`。其他字段（例如邮件标题）会让这一行报错。
- `charges` 每条：`charged_on`、`amount` 必填，`currency` 默认同条目，`source` 写来源文件，`source_id` 可选；没有 `source_id` 时用「日期 | 金额 | 币种」识别同一笔。导入时，最近扣费日取 `last_charged_on` 和扣费记录里最晚的一天。
- `not_duplicate_of`：已核对不是重复的已有条目编号列表，见下。

导入命令：

```sh
.venv/bin/python manage.py digital-import inbox.json --data <数据目录>          # 只预览，不写库
.venv/bin/python manage.py digital-import inbox.json --data <数据目录> --apply  # 执行
```

- 默认只预览：不创建数据目录或数据库，不迁移，不写库；数据库还没有新表时 `migration_required: true`。`--apply` 先校验顶层，再迁移、导入。
- 幂等：`operation_id` 默认由文件内容的哈希生成，也可以用 `--operation-id` 指定。同一文件重跑返回首次回执（`replayed: true`）。换了编号或文件内容变了，同一来源的同一 `source_id` 仍只对应一条记录，不会多出条目；扣费记录按识别键去重。
- 同一来源、导入过的行 **不覆盖**：内容没变或库里已经一致记为 `unchanged`；来源内容和库里不同记为 `differs`，列出不同的字段，由人用修改接口决定。只有新的扣费记录会加上，并按第 2 节更新最近扣费日。
- 新行和已有条目（或同一文件里前面的行）号码相同、同名或名称一方包含另一方的，记为 `duplicates`，列出匹配的条目和原因，**不导入、不合并**。核对后确实不是重复，在这一行加 `"not_duplicate_of": ["<已有条目编号>"]` 再导入；号码相同不能这样跳过。
- 解析失败的行列在 `errors`，带行号、`source_id`、字段和原因，然后跳过，其他行照常导入。关联的实物不存在也记为错误。
- 结果的 `counts` 汇总 rows、created、unchanged、differs、duplicates、errors、charges_added、charges_unchanged。号码在结果里打码。

## 5. 接口

HTTP（契约见 `docs/api/openapi.json` 的 `digital` 标签）：

| 方法与路径 | 作用 |
| --- | --- |
| `GET /api/digital/holdings` | 列表，可按 `kind`、`group`、`status` 筛选，`reveal`、`as_of` |
| `POST /api/digital/holdings` | 新建；`operation_id` 必填，`id`、`reason` 可选；201 |
| `GET /api/digital/holdings/<id>` | 详情，含关联实物、扣费记录和按月合计 |
| `PUT /api/digital/holdings/<id>` | 修改：`changes` 只放要改的字段，`phone` 按字段合并；`version`、`reason`、`operation_id` 必填。不能改状态 |
| `POST /api/digital/holdings/<id>/status` | 改状态：`status`，可带 `ends_on`；已取消必须有截止日。只改状态和截止日，不删除记录。从已取消改回在扣时，请求里没有 `ends_on` 就清空截止日，免得「会被收走」的条目被报成已过期；要保留或换成新的到期日，在请求里显式给 `ends_on`。其他状态之间切换不动截止日，因为那里它是到期日 |
| `POST /api/digital/holdings/<id>/charges` | 记一笔扣费：`charged_on`、`amount`，可选 `currency`、`source`、`charge_id`、`reason`；201 |
| `GET /api/digital/summary` | 每月折合 |
| `GET /api/digital/upcoming` | 未来 N 天要扣的钱 |
| `GET /api/digital/risks` | 风险清单 |
| `GET /api/digital/similar` | 买前查重 |

写入都要 `X-Inventory-Client: web`，`operation_id` 为 UUID；同一编号同一内容重放首次回执，换内容返回 `operation_reused`，版本过期返回 `version_conflict`。旧 `/api/agent/*` 转发别名由既有机制自动生成。

MCP 只开放只读工具：`get_digital_summary`、`list_digital_upcoming`、`list_digital_risks`、`find_similar_digital_holdings`。本轮不向 MCP 开放写操作。

## 6. 本轮的取舍

- 金额记每个周期实际扣的总额，数量只作说明。收据上通常就是总额，外部 agent 不用再除。
- 每月总额只算在扣的条目。扣款失败、欠费的条目在 `by_status` 和风险清单里看。
- 风险清单里，月付和按量条目不因「下次扣费日在 30 天内」入选，只看到期日；否则自动扣费的月租号码会常驻清单。需要提醒时给条目写 `ends_on`。
- 导入不覆盖已有条目，只加扣费记录。来源变了的字段列在 `differs` 里，由人决定。
- 历史快照写在 `digital_history`，本轮没有历史查询和撤销接口。

## 7. 网页（Issue #132）

入口在「库存」页顶部的「数字家当」按钮，和「补货清单」并排，底部主导航仍是四个入口。地址 `/?view=digital` 直接打开。代码在 `static/digital.js`（页面）、`static/digital-logic.js`（可在 Node 里测的纯规则）和 `static/css/digital.css`；只调用第 5 节已有的 7 个 HTTP 操作，后端没有改动。

**首页**从上到下：

1. **合计**：每月合计、个人在用、公司在用（`by_used_by`，两者相加等于合计）、待报销（`reimbursable`）、AI 占比（`ai_subtotal / monthly_total`）。都是折合人民币，旁边标「粗算」并显示汇总接口的 `note`；有金额未知或没有汇率的在扣条目时注明几条未计入。
2. **未来 30 天要扣**：`upcoming` 的每一笔，日期、名称、原币种金额，外币另显示折合；推算的日期标「推算」。标题右侧是折合合计。
3. **风险**：`risks` 的每一条，显示类型、名称和原因；已回收号码列出待换绑的账号。
4. **全部条目**：按分组固定顺序列出，组内在扣的排前面。每行显示名称、每月折合（原币种，外币在扣的另显示人民币）、状态和下次扣费日；已取消的显示「用到」哪天。分组标题右侧是该组在扣条目的每月折合。

点任何一行打开详情。

**下次扣费日**：`next_charge_is_inferred` 为真时显示 `next_charge_inferred_on` 并标「推算」，否则显示 `next_charge_on`。编辑表单里的「下次扣费日」只填保存的 `next_charge_on`，推算时留空并在下面提示推算值；保存时只发送和打开时不同的字段，所以推算值不会写回。`cycle_anchor_on` 只显示，标「只读」，不进表单。

**详情**：

- 表单列出第 2 节全部可改字段，加上状态。保存时，普通字段走 `PUT`，状态走状态接口（带 `ends_on`）；两者都改时，改成欠费、停机、已回收这类号码状态的先存字段再改状态，其他情况先改状态再存字段，让服务端的组合校验能通过。修改原因按改动自动生成，例如「修改名称；状态改为已取消，用到 2026-10-31」。
- 「取消订阅」只调状态接口，默认「能用到」下次扣费日（推算的也算），可以改。记录和扣费历史都保留。
- 「记一笔扣费」默认今天、条目金额和币种，可写来源。
- 号码默认显示 `number`（打码）。点「显示号码」才带 `reveal=1` 读一次详情，完整号码同时填进表单号码框的当前值（不写进 HTML 属性），便于修改。再点「隐藏号码」恢复打码并清空号码框；号码框里还没保存的新号码也一起清空，页面会提示。关闭详情（按钮或 Esc）时清空整个弹层，DOM 里不留完整号码。显示请求晚到时，如果弹层已关闭或换了条目，结果直接丢弃。打码的号码不会被当作新号码提交，只有手填的号码才发送。
- 已回收的号码有「换绑待办」：勾掉已经换绑的账号后点「保存已换绑」，这些账号从 `phone.bound_accounts` 去掉（它们已经不绑在这个号码上了），原因记为「已换绑：…」，`digital_history` 里留有快照。全部换绑后，风险清单不再提醒（见第 3 节 `phone_rebind`），号码仍保持已回收。
- 版本冲突（409）时保留表单内容，提示「载入最新并保留我的修改」：重新读取记录，只把你改过的字段带到最新版本上，别人刚改的字段不会被旧值覆盖，再点保存。类型先回填、刷新状态选项，再回填状态，所以改成号码并选了「已回收」这类号码状态也能保留。两次写入只成功了第一次时也这样处理。
- 表单有未保存的修改时，取消订阅、记扣费、换绑这三个快捷操作会先提示保存，避免刷新详情时丢掉修改。

**快速新建**：名称必填，另有金额、币种（默认 CNY，候选来自汇率配置）、周期（选「多年付」时再填年数）、下次扣费日和可选分组。类型固定为订阅；其他字段建好后在详情里补。

每次写入带 `operation_id`。连接中断后重试同一内容复用原编号，服务端只执行一次；服务端明确拒绝后下一次用新编号。

测试：`node --test tests/digital-logic.test.cjs` 覆盖表单差异（推算值不写回、打码号码不提交、状态顺序、周期年数、证据比较）和选项表与 `rules.py` 一致；`tests/browser_digital.py` 是浏览器流程，见 [验证记录](../validation/2026-10-13-issue-132.md)。
