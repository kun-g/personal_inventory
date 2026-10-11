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

按画面估计垂直滚动量，并预留约 15% 的画面给固定顶栏和底部。相邻选中帧的滚动距离不超过剩余可滚动高度，因此高度不超过画面 45% 的订单卡片至少会完整落在一帧里。录屏末尾如果还在滚动，会再留一帧。请匀速下滑；一次甩动超过这个间距时，中间没有画面，覆盖不住被甩过的订单。

## 去重

同一条订单在多帧里重复出现时合并。平台、店铺、标题、规格、实付金额、下单时间都相同才视为同一条。某一帧把时间或金额留空时，用另一帧补上；两边都有且不同，则保留成两条（例如隔天再次购买）。标题被截断、且缺金额或规格时，并入更长的那条。

## 比对分组

保守的默认规则，购买信息以后要不要写进库存另说：

- 状态含「退款 / 已取消 / 交易关闭」，或标题、规格、状态含「话费 / 会员 / 充值 / 红包 / 优惠券 / 流量包」→ **非实物或已退款**。店铺名里的「会员」不算。
- 其余订单里，库存名称（至少 4 个字，且不是「待识别物品」「待确认物品」）出现在标题或规格中，或标题被库存名称包含，或标题与名称相似度达到 `inventory.items.duplicates.THRESHOLD` → **可能已入库**，最多列 3 条。
- 其他 → **库存里没有**。

比对只产生 `matches.md` 和 `matches.json`，不创建物品、不修改数量或备注。

## 隐私

订单列表里有店铺、商品、金额和时间。抽帧会把这些画面发送到上面配置的云端模型。用户已同意照片和视频发送给云端模型处理。`artifacts/`、`data/` 和原始视频都不进 Git。
