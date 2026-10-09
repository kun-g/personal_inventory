# 按分类记录物品属性（F4 / Issue #32）

2026-10-09。属性模式放在独立的 `attribute_schemas.json`。序列号和 ISBN 都是属性，不另加物品列。型号继续用物品上的 `model`，不在属性里再记一份。

## 模式

键是分类表里的 `一级/二级`。`templates` 只为了少写重复字段，读出来的模式已经展开。键对不上分类表时，进程在导入时失败。没有模式的分类可以照常入库；对它们写入属性会得到 400「该分类还没有属性模式」。

首批覆盖：

| 分类 | 参数 | 能力 |
| --- | --- | --- |
| 数码设备下的手机与平板、音频、影像、配件、可穿戴 | 颜色、存储容量、序列号 | 无 |
| 电脑与配件下的电脑、外设、存储 | 处理器、内存、存储、序列号 | 无 |
| 衣物下的上装、下装、内衣、运动服、鞋袜 | 尺码、颜色、材质 | 无 |
| 书籍与资料/书籍 | 作者、出版社、出版年、ISBN | 无 |
| 开发板与模块下的开发板、功能模块、套件 | 主控芯片、供电电压、逻辑电平、接口 | 联网、蓝牙 |
| 电子元器件下的芯片、被动元件、分立器件、机电元件、连接器 | 封装、关键参数 | 无 |
| 电子工具与耗材/耗材 | 补货阈值、有效期、是否防潮 | 无 |

耗材这三项与 #35 共用。补货阈值写成「少于 1 卷」这种「比较词 + 数量 + 单位」，不要带「补货：」前缀。有效期是 `YYYY-MM-DD`。是否防潮只填「是」或「否」。`consumable_traits()` 把它们解析成阈值、日期和是否防潮，供 #35 使用。

衣物的尺码和颜色、书籍的作者、开发板的供电电压和逻辑电平是必填缺口。必填只出现在缺口里，不阻止保存。其余分类没有模式，属性先写在备注里。

## 值怎么存

每件物品一行 JSON，表是 `item_attributes`。物品的 GET、PUT 和 `history` 不读这张表。属性有自己的 `version`、`attribute_history` 和操作回执（`attributes` / `attributes_revert`）。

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

写入是整份替换，`capabilities` 和 `parameters` 必须同时给出。`datasheet` 必须有证据，而且型号不能是空的。能力必须落在该分类列出的词里。值最长 120 字。

识别抽取出的候选只接受 `photo` / `note` / `narration` 且 `confidence=read`。照片里看不清、要靠型号推测、证据对不上原文的，都丢掉。参数的值必须出现在证据里。说明和讲解的证据必须是对应原文的子串。讲解以「讲解：」「讲解:」「讲解转写：」「讲解转写:」或「[讲解]」开头。

## 识别

基础识别提示词不带属性模式，长度保持原来的上限。分类确定之后，按这一类单独再抽一次，只注入该类的字段。单件识别写在候选上，用户核对后用 `PUT /api/items/<id>/attributes` 写入。批量整理在确认入库的同一事务里写入，原因是「批量整理后确认入库」。分类改到没有这些字段的类时，这件物品仍然入库，属性不写。

测试环境下不调用属性模型，除非显式设置 `ATTRIBUTE_EXTRACTOR`。

## 搜索

`GET /api/items` 在没有筛选时仍返回原来的物品数组，不含属性文档。加上 `capability`，或成对的 `parameter` 与 `value`，或精确的 `category` 之后，只返回匹配的物品。只给 `parameter` 或只给 `value` 返回 400。能力按词精确匹配，备注里的「能联网」不会命中。

`GET /api/attributes/search` 和 MCP `search_attributes` 继续返回带文档和缺口的结果。MCP `search_items` 把 `capability` 和成对的 `parameter` / `value` 交给上面的列表接口；分类仍按子串筛选，所以「开发板」能匹配「开发板与模块/开发板」。没有新增 MCP 工具。

## 序列号和 ISBN

序列号是数码设备和电脑配件上的属性，标了 `identity` 和 `mask`。API 返回完整值。详情里默认只显示后 4 位，点「显示」才看到全部。ISBN 是书籍属性，标了 `identity`，不打码。两者都不另加物品列。

## 接口

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/api/attribute-schemas` | 展开后的模式和该类的抽取说明 |
| GET | `/api/items/<id>/attributes` | 文档、版本、历史、缺口 |
| GET | `/api/attributes/search` | 精确筛选；至少给能力、分类或成对参数 |
| GET | `/api/items` | 可选 `capability`、成对 `parameter`+`value`、精确 `category` |
| PUT | `/api/items/<id>/attributes` | 用户整份替换。要 `version`、`operation_id`、`reason`。原因不加 `[agent]` |
| PUT | `/api/agent/items/<id>/attributes` | 同上，原因自动带 `[agent]` |
| POST | `/api/agent/items/<id>/attributes/revert` | 恢复属性历史的 before。不修改物品字段 |

相同操作编号和正文返回原回执，并带 `X-Inventory-Replayed: true`。编号被拿去写别的内容，或版本不符，返回 409。

MCP 沿用 `get_item_attributes`、`search_attributes`、`set_item_attributes`。撤销沿用 `revert_change`，`entity=attributes`。模式也可以读资源 `inventory://attribute-schemas`。

写入仍走现有的幂等、版本和 history。统一写操作管线（`inventory.operations.apply`）还在另一条未合并的分支上，这里没有改用它。

## 前端

详情里有一块属性：按当前分类列出字段，序列号默认打码，核对后单独保存。识别建议里能看到属性候选；点「填入」只改表单，保存属性才写入。待整理的核对页只读显示一行属性候选，确认入库时一并写入。完整的属性界面留给正在进行的前端多分支实验。
