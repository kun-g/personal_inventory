# 订单录屏导入（#97）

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
