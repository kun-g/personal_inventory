# 核对工具与文件格式

从仓库根运行，依赖项目现有 Pillow，不需要数据库或云端检测依赖：

```sh
.venv/bin/python scripts/inventory_review/server.py \
  --review-dir artifacts/my-review --seed artifacts/my-review/seed.json \
  --answers artifacts/my-review/answers.json \
  --processing artifacts/my-review/processing.json \
  --media-root artifacts/my-review --port 8825
```

先创建 review 目录和 seed；answers / processing 不存在时以空状态读取，**启动不创建或覆盖它们**。省略后三个文件参数时默认 review 目录内同名文件；省略 `--port` 时由系统分配空闲端口并在终端打印 URL。文件参数按当前工作目录解析，seed 内相对图片路径按 seed 所在目录解析。未保存的浏览器草稿按 review 文件隔离，恢复时沿用同一浏览器、host 和端口。仅允许 loopback，默认 127.0.0.1；不要选正在使用的服务端口。多个媒体根用重复 `--media-root` 显式允许，默认只允许 review 目录。程序不扫描目录，只提供 seed 声明的图片；越界、缺文件或不支持格式会显示为不可用。

## seed.json

```json
{
  "schema_version": 2,
  "review_id": "workbench-2026-10",
  "title": "工作台批量核对",
  "photos": [{"id": "photo-01", "path": "photos/01.jpg"}],
  "locations": [{"id": "location-id", "name": "工作台", "parent_id": null}],
  "inventory": [{"id": "item-id", "name": "蓝盒", "location_id": "location-id", "images": [{"photo_id": "photo-01"}]}],
  "candidates": [
    {
      "review_id": "C01", "number": "1", "name": "蓝盒", "region": "桌面",
      "category": "收纳用品", "inventory_state": "possible_match",
      "target_item_id": "item-id", "next_check": "确认是否为同一实物",
      "images": [{"photo_id": "photo-01", "boxes": [[0.1, 0.2, 0.3, 0.4]], "seconds": 12.3}]
    },
    {
      "review_id": "C02", "number": "2", "name": "杯子", "region": "桌面",
      "images": [{"photo_id": "photo-01", "boxes": [[0.6, 0.2, 0.2, 0.5], [0.8, 0.3, 0.1, 0.1]]}]
    }
  ]
}
```

分类示例仅表达字段结构，实际值查 taxonomy。候选 `review_id` / 照片 ID 必须唯一，由字母、数字、点、下划线和短横线组成。`number` 是显示编号，建议显式提供并永久保留；省略时按 seed 顺序编号，之后只在末尾追加。颜色由 `review_id` 稳定生成，筛选不改变编号或颜色。`region` 自由文本，界面自动生成区域筛选。

`images` 也接受 `{path: "...", photo_id: "...", boxes: [...]}`；同图各项必须使用相同 ID。旧原型的路径字符串数组、`timestamps_seconds`、`possible_existing` 名称列表及 `already_updated` 状态都可读取；不再根据物品名称猜图片。旧库存对比图请放入 `inventory[].images`。已有照片的路径字符串可与顶层 `photos` 自动对上；无显式 ID 时按本机规范路径生成不含明文路径的散列 ID。可选 `comparison_notes` 为说明文本数组。响应仅发布白名单字段，`video`、原图片路径等本机字段不发布。

候选可以带可选 `parent_review_id`，合法值是本 seed 里另一个候选的 `review_id`。公开 seed 会带上合法字段，页面在列表和展开说明里显示「从该编号拆出」。空值、null 和缺省都不是来源，不显示这句。不是字符串、不在本 seed 或指向自己时不阻止启动，公开结果里也不显示来源；stderr 只打一行警告，内容是候选编号和原因，不打印来源原值。手动补充项的来源仍只写在 answers 的 `parent_review_id`，启动不把补充项迁进 seed，也不改 answers 或 processing。

某一张照片文件不存在、格式不受支持或不在媒体白名单时，公开结果里该张 `url` 为 null，并带 `unavailable` 说明。同一候选的其他可用照片仍照常发布。页面按张显示失效占位和说明，不因为还有可用照片就把失效的那张省掉。

