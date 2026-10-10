# 按分类记录物品属性（F4 / Issue #32）

2026-10-09。属性模式放在独立的 `attribute_schemas.json`。纯校验、抽取和展示规则由 `inventory/items/attribute_schema.py` 提供，根 `attributes.py` 保留 HTTP 适配与兼容导出。序列号和 ISBN 都是属性，不另加物品列。型号继续用物品上的 `model`，不在属性里再记一份。

## 模式

键是分类表里的 `一级/二级`。`templates` 只为了少写重复字段，读出来的模式已经展开。键对不上分类表时，进程在导入时失败。没有模式的分类可以照常入库；对它们写入属性会得到 400「该分类还没有属性模式」。

首批覆盖：

| 分类 | 参数 | 能力 |
| --- | --- | --- |
| 数码设备下的手机与平板、音频、影像、配件、可穿戴 | 颜色、存储容量、序列号 | 无 |
| 电脑与配件下的电脑、外设、存储 | 处理器、内存、存储、序列号 | 无 |
| 衣物下的上装、下装、内衣、运动服、鞋袜 | 尺码、颜色、材质 | 无 |
| 书籍与资料/书籍 | 书名、作者、出版社、出版年、版次、ISBN | 无 |
| 开发板与模块下的开发板、功能模块、套件 | 主控芯片、供电电压、逻辑电平、接口 | 联网、蓝牙 |
| 电子元器件下的芯片、被动元件、分立器件、机电元件、连接器 | 封装、关键参数 | 无 |
| 电子工具与耗材/耗材 | 余量、余量精度、余量单位、补货阈值、有效期、是否防潮、上次更换干燥剂 | 无 |

耗材参数与 #35 共用。补货阈值写成「少于 1 卷」这种「比较词 + 数量 + 单位」，不要带「补货：」前缀。有效期是 `YYYY-MM-DD`。是否防潮只填「是」或「否」。`consumable_traits()` 把它们解析成阈值、日期和是否防潮，供 #35 使用。余量及精度、单位单独放在属性中，与物品库存数量独立；三种动作、历史速度和 30 天防潮规则见 [consumables.md](consumables.md)。

衣物的尺码和颜色、书籍的作者、开发板的供电电压和逻辑电平是必填缺口。必填只出现在缺口里，不阻止保存。其余分类没有模式，属性先写在备注里。

模式中的 `completion` 同时维护适用的物品字段与拍摄角度，并在加载时校验结构、字段白名单、角度枚举及 label/tip，配置错误直接报错；#28 的补全建议直接复用本模式的全部参数缺口，不另建属性表。照片质量随基础识别请求一并返回，不增加视觉调用；见 [补全建议](completion.md)。

## 值怎么存

每件物品一行 JSON，表是 `item_attributes`。物品的 GET、PUT 和 `history` 不读这张表。属性有自己的 `version` 和 `attribute_history`。写入走 `inventory.operations.apply`：`SetAttributes` 与 `RevertAttributes` 在 `inventory/items/attributes.py`。路由和 MCP 只构造命令。回执只保存这次写入的文档、版本和新的历史编号，不把整段历史再存一份。回执里的打码字段只有末 4 位，重放拿不回原文。

```json
{
  "capabilities": [
    {"value": "联网", "source": "photo", "confidence": "read", "evidence": "丝印写着联网"}
  ],
  "parameters": {
    "logic_level": {"value": "3.3V", "source": "photo", "confidence": "read", "evidence": "逻辑电平 3.3V"}
  }
}
```

来源和置信度只能成对出现：

| source | 含义 | 允许的 confidence |
| --- | --- | --- |
| `photo` | 照片 | `read`、`inferred` |
| `note` | 说明 | `read` |
| `narration` | 讲解 | `read` |
| `datasheet` | 按型号查资料 | `unverified`、`confirmed` |
| `user` | 用户确认 | `confirmed` |
| `record` | 从已有记录整理 | `inferred`、`confirmed` |

写入是整份替换，`capabilities` 和 `parameters` 必须同时给出。`datasheet` 必须有证据，而且型号不能是空的；书籍也可以用文档中校验通过的 ISBN 作为版次标识，型号无需重复记录 ISBN。书籍查询补全见 [book-isbn.md](book-isbn.md)。能力必须落在该分类列出的词里。值最长 120 字。

识别抽取出的候选只接受 `photo` / `note` / `narration` 且 `confidence=read`。照片里看不清、要靠型号推测、证据对不上原文的，都丢掉。参数的值必须出现在证据里。说明和讲解的证据必须是对应原文的子串。讲解以「讲解：」「讲解:」「讲解转写：」「讲解转写:」或「[讲解]」开头。整批说明只有在这一次整理只产生一件物品时才当作证据；多件时只用该候选自己照片上的说明，避免一条备注填到每一件上。

