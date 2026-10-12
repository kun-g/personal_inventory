# 京东订单详情与列表采集

## 实物整理报告

截图索引是原始证据浏览器。面向入库的报告由 `scripts/order_intake/purchase_report.py` 生成，流程和字段见 [订单资料整理](../order_intake/README.md#详情资料整理)。它把平台订单、实物候选、赠品关系和非实物权益分开，支持一单多物和赠品独立订单，不把页面合计直接写成物品成本。

详情采集能识别当前已验证布局的回购补贴权益页：同时出现「京东延保订单」、商品区域「回购补贴」和「补贴奖励」，才标记非实物。保存订单元数据后返回，不进入商品快照。普通商品页里的促销「补贴」文字不会触发排除；其他功能性订单仍需核对。

金额按标签读取。「共减 ¥123.4 合计 ¥0」记录为页面共减 123.4、页面合计 0；**共减可能含礼品卡支付，不能直接当成优惠**。采集器还会打开「实付款」的「金额明细」，保存商品总价、运费、折扣、礼品卡等项目，再关闭弹层继续快照。解析器分开优惠与储值支付，并核对收支等式；项目不认识或金额不平时保留待核对，不生成已支付总额。

交易快照处于加载/转场画面时只观察，不滚动；完整内容出现后才采集和滚动，防止先滚动丢失商品顶部。金额弹层打开后，指针移到标题左侧留白，再采集，避免遮挡价格造成 OCR 错误。

## 逐单详情（入库资料使用这个入口）

`details.mjs` 会打开列表里每一笔订单，展开「全部订单信息」，保存商品区域、订单编号、下单时间、金额明细及可用的交易快照，再返回原列表位置。支持已实测的普通订单与「京东延保订单」。列表截图只用于导航依据，不计为详情交付。

在内置 `cua_repl` 绑定 `phone` 后执行；需从「全部订单」的正确起点开始，新一轮使用独立目录：

```javascript
var details = await import('/absolute/path/personal_inventory/scripts/jd_order_capture/details.mjs');
var detailDir = '/absolute/path/personal_inventory/artifacts/jd-orders/details-session';
var result = await details.captureDetailsBatch({app: phone, outputDir: detailDir, maxSteps: 40});
nodeRepl.write({status: result.status, attempts: result.orders.length});
```

只有 `batch_limit` 表示正常分批返回；再次调用同一目录继续。`list_stalled`、`list_overlap_lost`、`list_position_changed`、`disconnected`、`unexpected_page` 或异常返回均须先检查实际画面，不能盲目重试。每批上限约 45 秒；在耗时的单步结束后返回。

列表用可见状态文字定位订单，返回后核对位置；滚动通过前后文字位置检查重叠。同名商品不直接去重，详情中相同订单号才标记重复。点击前重新截图，布局发生变化时不发送点击。订单号旁的浅色分隔线可能被 OCR 识别成 `1`，辅助程序记录字符位置与深色像素比例，只有该候选没有深色笔画时才排除；OCR 值仍需对照原图核对。

本机实测列表偶尔不响应单次滚动，连续两次小幅滚动曾恢复，随后也出现无响应。因此详情脚本对列表发送一对小幅滚动后检查重叠；详情页使用单次滚动。它不能保证绕过镜像或应用的输入问题，连续无移动会停止。不要把停滞当成订单末端。

`details.json` 保存进度，`detail-*.jpg/png` 为原始截图，配套 OCR 和点击前的 `.verify.image` 保留证据。普通终端可用以下命令生成按订单分组的网页与 `orders.json`：

```sh
node --input-type=module -e 'const m = await import("./scripts/jd_order_capture/details.mjs"); console.log(await m.buildDetailsIndex("/absolute/output/directory"));'
```

在输出目录创建 `STOP` 文件可停止；确认运行结束后移走它再恢复。`.details.lock` 防止同目录并发。断线后页面可能回到顶部，须核对位置再恢复；此脚本不自动导航到之前的断点。

详情字段齐全才标记详情已保存；商品全名、规格、多商品订单的折叠内容和不可用的交易快照仍可能需要补采。新布局会停止供检查。`allHistoryComplete` 始终保留为 `false`，不把已采若干单描述为完整历史导出。这个入口也不执行任何库存写入。

## 原有列表采集入口

通过自带 computer use 的 `cua` 会话操作 iPhone 镜像，在本地逐屏保存订单列表截图、OCR 和断点索引。适用于先采集购买记录，再核对物品身份与现有库存。只调用绑定应用的 `getAXState`、`getScreenshot`、`scroll` 和 `click`，没有 Orca、全局鼠标控制或剪贴板输入的回退路径。

## 运行

需要 Mac、已连接的 iPhone 镜像、京东已登录并停在「全部订单」、可用的自带 computer use 会话，以及 Xcode Command Line Tools 的 `swiftc`。本机 Apple Vision 做 OCR，不上传照片。OCR 辅助程序首次运行时编译到临时目录。

以下 JavaScript **在自带 computer use 的 `cua_repl` 中执行**，不能作为普通 Node 程序直接控制手机。首次选择应用必须单独调用：

```javascript
var phone = await cua.getApp('com.apple.ScreenContinuity');
```

查看返回的镜像状态后，再加载采集模块。路径替换为本机 checkout 和本轮独立输出目录：

```javascript
var capture = await import('/absolute/path/personal_inventory/scripts/jd_order_capture/capture.mjs');
var outputDir = '/absolute/path/personal_inventory/artifacts/jd-orders/session-01';
var result = await capture.captureBatch({
  app: phone,
  outputDir,
  rewind: true,
  maxScreens: 30,
});
nodeRepl.write({status: result.status, screenshots: result.orderScreens});
```

`rewind: true` 只在新目录生效：先向上滚动，连续两次没有实质移动后转为向下采集。顶部判断是滚动观察结果，不能证明账号所有订单都可在此列表访问。

返回 `batch_limit` 后，在同一会话继续调用。每批应在一分钟内返回，让操作者能查看进度；遇到 `disconnected`、`needs_user`、`unexpected_page`、`recommendations_review_needed` 或 `page_changed_before_click`，先查看实际画面，再恢复采集。

```javascript
var result = await capture.captureBatch({app: phone, outputDir, maxScreens: 30});
nodeRepl.write({status: result.status, screenshots: result.orderScreens});
```

每次只发送一次滚动，再截图落盘，避免连续滚动的惯性加速。更换窗口尺寸、系统或工具版本后先检查相邻截图的重叠范围；本次实测单步约 200 像素。`direction: 'up'` 可在新目录从末端向顶部补采，方向写入索引后沿用；默认 `down`。图片数量不是订单数量。同一订单可跨多张图，合并订单可能只展示缩略图。

## 保存和停止

每张截图按实际字节格式保存为 `screen-000001.jpg` 或 `.png`，写入并读回 SHA-256 校验后才允许下一个动作。对应 `.ocr.json` 保存文字、置信度、图片坐标。`manifest.json` 记录来源、阶段、动作意图、截图哈希与当前状态；校验点击目标的图片保存在 `.verify.image`。

运行期间可在普通终端查看进度或请求停止：

```sh
node scripts/jd_order_capture/capture.mjs status /absolute/output/directory
node scripts/jd_order_capture/capture.mjs stop /absolute/output/directory
node scripts/jd_order_capture/capture.mjs index /absolute/output/directory
```

`index` 生成可直接打开的本地 `index.html`，展示采集阶段的订单截图与 OCR 原文；不包含回到顶部时的重复探测图，也不把断线画面计为订单。生成后继续采集时，可再运行一次更新页面。

`stop` 创建 `STOP` 文件，每次 UI 输入前都会检查。恢复时由操作者移走 `STOP` 文件，再调用 `captureBatch`。同一个目录有并发锁；进程异常退出留下 `.capture.lock` 时，先确认原会话没有继续运行，再移走这个锁。缺索引的图片仍保留，续采不会覆盖已有文件。恢复后从手机当前页面继续，须核对最后截图；不能假设用户没有移动页面。

截图和 OCR 含私人购买信息，存放在被 Git 忽略的 `artifacts/`。不将私有截图或 OCR 复制到代码与测试目录。

## 自动化边界

- 识别订单页、红色「全部」与状态筛选；不符合预期就停止。
- 唯一自动点击目标是新截图中高置信度的完整「展开更多订单」。点击前再次截图核对，位置变化就停止。断线后不自动点击「重试」或处理验证码。
- 页面连续不变返回 `stalled_review_needed`；进入保留订单页顶栏的商品推荐流会返回 `recommendations_review_needed`。两者都不能当成采集完成，须检查列表与推荐区交界处是否还有历史入口。只有明确的「没有更多订单」提示才记录 `reachedVisibleEnd`，仍不宣称账号所有历史订单均已覆盖。
- 采集对象是列表。被截断的商品名、多商品订单的明细、订单号与日期可能需要另开详情补采；OCR 保留原样，不能直接当成准确订单表。
- 不写库存。购买数量不等于现在持有数量，订单截图也不能代替实物核对。

镜像一次只支持一台 Mac 和一部 iPhone，闲置时会自动暂停，解锁手机也会结束镜像。具体原因先看窗口提示；不能仅凭断线认定是哪台设备造成的。[Apple 官方说明](https://support.apple.com/en-us/120421)

## 验证

```sh
node --test tests/jd_order_capture.test.cjs tests/jd_order_details.test.cjs
```

测试使用临时目录和模拟应用，检查先落盘再滚动、异常停止、准确的点击白名单、点击前二次校验、续采、并发锁和停止文件。真机结果单独记录在 `docs/validation/`。
