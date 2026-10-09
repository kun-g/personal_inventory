# 展示图写入

先读 [内核约定](../AGENTS.md)。AddCandidate、SelectShowcase、RetryShowcase 经 apply；实拍/参考图/AI 生成的来源检查、用户明确确认要求和选择版本保持不变。

只读展示 projection 暂由 Context 注入现有实现，照片处理线程与抠图算法仍在原模块。验证：`test_showcase.py`、`test_photo_origins.py`、`test_pipeline_boundaries.py`。
