# 购买参考资料

购买记录用于实物入库和分类时补充身份线索，也可以记在物品上作为购买信息。当前交付本地结构化导入、可解释的候选查询、参考资料修正，以及物品与订单商品的正式关联。照片识别自动调用，以及网页上单独的参考资料核对入口，尚未接入。

## 数据与来源

`inventory/purchases/service.py` 是公开领域入口。SQLite 迁移 `0004_purchase_references.sql` 增加：

| 数据 | 保存内容 |
| --- | --- |
| `purchase_orders` | 平台、订单号、店铺、历史时间/状态、金额与支付构成、采集完整性、证据位置 |
| `purchase_lines` | 订单内商品、品牌、型号、选款、属性、购买数量、赠品关系、原始整理字段与单独的修正字段 |
| `purchase_reference_history` | 导入更新、归档和修正的前后值、actor、原因、操作编号 |

订单以 `平台:订单号` 标识；商品沿用来源适配器的条目标识。不同平台的 SKU、同款的多次购买分别保留。导入不写库存、位置或批次；查询结果不建议当前数量、位置或实物状态。

导入接受 `schema_version=2` 的完整 `report.json`，从固定字段提取来源订单及商品。结构化字段不保存收货地址、电话和带查询参数的授权链接。E 卡支付仍单独保存，订单实付不等于现金余款；赠品保留取得关系与依据，未分摊成本保持空值。

标准化字段完整保存在数据库。导入时若给出数据目录，会把已经存在的证据文件放进该目录下的 `purchase-evidence/`，并随库存备份带走。文本和 JSON 不复制原文，也不从页面文字里按标签截取。派生证据只使用已经写入订单和商品记录的标准化字段：平台、订单号、店铺、下单或付款时间、订单状态、商品（名称、SKU、规格、数量）、金额与支付构成、退款或赠品标记。只出现在页面原文里、结构化记录里没有的内容不会进入派生文件。认不出格式、解析失败或后缀不在白名单的文件不复制，导入结果里列为「跳过（隐私）」，文档字段标明缺失原因。图片和截图按字节原样复制，可能含有收货人、地址和电话；这些文件进入数据目录和备份。`data/` 和备份不进 Git。源文件缺失、但数据目录里已经有同一相对路径时，引用保持在 `purchase-evidence/`，不退回采集目录。源文件不存在且数据目录里也没有时，导入结果列出 `evidence_missing`，文档不再保留那条相对路径。`purchase-evidence` 若是指向数据目录之外的符号链接，复制会被拒绝。预览不创建目录，也不复制文件。没有这些路径的旧备份仍可恢复。备份和恢复用同一套已登记文件字段检查引用，不把说明文字当成文件。

## 导入与修正

```sh
# 默认预览，缺失的目标目录也不会创建。
.venv/bin/python manage.py purchase-import artifacts/jd-orders/web/report/report.json \
  --evidence-root artifacts/jd-orders --data artifacts/purchase-reference-demo

# 显式指定目标目录后执行；不会启动应用或后台识别。
.venv/bin/python manage.py purchase-import artifacts/jd-orders/web/report/report.json \
  --evidence-root artifacts/jd-orders --data artifacts/purchase-reference-demo --apply

.venv/bin/python manage.py purchase-stats --data artifacts/purchase-reference-demo
```

先验证输入，再创建/升级目标数据库。重复导入相同内容不增加商品或历史行。每份报告是所含订单的完整商品快照：更新其中的订单，不删除没有出现在本次报告中的其他订单；同一订单内移除的旧商品条目标记为归档，证据、修正和历史仍保留。列表级资料不会降级已有详情。

适配器需保持条目标识稳定。同一个条目标识出现不同的已知 SKU 时，整次导入失败；条目标识改变会形成新记录，旧记录归档，修正不会自动转移给可能是另一个商品的新记录。第一版按最近导入的同级快照更新，尚无跨设备冲突合并或自动判断两个详情快照新旧的能力。

