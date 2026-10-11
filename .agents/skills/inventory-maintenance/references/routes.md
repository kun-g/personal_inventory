# 维护时的其他改动

只在用户明确要改这一项时打开。补拍清单本身不触发下面的写入。每条都只提交用户确认过的字段。写入真实库存前先备份。同一次重试复用 `request_key`，下一次修改换新值；409 后重新读取再提交。

## 数量

用户说出数量后，`update_item` 的 `changes` 只含 `quantity`、`precision`、`unit`。数清用 `exact`，用户带「大概」「左右」等说法用 `estimate`，说不清用 `precision=unknown` 且 `quantity` 为 null。照片里能数出多少、照片张数、金额和规格都不写成数量。规则正文在 [入库识别与分类](../../inventory-intake-classification/SKILL.md) 第 5 节。

## 位置

按 [库存助理](../../inventory-assistant/SKILL.md) 的口述归位解析位置树。用户确认后，`changes` 只含 `location_id`。位置不存在时，先确认名称、上级和编码，再 `create_location`。

## 型号与分类

型号只写用户确认、且照片或铭牌上完整可读的文字；只读到一半就保持空，并把读到的片段留在对话里。分类写成 taxonomy 里的 `一级/二级`，用户点头后 `changes` 只含 `category`。身份保持原状；用户另行核实身份后才传 `identity_verified=true` 并把 `identity` 设为 `confirmed`。

## 重复候选

疑似重复用 `get_candidate_duplicates(batch_id, candidate_id)`，指定目标时再取 `merge_plan`。写合并前复述具体方案并得到确认，然后 `merge_candidate`。撤销用 `revert_change(entity="candidate_merge", item_id=merge_id, history_id=0, ...)`。步骤以 [库存助理](../../inventory-assistant/SKILL.md) 的「候选重复核对与合并」为准。同款另一件才 `commit_candidates`，并在 `separate_candidate_ids` 里列出用户确认的候选。

## 属性、耗材、书籍

- 普通属性：`get_item_attributes` 读整份文档，`set_item_attributes` 写整份。代理新增的事实用 `record` / `inferred`，保留已有的 `user` / `confirmed`。撤销用 `revert_change(entity="attributes", ...)`。
- 耗材余量、补货、干燥剂走 [耗材补货](../../consumable-restock/SKILL.md)，用 `update_consumable`，不用库存 `quantity` 代替余量。
- 书籍 ISBN、作者、出版社走 [书籍 ISBN](../../book-isbn/SKILL.md)。先展示候选，用户选定字段后再 `apply_book_candidate`。

## 巡检与展示图

逐件确认在不在，走 [位置巡检](../../location-audit/SKILL.md)。「哪里该巡检了」用 `list_due_location_audits`，不在补拍清单里另算 90 天。

换展示图走 [物品展示图](../../item-showcase/SKILL.md)。`set_item_showcase` 要 `confirmed_by_user=true`，并带上刚读到的 `current.version`。参考图和生成图不写入 `items.photos`。
