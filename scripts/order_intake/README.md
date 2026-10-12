# 订单录屏导入（#97）

## 京东网页版采集

`jd_web.py` 通过 Orca 内部浏览器读取已登录页面的可见 DOM，不读取 cookie，不请求私有订单 API。先将已采 5 单与网页详情核对，私有 `validation.json` 记录结果；核对通过后才运行全量。

续采推荐使用串行入口（已有 `web/session.json` 中的详情页、商品页 ID）：

```sh
.venv/bin/python -m scripts.order_intake.jd_web_run --root artifacts/jd-orders
```

先处理剩余详情，再补商品参数，采用随页面处理耗时调整的间隔，不按固定页数长休息。详情以 18 秒、商品参数以 30 秒为基础，再加最近加载与采集耗时平滑值的 1.5 倍；页面变慢时延长，恢复后逐步缩短，分别最多 90/120 秒，且每次采完至少留 5 秒。普通详情通常二十多秒一页，具体以实际耗时为准。

`pace.json` 保存耗时与下次允许访问时间，重启保留等待；同一目录通过进程锁禁止多路同时采集。等待期间每 5 秒检查 STOP，验证或异常后停下，不自动重试。

`runner.json` 保存阶段、数量和下次访问时间；每新增 15 笔详情或处理 10 个商品页，及暂停/结束时更新报告，定期报告只使用本地缓存图片。`STOP` 只能在人工处理后核对页面恢复正常再清除。全部网页队列处理完仍可能有无详情入口的缺口，不等于所有历史资料完整。

```sh
orca tab create --url https://order.jd.com/center/list.action --json
# 用户扫码登录后，记录 tab list 返回的 browserPageId。
python -m scripts.order_intake.jd_web all-lists --page <订单列表页面ID> --out artifacts/jd-orders/web
python -m scripts.order_intake.jd_web all-details --page <专用详情页面ID> --out artifacts/jd-orders/web
python -m scripts.order_intake.jd_web all-products --page <专用商品页面ID> --out artifacts/jd-orders/web
python -m scripts.order_intake.jd_web all-list-images --page <订单列表页面ID> --out artifacts/jd-orders/web
python -m scripts.order_intake.jd_web_report --root artifacts/jd-orders --download-images
```

列表按实际存在的年份选项逐页采集；每页原文、快照和每笔详情链接写入 `list-index.json` 的断点。列表详情按钮生成的新窗口地址被转入 Orca 专用页面，立即恢复原 `window.open`；只触发订单详情，不点购买、评价、售后或删除。网页无正常详情链接的记录保留为 `missing_web_link`，等待 App 补采。

详情先验证订单号再写字段，保存一单多商品、SKU、选款和数量，区分付款构成与商品标价。商品参数只接受与订单 SKU 一致的当前商品页，保留当前页来源，不替代下单时选款。旧版权益详情、下架和不支持的页面不会猜测缺失内容。报告沿用来源订单 / 实物 / 取得关系模型与现有渲染器；前 5 单复核结论保留，自动提取的其他记录仍是待核对资料。

输出及原始证据只放忽略的私有目录。报告不导出收货地址、电话或详情链接中的 PassKey。商品图按观察到的京东 CDN URL 原样保存，完整展示；不从宣传图推断数量或赠品。列表和详情的完整性分开记录，处理完队列不代表历史无缺口。重跑跳过已完成年份和详情，数据目录下创建 `STOP` 文件可在下一笔之前停止。

`all-list-images` 重新打开已观察的列表页，逐段滚动触发图片懒加载，结果另存 `list-images/`；不覆盖原始列表。报告用同一订单的商品编号匹配列表大图，避免标题不同而回退到详情的 60px 小图。小于 360px 的图源明确标记，按双倍像素密度限制显示尺寸；不放大伪造清晰度。点击配图可看保存的原图。

导航限速按上述持久冷却规则执行；导航后另外等列表/详情 3 秒、商品参数 8 秒供页面加载。出现登录、验证码或限流提示即抛出 `CapturePaused`，交给用户处理，不能绕过。所有步骤只保存购买资料，不连接库存服务、不写库存。

验证：`python -m pytest -q tests/test_jd_web_orders.py tests/test_order_purchase_report.py tests/test_order_payment_details.py`。

## 详情资料整理

`purchases.py` 定义平台无关的购买资料，`purchase_report.py` 将京东详情采集的本地 OCR 与逐项复核记录转换为紧凑 HTML 和 JSON。当前只有京东详情适配器；统一字段不代表其他平台已经接入，也不保证每个平台都提供相同字段。

### 入库识别的购买参考资料

2026-10-12 用户明确：结构化订单用于后续实物入库、身份识别和分类时的匹配建议。以实际收集到的实物为起点，检索历史购买资料补充身份线索；订单采集本身不创建库存或当前持有量。

当前已有来源订单、商品条目、付款构成、赠品关系和证据的 JSON；HTML 是这些数据的核对视图。`manage.py purchase-import` 可将 `report.json` 导入独立的购买资料表，`purchase-match` 用实物线索返回带来源与冲突说明的候选，`purchase-correct` 保留单独的修正值。接口、备份边界和示例见 [购买参考资料](../../docs/features/purchase-references.md)。应用的照片识别和核对界面尚未自动调用该查询；旧 `match.py` 的订单与已有库存比对也不等于此能力。

