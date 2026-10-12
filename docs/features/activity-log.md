# 日志与复盘

请求、领域事件和客户端上报都写在数据目录的 `logs/` 下，不进 Git，也不进库存数据库。`manage.py backup` 不打包这三份日志。

## 位置与轮转

| 文件 | 内容 |
| --- | --- |
| `logs/requests-YYYY-MM-DD.jsonl` | 每个 HTTP 响应一行 |
| `logs/events-YYYY-MM-DD.jsonl` | 服务端观察到的领域事件 |
| `logs/client-YYYY-MM-DD.jsonl` | 浏览器上报的操作事件 |

日期按服务器本地时间。下一次写入或 `manage.py timeline` 读取时，距今满 30 天的文件会删除（含当天在内保留 30 个日期）。目录权限 `0700`，文件权限 `0600`。

## 字段

请求行：`time`、`method`、`path`（路由模板，不是带查询串的原始地址）、`status`、`ms`、`bytes_in`、`bytes_out`、`session`（会话 cookie 的 SHA-256 前 16 位）、`client`（`X-Inventory-Client`，只接受短标识）。片段上传只保留 `time`、`method`、`path`、`status`、`ms`、`bytes_in` 和录像编号。

领域事件带 `kind`，并在有编号时带 `recording_id` / `batch_id`。边拍边录包括开始录像、每帧提示（名称、`same_item`、是否建议抓拍、耗时）、片段（序号、字节数、到达时间与录制开始时间的差）、`/end` 结果、关联批次，以及补漏的排队和转写、切段、分类、写入的开始、结束、失败。批次识别和保存入库、单件识别也各记开始、结束或失败。

客户端事件来自 `POST /api/client-events`：结束点击、下一件、抓拍、换件、录像状态（含待上传段数）、错误文案、页面切到后台或回到前台。浏览器离线时先放在本机，最多 40 条；单条文案最多 180 字。在线时大约每秒合并成一批，每批最多 20 条；页面切到后台会立刻上报。这一次请求最多 32 KB。同一客户端每分钟最多 120 次，按地址计算，不看会话 cookie。连接来自回环地址时（例如 Cloudflare Tunnel 在本机接入），才采用 `CF-Connecting-IP`；其他来源只用连接地址，不看 `X-Forwarded-For`。帧提示的每 2 秒限流使用同一地址规则。超过后返回 429，客户端会丢掉这一批。一条不合格只丢弃这一条，接口仍返回成功，并在 `dropped` 里计数。客户端遇到其他 4xx 也会丢掉这一批，避免卡住后面的上报；网络错误和 5xx 留在本机稍后再试。

经 `apply` 写入的领域事件在事务提交成功后才落盘。回滚不会留下没有发生的记录。识别、帧提示、`/end` 和补漏阶段在事务外，仍在当时写入。

## 隐私

不记录请求体、口令、cookie、Authorization、`access_code`、token、照片、录像片段或 data URL。控制字符、换行、U+2028/U+2029 和双向控制符在客户端上报写入前换成 `\xNN` 或 `\uNNNN`。帧提示的上下文只用于模型，不进入日志。补漏阶段失败只记异常类型，不记转写、截图路径或模型原文。

## 时间线

```sh
.venv/bin/python manage.py timeline --data <数据目录> --recording <录像编号>
.venv/bin/python manage.py timeline --data <数据目录> --since "2026-10-12 16:28"
.venv/bin/python manage.py timeline --data <数据目录> --since 2026-10-12T16:28:00+08:00
```

三条日志按服务器收到的时间合并；没有 `received_at` 时用事件自己的 `time`。两条时间相差不少于一秒时，行首仍是事件时间，后面注明收到时间。不带时区的 `--since` 按服务器本地时间理解，比较的也是这条排序时间。`--recording` 保留该录像编号的行，并按 `live.recording.link_batch` 带上这些批次的识别和保存入库。输出里的控制字符显示为可见转义，不会另起一行，也不会交给终端执行。领域事件的文本字段超过 180 字时截到 180 字。
