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

客户端事件来自 `POST /api/client-events`：结束点击、下一件、抓拍、换件、录像状态（含待上传段数）、错误文案、页面切到后台或回到前台。浏览器离线时先放在本机，最多 40 条；单条文案最多 180 字；恢复网络后每批最多 20 条补报。超限或带敏感内容的条目会被丢弃并计入 `dropped`，不写盘。

## 隐私

不记录请求体、口令、cookie、Authorization、照片、录像片段或 data URL。帧提示的上下文只用于模型，不进入日志。补漏阶段失败只记异常类型，不记转写、截图路径或模型原文。

## 时间线

```sh
.venv/bin/python manage.py timeline --data <数据目录> --recording <录像编号>
.venv/bin/python manage.py timeline --data <数据目录> --since 2026-10-12T16:28:00+08:00
```

三条日志按事件时间合并，输出为服务器本地时间。`--recording` 只保留带该录像编号的行。