```sh
.venv/bin/python manage.py purchase-show 'jd:示例订单号:main' --data artifacts/purchase-reference-demo

# corrections.json 示例：{"model":"用户核对的完整型号"}。
# 值为 null 表示撤销该字段修正，恢复导入值。
.venv/bin/python manage.py purchase-correct 'jd:示例订单号:main' \
  --data artifacts/purchase-reference-demo --version 1 \
  --changes artifacts/corrections.json --reason '核对标签后的修正' \
  --operation-id '00000000-0000-4000-8000-000000000001'
```

修正独立于导入事实，后续补采保留修正值；属性修正按键覆盖，其他来源属性保留，平台商品编号保持来源身份。冲突版本拒绝覆盖，同一操作编号重试返回原回执。分类校验使用 `taxonomy.json`。CLI 的 actor 是 `cli`，记录修正不代表经过了额外的人类确认流程，调用者须保留真实核对依据。

所有写操作经过 `operations.apply`；查询仅通过只读连接，不迁移、初始化位置或恢复任务。真实库写入前先备份；开发与演示使用显式的临时数据目录。

## 查询与建议

```sh
.venv/bin/python manage.py purchase-match --data artifacts/purchase-reference-demo \
  --brand '示例牌' --model 'XY-100' --properties '{"容量":"256GB"}'

.venv/bin/python manage.py purchase-match --data artifacts/purchase-reference-demo \
  --platform jd --sku '示例SKU'

.venv/bin/python manage.py purchase-match --data artifacts/purchase-reference-demo --query '物品名称关键词'
```

领域接口为 `match_references(conn, clues, limit=5)`，返回候选、相符理由、冲突字段、尚未核实的字段，以及待采用的字段建议和来源。最多返回 20 个候选；同款多笔订单分别展示。`rank_score` 只用于排序，不是概率；所有结果都需要核对，`automatic_match=false`。

- 同平台 SKU、完整型号与品牌是较强线索；商品文字包含型号但结构化型号缺失时明确说明。数字型号有完整边界，`50503` 不匹配 `505030A`。
- 多词查询要求至少 80% 的词命中，且带数字的词必须命中，避免相邻代际混淆。只用商品条目自己的名称；有名称时不使用可能混入同单其他商品的订单总标题。“适用/兼容”之后的文字不作身份线索，明确设备配件与本体候选分开。
- `鼠标`、`袜子`、`3D打印` 等泛称不作型号锚点，也不建议填入型号。只提供产品系列而缺少代际的型号仍标记待核实；已有完整型号不被较粗的系列值覆盖。
- 第一版使用确定性文字检索，尚无图像相似度、语义检索或通用中文分词，查无结果不能证明没买过；配件、服务和泛称识别仅覆盖有限规则，弱候选仍可能错误。
- 已知型号、品牌和规格冲突会显示为 `conflicting`，不给出填入建议。字段未知时标记待核实；颜色、容量和长度支持少量明确格式的解析与单位归一，未覆盖的写法保留不确定性。
- 历史选款优先于当前商品页同名属性，建议保留逐字段来源。查询提供的型号不会被订单型号自动覆盖。分类建议使用项目分类表并注明规则来源。
- 明确取消、退款、服务或权益记录单列在 `excluded`，没有实物补全建议。服务识别只覆盖明确来源标记与有限的专用标题规则，其他记录仍需核对。

当前没有调用云端模型，也没有传输购买资料。以后接入识别时，只向识别上下文传入少量相关候选及必要商品字段；订单内容作为数据使用，保留与照片直接证据的区别。

物品详情按名称和型号调用同一查询，把尚未决定的候选显示出来。确认、否定、纠错或解绑写入 `item_purchase_links`。候选本身不落库；已经做过决定的条目不再作为新候选出现。关联不修改数量、位置或状态。

## 物品购买信息与关联

迁移 `0006_item_purchase_links.sql` 增加 `item_purchases`（一件物品的 0..n 条购买事实）和 `item_purchase_links`（物品与订单商品的正式关联）。写入经过 `operations.apply`，种类为 `purchase.record`、`purchase.update`、`purchase.revert_record`、`purchase.link`。

