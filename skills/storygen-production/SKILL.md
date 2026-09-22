---
name: storygen-production
description: 用本机 StoryGen 服务将中文故事生产为配音、插画和字幕视频，接手已有任务或提交外部生图结果。
---

# StoryGen Production

从项目根目录调用服务。默认服务账本位于 `.storygen-service/runtime`。运行环境、任务状态、候选和检查记录均由服务保存，接手任务无需原聊天记录。

先执行 `python3 tools/production_service.py status`。若未启动，使用 `start`；首次安装使用 `setup`。首次部署需要 Mac、Python 3.11、uv、FFmpeg、Swift、可用的 Codex 登录态；规划和视觉检查目前仍使用 Codex Host。图片可以由外部 agent 的工具提供。具体请求见 [接口示例](references/api.md)。

通过 `python3 -m harness.client --root .storygen-service/runtime` 调用接口。提交故事使用 `POST tasks`，固定请求 key，默认 `goal: preview`、`checks: full`。已有任务先读 `GET tasks` 或 `GET tasks/<id>`，沿用其 ID。用户没有提供故事时，先写符合用户主题的短故事再提交。

如果 `image_mode: external`，读取 `GET assets`。用当前可用且已获授权的生图工具执行请求中的 prompt，参考图通过账本的 `blobs/<hash>` 获取。生成成功后提交真实工具名、可证实的模型标识（未知则 null）和本地图片路径。仅看到图片请求不能说明已生成；提交图片也不等于质量验收通过。

任务进入 `REVIEW_REQUIRED` 后读取 `delivery.issues` 和 evidence.json。按证据处理：规则遗漏补充 contract；清晰可见的图像错误修改对应镜头；ASR 暂时不可用可 resume 重试；能力缺失说明限制。使用 `POST candidates/<hash>/revise` 提交修改，保留原候选。服务会重跑检查并导出新版本。默认每个任务最多两轮自动状态修图；外部图片路线在待交图处等待。手动修订每次都有单独预算，应遵循用户的总预算。

用户要看效果时，给出 `delivery.video` 的可播放链接和关键问题。`preview` 可以有未解决问题；只有服务产生 `release` 才能称为正式验收通过。当前自动听感检查尚不可用，ASR 和音量检测不能替代听感。遇到未确认的外部调用，读取任务错误并使用 reconcile；不要重复生图来掩盖未知结果。
