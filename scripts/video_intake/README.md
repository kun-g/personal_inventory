# 视频入库 agent 工作流（#5 验证）

这些脚本把「边拍边讲」的视频变成待整理候选，不修改应用代码。中间产物统一放在被 Git 忽略的 `artifacts/video_intake/<名称>/`；视频本身不要复制进仓库。验证结果见 `docs/video-intake-validation.md`。

```sh
V=~/workspace/raw/personal_inventory/videos/IMG_4600.MOV
O=artifacts/video_intake/IMG_4600

# 1. 抽音频、本机 Whisper 转写（mlx-whisper large-v3-turbo）、逐帧清晰度/运动/画面变化统计
uv run --with mlx-whisper --with pillow python scripts/video_intake/extract.py "$V" "$O"
# 2. 关键帧拼图 + 转写交给 Claude，按物品切段并用画面校正；为每段挑候选帧
uv run --with httpx --with pillow python scripts/video_intake/segment.py "$V" "$O"
# 3. 每段候选帧 + 讲解 + 分类 skill 交给 Claude 视觉模型：选 1–3 帧，生成候选
uv run --with-requirements requirements.lock.txt python scripts/video_intake/classify.py "$V" "$O"
# 4. 上传截图，建批，跳过本机模型整理，把候选写进待整理（只写候选，不入库）
uv run --with-requirements requirements.lock.txt python scripts/video_intake/push.py "$V" "$O" --dry-run
uv run --with-requirements requirements.lock.txt python scripts/video_intake/push.py "$V" "$O"
```

- 第 2、3 步调用 Anthropic Messages API，读取 `ANTHROPIC_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN`，以及可选的 `ANTHROPIC_BASE_URL`。模型默认 `claude-opus-5-5`，可用 `VIDEO_INTAKE_MODEL` 覆盖。
- 选帧先看清晰度，再看美观：`classify.py` 让视觉模型给本段清晰度在中位数以上的帧打分（主体完整、居中、正面朝向，各 0～3 分），再在最高分附近按 1/8 秒细选一轮，把得分最高的一帧作为封面排在第一位，后面最多补 2 张吊牌、标签这类身份证据帧。评分细节见验证报告「用户反馈后的修改」。
- `segment.py --reuse` 会重新解析上一次的模型输出，不再调用模型。`classify.py --only S03 S07` 只重跑指定片段。
- `push.py` 通过 `inventory_mcp.InventoryClient` 连接本 checkout 的 `.inventory.env` 端口，遇到 8765 会直接拒绝。批次和候选的编号由视频内容和片段编号推导得出，重复运行只更新同一批未入库的候选，不会重复建批。 已入库的候选会跳过；重新选帧导致照片变化时，未入库的候选会移到新批次（应用不允许改批次的照片集合）。
- 每段讲解原文和时间戳写进候选备注。讲解没提数量的，每段按精确 1 记，单位跟实物单元一致，混装袋记为 1 袋。讲解里说出的数量按 #5 / #20 的决定写进数量字段：明确的数为「精确」，「大概」之类为「估计」，「几十个」这类说不出数的保持「未知」，备注注明来自讲解。状态只写进备注，身份保持「待确认」。
- `classify.py --taxonomy FILE` 用应用的 taxonomy.json 代替 skill 里的分类表，例如分支落后于 main 时先 `git show origin/main:taxonomy.json > $O/taxonomy.json`。与已有库存可能重复时，备注写「可能已在库存：…」，不合并。
- 讲解里的位置按名称或短编号匹配已有位置，「随身」「在用」匹配到 CARRY，匹配不到就放「未定位」。
- `synth_test_video.py` 用静态照片加 macOS `say` 合成一段带讲解的测试视频，没有真实视频时可以先用它跑通流程。
