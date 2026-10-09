---
name: location-audit
description: "有物的位置巡检：打开一个位置，逐件确认在、不在或多出来，可以顺手记使用频率，记下待查，有照片才把多出来的入库，提交后确认闲置候选。用户说「盘点这个柜子」「这个抽屉对一下」「巡检」「哪些位置该盘了」「待查清单」「这格有什么闲着」时使用。对应 Issue #37，闲置复盘对应 Issue #34。"
---

# 位置巡检

对照一个位置的应有清单做在位确认。术语见 [CONTEXT.md](../../../CONTEXT.md)。规则在服务端，下面只写调用顺序和必须等人确认的地方。

## 连接

只用本仓库的 `inventory_mcp.py`，连本 checkout 的 `.inventory.env` 端口。不要连 `127.0.0.1:8765`。

## 步骤

1. 用户问「哪里该巡检了」时，只调用 `list_due_location_audits`，按逾期、从未巡检的顺序念位置、件数和 `interval_days`。不要开始盘点，除非用户选定一个位置。未定位和随身 / 在用不在这个列表里。
2. 用户问「待查清单」时，调用 `list_missing_findings`。`needs_confirmation` 为 true 的，转述 `confirmation_hint`，问用户要不要处理；不要改 `condition`，也不要调用 `update_item` 把它标成已处理。
3. 确定要盘的位置：用户给的编号、名称，或扫码打开的 `/?location=<id>`。`list_locations` 把名称解成 id。一次只巡检这一个位置，子位置另开一次。
4. `get_location_audit`。`auditable` 为 false 时转述 `blocked_reason`，停止。未定位要先归位，随身 / 在用不盘。
5. 把 `expected` 念给用户，每件记下 `present` 或 `missing`。漏掉或多出来的编号不要猜，重新读计划。`open_missing` 为 true 的是上次待查。`photo_count` 为 0 或身份仍待确认时，只提示以后按补全建议处理，这次不改照片、不改身份。
6. 每件可以问一句使用频率：常用、偶尔、很少、没用过。用户没说就跳过，行里不要带 `usage`，也不要猜，不要记上次使用时间。说了就把原话放进该行的 `usage`。已有频率时先念给用户，用户不改就不要重复提交同一个值。
7. 用户说多出来的：有已上传实拍预览编号就放进 `extras.photos`，没有就只留名称，记成待拍照。不要调用 `create_item` 绕过这次巡检。
8. 列出对应表，等人确认后再 `record_location_audit`。`lines` 正好覆盖 `expected`。不要传间隔。`reason` 写清这次站在哪个位置、确认了什么。新的一次用新 `request_key`，网络重试复用原值。
9. 回复在、不在、新建、待拍照的数量，以及 `next_due_at` 和 `interval_days`。频率有变化时，带上该行的 `history_id`。然后只念返回的 `idle_candidates`：名称、频率、入库天数，以及四个动作（保留、送人、卖掉、丢弃）。有预留或占用的物品不会出现在名单里。名单为空就说这一格没有闲置候选。不要自己用 90 天或购入日期再算一遍。用户要撤销这次巡检时，对返回的巡检 id 再调一次并只填 `revert_audit_id`，换一个新的 `request_key`。同一个 `request_key` 不能换到另一个位置重放。
10. 用户对某一件明确说了保留、送人、卖掉或丢弃之后，复述「将把某物如何处理」，再调用 `decide_idle_candidate`。一次一件。原因不要写赠送对象、价格或序列号。回复写明新状态。备注或状态有变化时留下返回的 `history_id`，用户要反悔时用 `revert_change`。同一天重复保留且备注和状态都没变时，`history_id` 为空，不要再撤销。不要用 `update_item` 改 `condition` 来代替这次确认。
11. 用户说某件待查已经在别处找到：确认位置 id 后调用 `place_found_item`。未定位不能当归位处。位置有变化时，回复留下返回的 `history_id`，用户要改回原位置时用 `revert_change`。位置没变就没有新的 history。归到随身 / 在用时，告诉用户这里之后不再巡检它的在位。新的归位用新 `request_key`。

## 不要做的事

- 不要因为不在、待查超过 180 天、或出现在闲置候选里，就 `update_item` 改成 `disposed`，也不要删物品或删位置。用户没选动作之前只念名单。
- 不要在巡检里改数量、分类、身份，也不要自己指定巡检间隔。数量对不上只写在该行 `note`。
- `audit_stale` 时重新 `get_location_audit`，用新的 `request_key` 提交。
- 归档位置可以巡检；警告只说明它已归档，不要顺手取消归档。
