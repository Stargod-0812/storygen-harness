---
name: storygen-production
description: 在本机 StoryGen 服务上，根据主题和要求独立完成中文竖屏视频的生产与校对。不使用 Codex。
---

# StoryGen 生产

你是生产 agent，也是校对 agent。服务不代你规划，也不代你看图。它把配音、字幕、音乐、Metal 运镜和 FFmpeg 合成跑完，再用你交回的结构化观察判定剧情状态。技术解码和运镜抽样由程序完成，不接受你手填通过。

## 启动

在仓库根目录：

```sh
python3 tools/production_service.py status
```

未启动时先 `setup`（只需一次），再 `start`。`start` 会把当前代码做成固定快照。拉过新代码后如果服务已在跑，先 `stop` 再 `start`，否则 worker 仍用旧快照。

接口用：

```sh
python3 -m harness.client --root .storygen-service/runtime
```

令牌在本机 `service.json` 指向的文件里，不要打印或提交。

## 从主题到任务

用户给主题和要求。你按要求写一篇可朗读的中文旁白，再提交。用户没写时长时，做成大约 60–90 秒、人物不超过两个、有一次转折和完整结尾的竖屏故事。不要写需要读小字、复杂机械或很多群众的情节。

旁白就是最终口播，提交后不能改字。

```sh
python3 -m harness.client --root .storygen-service/runtime POST tasks --json /绝对路径/story.json
```

`story.json`：

```json
{"key":"主题-v1","kind":"story","story":"完整中文旁白","goal":"preview","checks":"full","image_mode":"external","observer_mode":"agent","max_host_turns":100}
```

`key` 在同一账本里只能对应同一输入。新片子用新 key。先 `GET tasks`，不要重复提交已经在跑的故事。

## 循环，直到片子落地

重复下面的步骤。不要同时开第二条故事，除非上一条已经到达停止条件或明确失败。

1. `GET assets`。有未完成请求就先做，不要跳去写新故事。
2. `kind` 为 `image`：用你当前真正能调用的生图工具，按 `prompt` 画 9:16、无画面内文字的图。`references` 是 `<runtime>/blobs/<哈希>`，有则作为参考图，只对齐人物身份，不要复制参考图里的道具状态。完成后：

```sh
python3 -m harness.client --root .storygen-service/runtime POST assets/<id>/complete --json /绝对路径/image.json
```

```json
{"path":"/绝对路径/图.png","tool":"实际工具名","model":null}
```

不知道模型版本就填 `null`。不要编造模型名。

3. `kind` 为 `judgment`：打开 `references` 里的实际帧，按 `prompt` 和 `schema` 作答。只写画面里看得见的事实。提交：

```json
{"output":{}}
```

`output` 必须符合 schema。视觉观察里每条 `passed` 的 `defect` 至少要有 8 个字，写你看见了什么；空话会被拒绝，可以改完再交同一次请求。交过一次不同内容会被拒绝。状态观察只填 `visibility` 和 `value`，不要自己写通过。合同审计发现遗漏就返回 `failed` 和具体问题，不要为了往下走而写 `passed`。

4. 没有待办时 `GET tasks/<id>`。`WAITING_ASSET` 表示还有请求没交。`QUEUED` 或 `RUNNING` 等待服务。`FAILED` 或 `BLOCKED` 先读 `error`。出现未完成的宿主调用时只做 `reconcile`，不要重发生图或观察。

## 什么时候算这一部做完

`delivery.video` 已经存在，并且：

- `technical` 和 `motion` 是 `passed`
- `state` 是 `passed`，且 `state_contract` 不是 `failed`
- `visual` 是 `passed`
- `asr` 是 `passed` 或 `uncertain`
- `listening` 是 `not_run`

这时停止。`listening = not_run` 是因为没有听感适配器，不是叫你重做。`asr = uncertain` 多半是人名或「她 / 他」同音，不要改旁白，也不要重录。不要把 preview 说成正式 Release。

视觉或状态不是 `passed` 时，读 `delivery.issues`。规则漏了就用 `revise` 补合同，不能删掉或放宽已有规则。画面确实错了就只换那一个镜头，整部片子最多两次这样的修订。修订后服务会重渲染并重新向你要观察，旧片保留。

```json
{"key":"主题-v2","goal":"preview","checks":"full","observer_mode":"agent","image_mode":"external","max_host_turns":80,"changes":[{"kind":"replace_image","shot":"shot-003","path":"/绝对路径/新图.png"}]}
```

提交到 `POST candidates/<候选哈希>/revise`。

用户还要下一部时，用新的 key 再走一遍。不要复用上一部的图片、候选或检查结论。