后续接入约定：

- 保留原始订单事实与整理字段，建立按平台/SKU、品牌、完整型号、选款和名称检索的购买资料索引。跨平台 SKU 不直接视为同一商品，同款多次购买也保留各自来源订单。
- 先从实物照片和说明取得可见线索，再检索少量购买候选。优先比较完整型号、条码（有证据时）、规格等区分信息；标题或外观相似只构成弱线索。没有匹配时仍按原识别流程处理。
- 建议注明关联的来源订单及商品条目、匹配理由、相符与冲突字段、拟补字段及其来源。照片直接读到、订单明确记录、当前商品页补充、用户已确认的信息分别保留；当前商品页不覆盖历史选款。
- 型号与颜色、容量、尺寸、版本等出现冲突时，不自动关联或覆盖。订单提供但照片不可读的型号作为“订单参考建议”，不能写成照片可读的证据。分类仍按 `taxonomy.json`，不直接采用商城分类。
- 购买数量不用于推断当前数量；已取消、退款及非实物记录保留状态，并在匹配时明确处理，不能证明持有。赠品可提供身份线索，仍保留随购关系，金额不推成零成本。
- 核对时逐项采用建议并保留来源；同型号的两件实物不会仅因匹配到同一订单就合并。检索仅使用必要商品字段，收货地址、电话和授权链接参数不进入识别上下文。

本地参考库、查询和修正已实现；HTTP/MCP 接口、照片识别联动及库存关联属于后续接入。

```sh
python3 -m scripts.order_intake.purchase_report \
  --details artifacts/jd-orders/details-session \
  --review artifacts/jd-orders/review/decisions.json \
  --out artifacts/jd-orders/review
```

输入 `details.json` 和配套 OCR、图片来自 `scripts/jd_order_capture/details.mjs`。每笔来源以 `平台:订单号` 标识。`decisions.json` 是私有复核文件，结构为 `{"orders":{"jd:示例订单号":{"source":{},"items":[]}}}`。`source` 可补全商品原名、店铺、所选规格，不能覆盖原订单身份及页面金额。`items` 支持一单多物；每项有稳定 `key`、名称、品牌、型号、分类、属性、订单数量、包装内容、取得方式、逐字段依据及至多两张裁切证据。没有复核的订单仅生成待核对草稿，不声称品牌、型号或物品明细已完整提取。

| 数据 | 含义 |
| --- | --- |
| `source_orders` | 平台、店铺、订单号、商品原名、选款、下单/付款时间、状态及证据文件 |
| `source_orders.money` | 币种、页面合计及原标签、页面共减（尚未区分优惠与支付抵扣）；矛盾读数留空并标记 |
| `source_orders.payment` | 金额明细原始行、商品总价、费用、优惠合计、现金渠道支付、礼品卡等储值支付、核平后的订单实际支付总额 |
| `items` | 实物身份、品牌、精确型号、规格属性、分类、订单数量、包装内含；缺失字段为 null |
| `items.acquisition` | purchase / gift_with_purchase / gift / unknown；赠品关联主物品并记录依据 |
| `items.allocated_cost` | 有明确分摊依据才填的物品成本；不从订单合计或优惠复制 |
| `excluded_records` | 非实物记录及排除理由，保留关联订单，不生成库存物品 |

关键约束：

- 0 元合计不能证明是赠品或免费取得；赠品要有页面明确标记或用户说明。没有证据时不猜赠品所属主单。
- `parent_item_id` 关联物品 ID（如 `jd:示例订单号:main`），不按同名、同店或同时间自动合并。缺失父项和循环关系拒绝生成；未核实关联时先不填父项。
- `ordered_quantity` 是订单购买数量，`quantity.on_hand` 始终未知。包装内含 4 瓶不变成 4 套库存，促销「买2发3」不推导本单数量。
- 当前回购补贴页按明确页面类型和正文标记自动排除；其他非实物记录由 `record_kind: nonphysical`、`nonphysical_kind`、`exclusion_reason`、`basis` 复核记录排除。物品标题中出现补贴字样本身不触发排除。
- `preview` 和 `evidence` 条目使用 `file`、`crop: [x,y,width,height]`、`label`；文件须属于对应来源订单，裁切不得越界。HTML 通过 CSS 展示原图区域，不改写原图；原图保留用于追溯。生成时计算所选证据 SHA-256。
- 报告只导出字段，不拷贝包含收货地址的 OCR 全文。所有真实购买资料、复核文件、报告仍放 `artifacts/`，不进 Git。

输出 `items.json`、`source-orders.json`、`report.json` 和 `index.html`。主视图一项一张商品缩略图，证据默认折叠，赠品嵌在主商品组内。当前整理只读本地文件，不使用云端模型，不写库存；最终身份及当前持有状态仍需核对。报告与原始证据目录须一起保留，移动时保持相对路径。