购买事实按字段记录来源 `order`、`manual` 或 `agent`。用户在页面或命令行写下的是 `manual`，MCP 或 worker 写下的是 `agent`。未知金额保存为 JSON null，展示为「未知」，不会变成 0；显式 `0` 或 `0.00` 仍是已知的零。只有支付状态为 `reconciled` 时才采用订单金额、条目金额、优惠和实际支付；支付构成还可以在 `payment_not_confirmed` 时展示。页面金额只在标签是「订单金额」或「商品总价」时作为订单金额，「实付款」只在已核对时进入实际支付，不会当成订单金额。订单金额和优惠是「订单口径」，商品条目金额和实际支付是「本条目」。赠品、同单多商品、购买数量大于 1，或同一条目已关联其他物品时，不能分摊到单件的金额保持未知，并写明原因。用户人工改过的字段在再次导入时保留；代理写下的字段可以被后来的补采或用户修改覆盖。重复导入不新增关联，也不丢掉用户的确认、否定或解绑，也不会把用户撤销创建而停用的记录重新激活。来源条目归档后关联仍在，并标明「来源条目已归档」。

关联状态为 `confirmed`、`rejected`、`unlinked`，并保存 actor。用户确认显示「已确认（用户）」，代理确认显示「代理确认」。查询时的候选使用「候选」标签，不写入这两张表。确认退款或服务类条目会被拒绝。一条订单商品可以关联多件物品，一件物品也可以关联多条商品；同 SKU 的多次购买分别关联。解除共享（解绑、否定或纠错到其他条目）后，原条目上仍确认的物品会重算金额。关联已否定或解绑时，撤销购买记录不会把它恢复为有效。纠错可改绑到新的条目标识，并保留关联历史。省略证据字段会保留已有证据，只有显式空列表才清空。份额拆分不复制金额，新物品的购买视图注明金额留在原物品；候选合并不复制购买记录。

物品详情的「购买信息」区块展示平台、店铺、订单号、日期、条目、金额与口径、支付构成和关联状态，可以人工补录、修改、撤销最近一次、确认或否定候选、解绑。更换条目标识的纠错走下面的接口。

- `GET /api/items/<item_id>/purchases`
- `POST /api/items/<item_id>/purchases` 人工补录
- `PUT /api/items/<item_id>/purchases/<purchase_id>` 修改
- `POST /api/items/<item_id>/purchases/<purchase_id>/revert` 撤销
- `POST /api/items/<item_id>/purchase-links` 确认、否定、纠错或解绑
- `GET /api/purchase-lines/<line_id>/items` 从订单商品查看物品

MCP 工具：`get_item_purchases`、`list_purchase_line_items`、`record_item_purchase`、`decide_purchase_link`、`revert_item_purchase`。工具自己读取当前版本；新建补录和新关联使用版本 0。

## 订单图片作为展示参考

用户要求使用订单商品图时，可通过已有 `submit_showcase_candidate` 提交 `kind=reference` 候选，并提供 `order_source={"platform":"jd","order_number":"订单号","sku":"商品编号"}`。此时 `official_source=false`，`source_url` 必须为同一 SKU 的 `https://item.jd.com/<sku>.html`，`image_url` 必须为已核对的京东图片地址。当前仅支持京东。

订单图与官方图是两种来源，不能同时声明。候选的来源名称由服务端保存为“京东订单 <订单号> / SKU <商品编号>”，保留原图片地址和说明；仍显示为参考图，不添加到实拍列表。来源字段表示调用者已核对的订单证据，接口不会登录平台重新验证订单，也不表示已建立库存与订单的正式关联关系。确认采用仍走原展示图选择接口及独立版本，不修改物品身份、数量或原照片。

使用前实际检查图片：分辨率足够不代表内容有效，平台失效占位图必须排除；促销文案、当前价格不能当作历史购买事实。URL 对应的原尺寸图片可直接保存，不将缩略图上采样后声称高清。

## 验证

`tests/test_purchase_references.py` 覆盖去重、跨平台、原始与修正字段共存、操作回执、版本冲突、列表不降级详情、旧条目归档、型号/规格冲突、字段来源、服务和退款分离、隐私字段过滤以及只读查询。`tests/test_item_purchases.py` 覆盖金额口径、未知与显式零、赠品与多商品、跨平台与重复购买、再导入保留人工修改、归档、备份恢复证据、拆分不复制金额、候选合并以及 MCP 往返。迁移另跑 `tests/test_migrations.py`，写边界由 `tests/test_write_pipeline_layers.py` 检查。
