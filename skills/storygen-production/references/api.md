# Local API

CLI 用法：

```sh
python3 -m harness.client --root .storygen-service/runtime GET next
python3 -m harness.client --root .storygen-service/runtime POST tasks --json /absolute/request.json
python3 -m harness.client --root .storygen-service/runtime GET tasks
python3 -m harness.client --root .storygen-service/runtime GET tasks/TASK_ID
python3 -m harness.client --root .storygen-service/runtime GET assets
```

`GET next` 是 agent 的主入口，返回一个 `action` 和具体做法 `how`。`answer_request` 包含同任务当前轮全部未回执的 `requests`，`pending_requests` 等于其长度；兼容字段 `request` 等于 `requests[0]`。每条分别按自己的 `submit` 提交，当前轮全齐才重入队。其余接口用于查看细节。

新故事：

```json
{"key":"my-story-v1","kind":"story","story":"完整中文旁白……","seconds":[60,90]}
```

默认 `goal: preview`、`checks: full`、`image_mode: external`、`observer_mode: agent`、`seconds: [60, 90]`。提交时按字数估算时长，明显不符会返回 409；规划后按真实配音时长再核一次，不符则任务失败并提示重写。agent 模式忽略 `max_host_turns`，不显示 host-turn 消耗；`revisions_used` 和 `revision_limit: 3` 表示同一条修订链的次数。

`wait` 携带账本阶段 `stage` 和睡眠建议 `seconds`：voicing 15、rendering 60、transcribing 60、checking 30；无阶段时 20。

`GET assets` 按提交顺序列出等你完成的请求。`kind` 为 `image` 或 `judgment`；`reference_paths` 是可以直接打开的文件。

图片用 `POST assets/REQUEST_ID/complete`：

```json
{"path":"/absolute/generated.png","tool":"actual-image-tool","model":null}
```

图片必须是竖版（宽高比 0.52–0.60），短边至少 512 像素，不能是空白图，也不能与该请求任何参考图的字节相同。

规划、合同审计和各类观察用同一个地址，正文换成：

```json
{"output":{"status":"failed","issues":["具体遗漏"]}}
```

`output` 要对上请求里的 `schema`，并通过 `validator` 对应的检查：规划要逐字对上旁白、镜头参数在范围内、人物和事实写法合规；状态观察的值必须在词表内，看得见时要有坐标；画面和人物观察要覆盖每个编号，并写明看到了什么。校验失败返回 409，这个请求保持待办，可以改正后再交；已经收下的不同内容会被拒绝。一轮请求全部交齐后任务才重新排队。

修订用 `POST candidates/CANDIDATE_HASH/revise`：

```json
{"key":"my-story-v1-r1","changes":[{"kind":"replace_image","shot":"shot-003","path":"/absolute/corrected.png"}]}
```

其他 change：`camera` 使用 `shot` 和 `camera`；`caption_timing` 使用 `index/start/end`（帧）；`captions` 使用 `value`（完整字幕数组）；`contract` 使用 `value`（完整 state_contract）。新 contract 可以增加规则、收紧条件，不能删旧规则或放宽旧规则。同一部片子最多三次修订，由服务强制。`replace_image` 与当前镜头图字节相同会被拒绝；换像素先检查相关镜头静帧，失败则 `needs_revision` 且不渲染。只改合同、视频不变时复用媒体证据，不加静帧门。

`POST tasks/ID/resume`、`stop`、`cancel`、`reconcile` 无需 JSON 文件。取消后不能 resume。

普通导出目录里有 `video.mp4`、`manifest.json`（含 `acceptance`、`binding`、`release_blockers`）、`evidence.json`、`story.txt`、`storyboard.md`。静帧门阻断时没有 `video.mp4`，接口 `video: null`。

做完只看 verdict。`delivered[].notes` 包括转写差异，不能只看 `open_reasons`。预览与 release 共用证据绑定；只缺听感时 `release_blockers: ["listening"]`、`disposition: preview`，不能正式发布。

接口只监听 127.0.0.1，需要本机 token；CLI 自动读取 token，不要把 token 发到聊天。`checks: technical` 仅供明确要求技术检查的诊断，不能作为默认生产方式。`image_mode` / `observer_mode` 的 `builtin` 依赖 Codex，新生产不要使用。