网页可以写 `source=user`、`confidence=confirmed`。代理不能新增或改写这样的事实；与当前存储逐字段相同的可以原样保留。

## 识别

基础识别提示词不带属性模式。两条提示词都已经接近 600 字上限（单件约 592，批量约 590），加不进属性说明，所以没有把模式并进第一次调用。单件识别在分类确定后可以再抽一次，只注入该类的字段；批量整理不再为每个候选追加这次调用。模型若在第一次 JSON 里带了 `attributes`，仍按上面的规则过滤后留在候选上。

单件识别的属性只写在候选上。用户在详情里核对，用 `PUT /api/items/<id>/attributes` 写入。批量整理的核对页只读显示这一行，入库不写属性；候选上的提取结果留在批次里，等用户在物品详情里保存。分类改到没有这些字段的类时，物品仍然入库。撤销属性时按历史里记下的文档恢复，不按物品现在的分类重验，因此改了分类之后仍能恢复。撤到空文档时不删行，版本继续递增，所以清空本身还能再撤销，过期的版本号也不能在清空并重写之后覆盖新记录。

测试通过 `Context.model`（应用测试为 `app.model_context.model`）注入 `FakeVisionModel`；属性抽取与单件、批次识别共用模型接口，不调用真实模型，也不再使用 `ATTRIBUTE_EXTRACTOR`。

## 搜索

`GET /api/items` 在没有筛选时仍返回原来的物品数组，不含属性文档。加上 `capability`，或成对的 `parameter` 与 `value`，或精确的 `category` 之后，只返回匹配的物品。只给 `parameter` 或只给 `value` 返回 400。能力按词精确匹配，备注里的「能联网」不会命中。

`GET /api/attributes/search` 和 MCP `search_attributes` 继续返回带文档和缺口的结果。MCP `search_items` 把 `capability` 和成对的 `parameter` / `value` 交给上面的列表接口；分类仍按子串筛选，所以「开发板」能匹配「开发板与模块/开发板」。没有新增 MCP 工具。

## 序列号和 ISBN

序列号是数码设备和电脑配件上的属性，标了 `identity` 和 `mask`。打码看模式里的 `mask`，不写死参数名。值和证据默认都只留末 4 位。读取、历史、写入回执，以及代理看到的待整理候选，都按这套规则。`reveal=1` 或 MCP `reveal=true` 才返回原文；回执没有这个开关。把打码值原样写回会保留库里的原值，其他含 `•` 的写入会拒绝。详情编辑用 `reveal=1` 装入原值，保存后再读一次，页面上仍默认打码。ISBN 标了 `identity`，`mask` 为假，不打码。两者都不另加物品列。

## 接口

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/api/attribute-schemas` | 展开后的模式和该类的抽取说明 |
| GET | `/api/items/<id>/attributes` | 文档、版本、历史、缺口。默认打码，`reveal=1` 才是完整值 |
| GET | `/api/attributes/search` | 精确筛选；至少给能力、分类或成对参数 |
| GET | `/api/items` | 可选 `capability`、成对 `parameter`+`value`、精确 `category` |
| PUT | `/api/items/<id>/attributes` | 用户整份替换。要 `version`、`operation_id`、`reason`。原因不加 `[agent]` |
| PUT | `/api/agent/items/<id>/attributes` | 同上，原因自动带 `[agent]`。不能新增或改写 `user` / `confirmed`；未改的可以保留。回执里的打码字段是打码值 |
| POST | `/api/items/<id>/attributes/revert` | 恢复属性历史的 before。不修改物品字段，也不按当前分类重验 |
| POST | `/api/agent/items/<id>/attributes/revert` | 同上，原因自动带 `[agent]` |

相同操作编号和命令返回当时的回执，并带 `X-Inventory-Replayed: true`。编号被拿去写别的内容，或版本不符，返回 409。回执不含历史列表；属性撤销回执附 `reverted_history_id`，耗材据此排除被撤回的余量观测，没有新增数据库列。

MCP 沿用 `get_item_attributes`、`search_attributes`、`set_item_attributes`。`set_item_attributes` 必须提供 `request_key`，同一次重试复用，新的修改换新值。撤销沿用 `revert_change`，`entity=attributes`。模式也可以读资源 `inventory://attribute-schemas`。

## 前端

详情里有一块属性：按当前分类列出字段，模式里标了 `mask` 的值默认打码，核对后单独保存。识别建议里能看到属性候选；点「填入」只改表单，保存属性才写入。待整理的核对页只读显示一行属性候选，确认入库不会把它们写进物品。完整的属性界面留给正在进行的前端多分支实验。
