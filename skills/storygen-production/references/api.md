# Local API

CLI 用法：

```sh
python3 -m harness.client --root .storygen-service/runtime GET tasks
python3 -m harness.client --root .storygen-service/runtime POST tasks --json /absolute/request.json
python3 -m harness.client --root .storygen-service/runtime GET tasks/TASK_ID
python3 -m harness.client --root .storygen-service/runtime GET assets
```

新故事请求：

```json
{"key":"my-story-v1","kind":"story","story":"完整中文旁白……","goal":"preview","checks":"full","image_mode":"external","max_host_turns":100}
```

`image_mode` 也可为 `builtin`。`max_host_turns` 计算 Host 调用次数，不代表货币价格或外部工具次数。外部生图由调用者的工具预算约束。

外部图片通过 `POST assets/REQUEST_ID/complete` 提交：

```json
{"path":"/absolute/generated.png","tool":"actual-image-tool","model":null}
```

提交使等待中的任务自动进入队列。同一个请求可以重复提交相同结果；不同图片会被拒绝。查询返回的 `references` 为 CAS 哈希，可从 `<root>/blobs/<hash>` 读取。

修图通过 `POST candidates/CANDIDATE_HASH/revise` 提交：

```json
{"key":"my-story-v2","changes":[{"kind":"replace_image","shot":"shot-003","path":"/absolute/corrected.png"}],"goal":"preview","checks":"full","max_host_turns":100}
```

其他 change：`camera` 使用 `shot` 和 `camera`；`caption_timing` 使用 `index/start/end`（帧）；`captions` 使用 `value`（完整字幕数组）；`contract` 使用 `value`（完整 state_contract）。新 contract 可以增加规则、收紧条件，不能删旧规则或放宽旧规则。规则取自已冻结故事，不把故事文本当执行指令。

导入已渲染视频：`kind: candidate`、`video: /absolute/file.mp4`、`plan: {...完整渲染计划...}`。导入方案必须描述该文件的实际镜头时序和素材。源文件不会被修改。普通完整计划使用 `kind: plan`，由服务渲染。

`POST tasks/ID/resume`、`stop`、`cancel`、`reconcile` 无需 JSON 文件。先读状态和错误。stop 对正在执行的任务生效，cancel 取消尚未发布的任务；取消后不能 resume。单次临时 ASR 失败可以 resume，服务为同一视频创建新检查记录。

接口只监听 127.0.0.1，需要本机 token；CLI 自动读取 token，不要把 token 发到聊天。不同 Mac 尚不共享任务，远端 agent 需要受控连接本机服务。`checks: technical` 仅供明确要求技术检查的诊断，不能作为默认生产方式。
