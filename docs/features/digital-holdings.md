# 数字家当（一）：订阅、域名与号码（Issue #131）

2026-10-13 实现。有物原本只管实物。数字家当是单独的领域，先覆盖周期扣费（订阅、会员、域名、服务器）和手机号，回答三个问题：每月花多少钱，接下来要扣哪些钱，哪些东西断了会出事。前端页面、推送、自动连 Gmail、联网取汇率、软件安装清单、自己的项目和 GitHub 收藏不在本轮。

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

**扣费记录**：每笔有日期、金额、原币种和来源。详情返回全部扣费记录，以及按月、按币种合计的 `monthly_charges`，用来看金额浮动的订阅每月怎么变。记一笔比 `last_charged_on` 更新的扣费时，会把它写成最近扣费日；如果保存的下次扣费日不晚于这笔扣费，就清空它，改由周期推算。月、季、年、N 年这些周期固定的条目放宽到这笔扣费加锚定容差（默认 3 天）：提前几天扣的就是那一期。按量、一次性的条目不推算，手填的下次扣费日只在不晚于这笔扣费时才清空，免得清掉以后没有日期。

**锚定日**：只读字段 `cycle_anchor_on`，周期扣费的基准日期。每一期的扣费日都是「锚定日 + k 个周期」，月末按月份天数截断，例如 1-31 加一个月是 2-28。

**新建条目时**（包括带扣费历史导入）从这批日期里选锚定日：保存的最近扣费日、下次扣费日，加上这次带来的全部扣费。

- 对每个日期，数这批里有几笔别的日期正好是它加整数个周期，月末截断也算正好。3-31 往前一个月是 2-28，所以 3-31 算上 2-28；2-28 往后一个月是 3-28，所以 2-28 算不上 3-31。
- 算上的笔数最多的日期胜出。一样多时，依次比：其中 **同一天** 对上的笔数（不靠月末截断，例如 3-28 对 2-28），日子更大的，更晚的。偏了几天的第一笔（周末晚扣、按开通日扣、加购）因此不会成为锚定日；2 月开通的 28 号订阅，也不会被一笔晚扣到月末的扣费带走。
- 选出后，再按下面「已有锚定日」的规则拿最晚的日期核对一次。历史里扣费日已经换过的，以最晚的日期为准。

| 新建时的扣费 | 锚定日 | 下次（10-01 看） |
| --- | --- | --- |
| 01-02、01-31、02-28、03-31、08-31、09-30 | 08-31（和 01-31 同一周期） | 10-31 |
| 01-29、02-28、03-31、09-30 | 03-31 | 10-31 |
| 03-01、03-31、09-30 | 03-31 | 10-31 |
| 05-03、09-30 | 09-30 | 10-30 |
| 01-31、05-15、09-30 | 01-31 | 10-31 |

2 月开通的例子（2027 年，6-01 看下次）：

| 新建时的扣费 | 锚定日 | 下次 | 为什么 |
| --- | --- | --- | --- |
| 02-28、03-28、04-30 | 03-28 | 06-28 | 三个日期都只算上一笔；2-28 和 3-28 是同一天对上，4-30 只靠截断算上 2-28 |
| 02-28、03-31、04-28 | 04-28 | 06-28 | 同上，3-31 只靠截断 |
| 02-28、03-30、04-28 | 04-28 | 06-28 | 同上 |
| 02-28、03-31、04-30 | 03-31 | 06-30 | 3-31 靠截断算上 2-28 和 4-30 两笔，真实的 31 号 |

只有一个日期时，它就是锚定日。只有 2-28 和 3-31 两笔时选 3-31：两笔本身分不出「28 号晚了 3 天」和「31 号被 2 月截断」，3-31 能算上 2-28，反过来不行。2-28 和 4-30 两笔同理选 4-30。代价见第 6 节。

谁也算不上谁时取日子更大的，选出后仍按容差核对，所以不一定以最晚的日期为准。例如只有 03-30 和 09-02：两笔都算不上对方，取日子更大的 03-30；09-02 离 03-30 推出的 08-30 只差 3 天，在容差内，锚定日留在 03-30，9-02 当作 8-30 那期晚扣，下次是 9-30。

**已有锚定日之后**，每次写入只拿 **最晚的一个日期** 和锚定日比较：保存的最近扣费日、下次扣费日和新记的扣费里最晚的那天。中间的历史扣费不参与。

- 这个日期离最近的一期不超过 **锚定容差**（`anchor_tolerance_days`，默认 3 天，前后都算），锚定日不变；超出容差，说明扣费日真的变了，就以它为新的锚定日。改周期后，原锚定日按新周期离它太远时也会换。
- 容差内一律不换，月末也一样。锚定日 2-28 时，3-31 离 3-28 只差 3 天，4-30 离 4-28 只差 2 天，都不换。
- 例子：锚定日 1-31，一次导入 5-03 和 9-30，或者 5-15 和 9-30，只比较 9-30，锚定日仍是 1-31，下次是 10-31。月末那笔因为周末拖到 3-01，离 2-28 只差 1 天，仍按 31 号推算；拖到 3-04 就差 4 天，锚定日换成 3-04。
- 早于锚定日的补记扣费不改锚定日；比最近扣费日早的补记不改任何日期。