框为 `[x,y,w,h]`，各值是相对于 **EXIF 方向校正后的完整图片** 的比例。宽高必须大于零，整个框在 0..1 内。界面没有裁切，缩略、展开、放大共用同一坐标平面。框只表示定位，不作为身份或件数证据。没有框用 `[]`；无效 seed 框显示警告且不画，源文件仍原样保留。保存的框若无效或错绑到该候选未关联的照片，接口返回 400 和具体 `entry_id`。

## answers.json：用户原始标注

```json
{
  "schema_version": 2, "review_id": "workbench-2026-10", "revision": 3,
  "answers": {
    "C02": {"choice": "new", "name": "杯子", "model": "", "category": "",
      "target_item_id": "", "location_id": "", "precision": "exact", "quantity": null,
      "unit": "", "notes": "数量稍后补", "boxes": {"photo-01": [[0.6, 0.2, 0.2, 0.5]]}}
  },
  "manual": [{"id": "m-unique-id", "region": "桌面", "parent_review_id": "C02", "choice": "", "name": "拆出的对象", "precision": "unknown", "quantity": null, "unit": "", "notes": "待确认"}]
}
```

`choice` 是 `existing/new/ignore/reshoot/空`；未填表示尚未决定。`boxes` 按本候选的 `photo_id` 覆盖 seed 框；键缺失沿用 seed，值 `[]` 明确清除。手动拆分项继承父候选的照片但不继承父框，也不复制其数量或决定。独立补充项无照片时只能保存核对，入库前需补图或由 agent 为该项建有图 seed 候选。

数量可以为 null，单位可为空，`exact/estimate/unknown` 均可存草稿；unknown 的数量必须为空。未作答、已处理项都可修改保存。`choice_label` 是兼容派生字段，不作为处理判定。服务器原子保存，严格检查 `base_revision`，每次更改前把上一份完整文件写入 `answers.json.history/修订号.json`；读取旧版时不落盘迁移。

## Agent 更新框或补充候选

新 seed 先写副本检查再重启自己的核对实例；候选 ID 与照片 ID 保持稳定。正在核对时调框优先使用同一保存接口，与人共享乐观锁：

```python
import json
import urllib.request
base = "http://127.0.0.1:8825"
with urllib.request.urlopen(base + "/api/answers") as response:
    saved = json.load(response)
with urllib.request.urlopen(base + "/api/seed") as response:
    seed = json.load(response)
# 先观察 /media/<photo_id> 的实际显示图。目标还没有答案时，保留候选字段并用空 choice。
candidate = next(item for item in seed["candidates"] if item["review_id"] == "C02")
if "C02" not in saved["answers"]:
    # 与页面 blankAnswer 的字段默认映射一致；写框不替用户作出核对决定。
    row = {key: candidate.get(key) or "" for key in
           ("name", "model", "category", "location_id", "unit", "notes")}
    row.update(choice="", target_item_id="", precision=candidate.get("precision") or "unknown",
               quantity=candidate.get("quantity") if candidate.get("precision") else None)
    saved["answers"]["C02"] = row
row = saved["answers"]["C02"]  # 已有答案完整保留，包括用户明确清空的字段。
row.setdefault("boxes", {})["photo-01"] = [[0.6, 0.2, 0.2, 0.5]]
payload = {"schema_version": 2, "review_id": seed["review_id"], "base_revision": saved["revision"],
           "answers": saved["answers"], "manual": saved.get("manual", [])}
request = urllib.request.Request(base + "/api/answers", data=json.dumps(payload).encode(),
    headers={"Origin": base, "Content-Type": "application/json", "X-Review-Client": "inventory-review"})
with urllib.request.urlopen(request) as response:
    print(json.load(response)["revision"])
```

HTTP 409 时保留准备好的本机补丁，重读当前文件后按条目和字段合并；不替换整个 answers，也不自动重放旧文件。`boxes` 整份是一个字段：同一候选里不同照片或同一张照片上的不同框，只要两边都改过这份对象且结果不同，就整份冲突，由人选择本机或服务器的这一字段。框数组没有稳定编号，按出现顺序自动拼接会把插入和删除对错；不同候选在同一张照片上的框已经是不同条目，本来就会分开合并。因此不按框、也不按照片键自动合并。页面内“调整定位框”提供同一数组编辑、清除和草稿恢复。坐标输入错误的原文本也保存在本机草稿，可回到该行修正。