付款规则：订单实际支付总额 = 现金渠道支付 + 礼品卡等储值支付 = 商品总价 + 运费等费用 − 优惠。京东「礼品卡和领货码」按原标签保留，不把整行擅自细分为具体 E 卡；礼品卡购买时是否另有折价不在订单证据中。PLUS 免运费同时保留原运费和对应减免。未知抵扣、OCR 金额错误、展开子项导致潜在重复、明细未采全或无付款时间时不声明已支付。订单支付总额和套餐内各物品成本仍分开，赠品不自动分摊为零元。

补采无需覆盖原清单：可在详情目录增加 `supplemental.json`，形如 `{"orders":{"jd:示例订单号":{"snapshotImages":["完整图.jpg"],"paymentImages":["金额明细.jpg"]}}}`，图片配套同名 `.ocr.json`。补采只允许关联已有订单；照片字节保持原样。

验证：`python -m pytest -q tests/test_order_purchase_report.py tests/test_order_payment_details.py`。

## 原有订单列表录屏提取

把手机上滚动的电商订单列表录屏变成结构化订单，并和现有库存做只读比对。不写入库存，不改表。

中间产物放在被 Git 忽略的 `artifacts/order_intake/<名称>/`。录屏和 `orders.json` 都不要提交。

```sh
V=artifacts/order_intake/synth/orders.mp4
O=artifacts/order_intake/synth

# 可选：没有真实录屏时，生成一段全部虚构的滚动订单视频和标准答案
.venv/bin/python scripts/order_intake/synth_order_video.py "$V"

# 抽帧、交给 Claude 视觉模型抄写、跨帧去重
.venv/bin/python scripts/order_intake/extract.py "$V" "$O"

# 只读比对当前库存，写出 matches.md
.venv/bin/python scripts/order_intake/match.py "$O"

# 重放上次的模型输出，不再调用模型
.venv/bin/python scripts/order_intake/extract.py "$V" "$O" --reuse
```

需要本机有 `ffmpeg` / `ffprobe`。模型调用走 `scripts/video_intake/claude_api.py`：读取 `ANTHROPIC_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN`，以及可选的 `ANTHROPIC_BASE_URL`。模型默认与视频入库相同（`claude_api.MODEL`，可用 `VIDEO_INTAKE_MODEL` 改变），也可用 `ORDER_INTAKE_MODEL` 单独覆盖。

`match.py` 通过 `inventory_mcp.InventoryClient` 连接本 checkout 的 `.inventory.env` 端口，只发送 `GET /api/items`。解析到的地址端口是 8765 时直接退出，不连接。

## 抽帧

按画面估计垂直滚动量。预留约 15% 给固定顶栏和底部，这是假设：真实订单页如果顶栏更高，能完整保住的卡片就更矮。沿每一段单向滚动，相邻选中帧的位移不超过剩余可滚动高度（约画面的 40%）。因此高度不超过画面 45% 的卡片，只要在某个采样里完整出现过，就会留在某一帧里。先下后上时保留方向转折的那一帧，按到达过的最深和最浅位置覆盖，不按净位移把最深处丢掉。一次采样跨过这个间距（甩得太快）时，中间没有画面，覆盖不住被甩过的订单。1 个分析像素以内的抖动当成静止。

## 去重

只合并不同帧里的同一张卡片。同一帧里的两行永远是两笔订单。下一帧只有一行相同记录时，只并入其中一笔，不会把这一帧里的两笔收成一条。

平台、店铺、标题、规格、状态必须相同才合并。一侧为空、另一侧有值时不合并，空字段不是通配符。时间和金额仍允许一侧为空时用另一帧补上；两边都有且不同则保留成两条。时间按画面原文比较，不先收成日历日：`03-20` 和 `04-02`、`昨天` 和 `前天`、同一天的不同钟点都是两笔。

模型在某一帧漏读平台、店铺、规格或状态时，同一张卡片可能被拆成两条。`orders.md` 会标「可能重复」，不会为了合并丢掉其中一笔。

列表不显示时间时，同款同价、又分别只出现在互不重叠的帧里的两笔订单，仍可能被收成一条。标题一方是另一方的前缀、规格相同、且较短的那条没有金额时，仍并入更长的标题；规格一侧为空则不并。

## 比对分组

保守的默认规则，购买信息以后要不要写进库存另说：

- 状态含「退款 / 已取消 / 交易关闭」，或标题、规格、状态含「话费 / 会员 / 充值 / 红包 / 优惠券 / 流量包」→ **非实物或已退款**。店铺名里的「会员」不算。
- 其余订单里，库存名称（至少 4 个字，且不是「待识别物品」「待确认物品」）出现在标题或规格中，或标题被库存名称包含，或标题与名称相似度达到 `inventory.items.duplicates.THRESHOLD` → **可能已入库**，最多列 3 条。
- 其他 → **库存里没有**。

比对只产生 `matches.md` 和 `matches.json`，不创建物品、不修改数量或备注。

## 隐私

订单列表里有店铺、商品、金额和时间。抽帧会把这些画面发送到上面配置的云端模型。用户已同意照片和视频发送给云端模型处理。`artifacts/`、`data/` 和原始视频都不进 Git。