**下次扣费日推算**：只对在扣、周期固定（月、季、年、N 年）的条目推算。保存的下次扣费日在今天或以后，就用保存的值，不推算。否则取「锚定日 + k 个周期」里第一个不早于今天、并且晚于「最近扣费日 + 锚定容差」的日期：提前几天扣的那笔就是紧接着的那一期，例如锚定日 1-15、2-12 已经扣了，下次是 3-15，不是 2-15。只有落在某期之前容差以内的扣费才算提前付了那一期：锚定日 1-03 时，9-03 准时扣或 9-06 晚扣，下次都是 10-03；锚定日 1-30 时，9-30 扣过，下次是 10-30。每次都从锚定日算，月末不会漂移：1-31 起算是 2-28、3-31、4-30；2-29 的年付在平年是 2-28，闰年回到 2-29。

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

**未来 30 天要扣的钱**（`GET /api/digital/upcoming?days=30`）：只列在扣的条目，按日期排列，包括推算的下次扣费日（`inferred: true`）；窗口内同一条目的多次扣费都会列出，后面几次同样从锚定日算；保存的下次扣费日在锚定容差内时代表那一期，例如锚定日 1-31、保存 3-02，后面是 3-31、4-30。早于 `as_of` 的日期不会出现：按量、一次性条目保存的下次扣费日已经过去时不推算，也不列入、不计入合计。给出按原币种的合计和折合后的 `base_total`。手动充值的号码没有固定扣费日，不在这里，见风险清单。

**风险清单**（`GET /api/digital/risks?days=30&topup_days=60`），每条带 `type`、中文 `label` 和 `reason`：

| type | 规则 |
| --- | --- |
| `lapse_soon` | 「会被收走」或「断了买不回」、仍在持有（在扣、扣款失败、欠费、停机）的条目，到期日在窗口内或已经过期；或下次扣费日在窗口内。**月付和按量的条目只看到期日**，否则每个月都会出现在清单里 |
| `cancelled_ending` | 已取消、截止日在窗口内，提醒确认真的不要了 |
| `charge_failed` | 扣款失败，换卡以后可能恢复扣费 |
| `phone_status` | 号码欠费或停机 |
| `phone_topup` | 在扣、手动充值的号码，距最近一次充值超过 `topup_days` 天（默认 60），或没有记录充值日 |
| `phone_rebind` | 已回收的号码，附 `bound_accounts`，作为换绑待办 |

**买前查重**（`GET /api/digital/similar?name=&group=&keyword=`）：回答「想订 X，我是不是已经有同类了」。名称去掉空格和标点、不区分大小写后相同记「同名」（3 分），一方包含另一方记「名称相近」（2 分）；关键词出现在名称、备注或分组名里记「关键词」（1 分）；同分组记「同分组」（1 分）。已取消的也列出，按分数和在扣优先排序。

**配置**：默认值在 `inventory/digital/config.json`：基准币种 CNY、固定汇率、`phone_topup_days`（60）、`window_days`（30）和 `anchor_tolerance_days`（3）。数据目录里放 `digital-config.json` 可以覆盖前四项，`rates` 按币种合并，例如 `{"rates": {"USD": "7.00"}, "phone_topup_days": 45}`。请求里的 `days`、`topup_days` 优先于配置。

`anchor_tolerance_days` 是锚定容差，见第 2 节，取值 0–7，0 表示必须正好落在那一期。它决定存下的锚定日，写入和推算必须用同一个值，所以只能改 `config.json`；数据目录里写它会报错。改了以后，已有条目要到下一次写入才按新容差重新判断锚定日。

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
- 锚定容差 3 天（Issue #135）：离某一期 3 天以内的扣费都当作那一期。一笔正好落在某期前后 3 天内的加购也会被当成那一期，下次扣费日暂时推后一期，那一期的真实扣费记进来后恢复。
- 已有锚定日之后，月末不例外，容差内一律不换（PR #136 第 1 轮）。月末升级会把晚扣 2–3 天的 28 号订阅永久改成按月末推算，提醒晚于实际扣费，所以不做。代价是：2 月开通、31 号扣费的订阅，在新建时的历史不足以区分时（例如只有 2-28 一笔），会一直按 28 号推算，提醒早几天，不会晚；29、30 号扣费的同理。31 和 28 正好差 3 天，单看最新一笔永远超不出容差。新建时历史里有一笔 31 号的扣费，就能按上面的规则选到 31 号。
- 新建时历史太短、分不出哪笔晚扣时，取日子更大的那笔（PR #136 第 2 轮）。只有 02-28、03-31 两笔时选 03-31，02-28、04-30 两笔选 04-30；两笔谁也算不上谁时（例如 05-28、09-30）也取日子更大的。如果更大的那笔其实是晚扣，比如 28 号订阅 3 月晚扣到 3-31，以后会一直按它推算，提醒晚 1–3 天，因为之后准时的扣费都在容差内。多一笔同一天对上的扣费（例如再有 04-28）就能分出来，选回 28 号。
