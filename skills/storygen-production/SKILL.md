---
name: storygen-production
description: 在本机 StoryGen 服务上，根据主题和要求独立完成中文竖屏故事视频的生产与校对。不使用 Codex。
---

# StoryGen 生产

你负责写故事、画图、看实际画面并如实回答。服务负责配音、字幕、配乐、运镜、合成、解码、运镜核对和响度计量，并根据你交回的观察判定结果。你交的是观察，不是结论：程序不接受你手填「通过」。

在当前这份仓库里工作。不要另外克隆，不要改 `harness/` 源码，不要调用 Codex，不要把 `image_mode` 或 `observer_mode` 改成 `builtin`，不要改检查阈值。遇到你改不了的服务错误，停下来把错误原文告诉用户。

## 启动

```sh
python3 tools/production_service.py status
```

没有运行：首次先 `setup`，再 `start`。`code_current` 为 `false` 时执行 `restart`，否则服务还在跑旧代码。之后所有接口都这样调：

```sh
python3 -m harness.client --root .storygen-service/runtime GET next
```

POST 需要请求体时，把 JSON 写进一个文件，用 `--json /绝对路径/body.json` 传入。令牌由客户端自己读取，不要打印或外发。

## 写故事

用户给主题和要求。没说时长就按 60–90 秒，旁白约 240–350 个汉字。建议两个人物、最多四个；有开场悬念、明确的人物关系、一次转折和完整结尾。不要写要读小字的道具、复杂机械操作或大量群众。旁白就是最终口播，提交后一个字也不能改。

写故事时就要想到画面：可读小字、细小道具和复杂遮藏关系容易超出静帧插画的表达能力。关键小道具采用合理特写、透视和清楚的空间关系，以手指、鞋尖等作为自然比例参照；不能为了可辨性把戒指机械放大到画宽十分之一。用代表性的静止瞬间表现动作，优先冲突、视线、表情与道具关系，避免全员向镜头摆拍。检查运镜起中末、字幕区、源图细节和观察分辨率是否兼容；构图估计不是已经观察到的像素证据。

旁白要像人说出来的话，不要网文 AI 味：禁止堆「冰冷的眼神」「嘴角勾起」「这一切不过是开始」「命运的齿轮」；不要默认走重生复仇、妹妹/未婚夫联手害人那条金标模板，除非用户点名要这个题材。fixtures 里的重生样本只供回归，不是创作范本。

冻结前先做一次合并创作预检，格式见 `docs/creative-preflight.md`。生成 2–3 个具体冲突开头，写明选择理由和在结尾兑现的原文位置；题材是配置，不默认妹妹或未婚夫，也不默认重生复仇。检查时间线、证据来源、角色知情范围、行动因果和结尾兑现。插叙顺序不等于事件发生顺序，前世、假设、引用和当前世界不能混在同一条时钟上。模型疑虑单列为编辑意见，不冒充确定事实。

把 `story` 和 `creative` 放入同一 JSON，先 `POST drafts/check`。只有 `conflicts=[]` 才提交任务；这仅表示所填断言自洽，不证明故事语义已被独立认证。新故事必须带这份预检包；旧 API 调用仍兼容，但会明确记录 `legacy_packet_not_recorded`，不能把它当成已检查。服务在真实配音完成后，按词时间记录冲突、主角主动行动、结果兑现的实际位置，不硬编码“黄金30秒”，也不逐句追加模型打分。

提交：

```json
{"key":"主题-v1-hook-a","kind":"story","story":"完整中文旁白","seconds":[60,90],"creative":{"version":1,"...":"完整结构见 docs/creative-preflight.md"},"experiment":{"topic":"题材","audience":null,"hook_variant":"a","story_version":"v1"}}
```

`POST tasks --json`。字数明显不对会当场被退回，照提示改写后再交。`key` 每部片子唯一；同一个 key 只能对应同一段旁白。

用户要多部片子时，可以一次提交几段故事（每段一个 key），也可以做完一部再交下一部。`GET next` 每次只返回同一任务当前已发出的一轮待办，不混入其它任务；当前轮交齐才继续。

## 唯一的循环

反复执行 `GET next`，照返回的 `action` 完成当前一轮，再问下一步。返回里的 `how` 是这一轮的具体做法。

- `answer_request`：逐条读取 `requests`，每条有自己的 `how`、`submit`、`prompt`、`reference_paths` 和观察所需的 `schema`。`pending_requests` 等于 `requests` 长度；兼容字段 `request` 就是 `requests[0]`，不能只做它再忽略其它请求。这一轮全部交完，服务才继续；可以并行处理同一轮里的图片请求。
  - `requests[].kind` 为 `image`：用你真正能调用的生图工具画一张竖版 9:16 的图，`reference_paths` 里的文件按顺序作为参考图传给工具。画面铺满到边缘，不要留字幕空带；脸和关键道具放在上部四分之三，字幕叠在下方四分之一。不要在提示里写「底部留给字幕」，生图工具会真的留出一条空白带。先自己看一眼，人物、道具和故事状态对了再交。交 `{"path":"/绝对路径.png","tool":"你的真实工具名","model":null}`。没有工具的真实版本回执就填 `null`，不要根据产品名猜版本。不能原样交回参考图，字节相同会被拒绝。
  - `requests[].kind` 为 `judgment`：打开 `reference_paths` 里的每个文件，按 `prompt` 和 `schema` 作答，交 `{"output":{...}}`。
- `wait`：等 `seconds` 秒再问。这是睡眠提示，不是期限。`stage` 来自账本：配音 `voicing` 15 秒、渲染 `rendering` 60 秒、转写 `transcribing` 60 秒、检查 `checking` 30 秒；暂无阶段时 20 秒。每个任务配音最多四路，全部完成且真实时长合格后服务才发图片请求，不自行重叠配音与画图。
- `revise`：片子有具体问题。`shots` 按镜头列出 `must_fix`（去重后的问题）、原始画图提示、当前图片、人物参考图和 `redrawn_before`（之前重画过几次）。把每条 `must_fix` 的修法明确写进新的画图提示。画面铺满到边缘，不要留字幕空带；脸和关键道具放在上部四分之三，字幕叠在下方四分之一。不要写「底部留给字幕」。`redrawn_before` 不为 0 说明同样的问题又出现了，这次要换构图，不要原样重画。只修被点名的地方，所有改动放进一次修订，用新 key 提交到 `submit`。服务最多允许三次修订。原样提交当前镜头图会被拒绝。换像素修订先只检查受影响镜头的新静帧，静帧失败或不确定不进 Metal；之后成片检查仍要完成。其它镜头的状态观察只有实际样本哈希一致且满足复用条件才沿用；其它媒体证据仍受既有冻结输入和覆盖校验约束。
- `resume`、`reconcile`：照 `submit` 发一次，不要自己重发生图或观察。
- `rewrite_story`：实际配音时长不符合要求。先取消这个任务，再写一段长度合适的新故事，用新 key 提交。
- `report_failure`：把 `error` 原文告诉用户，取消任务，继续下一部。
- `idle`：没有待办。`delivered` 里 `verdict` 为 `accepted_preview` 的片子已经做完；`needs_revision` 仍有问题，可能已用完修订次数或没有可自动执行的修法，把 `open_reasons` 原样告诉用户，并同样报告 `notes`。用户还要片子就写下一段故事、用新 key 提交；否则汇报并停止。

只改合同且视频字节不变的修订沿用同一视频的已有媒体证据，不进静帧门、不重新渲染；状态按新合同复核。换图静帧门阻断时 `video` 是 `null`，没有新视频，不能把上一版视频当本次结果。

服务的回答出错时（HTTP 409），错误信息会说明哪里不合格。按提示改正后，重新提交同一个请求。已经被收下的请求不能改成别的内容；如果 409 说某个请求「已经收下」，那一步就已完成，不用再交，直接 `GET next`。

中途你的上下文可能被压缩，记不清做到哪了。这时不要凭记忆重交任何请求，也不要换 key 重新提交修订：调用 `GET next`，看返回里的 `progress`，它来自服务的账本，列出每部片子处在哪一步、这一轮还剩几个请求。修订 key 已被占用时，说明那次修订已经提交成功，继续 `GET next` 即可。

## 来源、租约与断连恢复

单一执行者继续使用原来的 local 路径，并如实记录“提交来源统一，执行者身份未验证”。不能通过换昵称、换 reviewer 字段或注册多个凭证，把同一次推理包装成独立审核。

有真实 draw / review 执行者时，使用已有注册与派发机制，示例见 `docs/worker-review-recovery.md`。主控只做规划与任务控制；工人用自己的身份目录调用 `harness.worker_client next`，看本次领取的附件，再用 `complete --id ... --generation ... --json ...` 直接提交，主控不统一代交。事实冲突交给非参与者的注册 review 凭证；没有合适执行者就保留待复核，不自行换身份消除冲突。

服务能验证凭证、固定角色、派发代数、输入与回执关联，不能证明背后的模型、人员或进程确实独立。最终来源说明区分作品控制者、图片提交者和观察提交者，执行者仍标 `not_attested`。

Connection refused 或提交响应丢失后，不重发生图。先保存错误时间和阶段、检查服务状态；恢复后用 `GET assets/<request_id>` 或 `worker_client receipt` 只读核对，再遵守 GET next。received 表示已入账；pending 不是重新付费生成的许可。图片 reconcile_only 只能查原工具结果、提交原结果；结果不明就保持待对账。观察过期先 GET next 续领，旧代数不能覆盖新派发。worker_client 提交前先查回执，再按尝试保存不可覆盖 outbox。仅当 HTTP 409 后核实服务仍 pending，才允许纠正内容并新增尝试；断连、500 或对账失败仍按结果未知处理。received 不能换内容，旧版没有拒绝记录的 outbox 也不能直接覆盖。

换图修订除 path 外记录 `current_description`（最终构图意图，短中文：地点/冲突/视线/道具）、`generation_prompt`（实际送给工具的完整提示）和 `intent`（本次变化）。服务将其绑定新图片哈希；旧请求缺少字段时不事后编造。

实验字段仅用 topic、audience、hook_variant、story_version、cover、title、human_revision_count，不知道就 null。人改次数不等于修订任务数。平台未连接时数据保持 null，不用吸引力评分代替留存或收入。同正文不同开头必须在冻结前建立独立 story_version / key，重新形成配音、时间线、字幕和候选证据，不能换掉已验收视频前几秒后沿用旧验收。

## 规划怎么写

`story_plan` 请求要你把旁白拆成镜头：

- 每个镜头 25–60 个字，`shots[].text` 按顺序拼起来必须等于旁白，只允许标点和空格不同。
- `characters`：每个人物一个小写英文 id，外貌写死，包括年龄、脸、发型、体型、衣服颜色。之后每张图都用它的参考图。
- `shots[].characters`：这一镜里看得见谁。
- `style`：全片统一的短中文画风，例如「竖版叙事插画，雨夜冷光」。禁止「电影感」「油画质感」等空套话；不要写实照片。
- `visual_prompt` / `expectation`：短中文即可，写清地点、冲突、视线、道具；不要英文电影感长句，也不要为了凑字数灌形容词。
- `camera`：`zoom` 两个数在 1.0–1.3 之间，`focus` 两个数在 0.2–0.8 之间，对准主体。
- `facts` 和 `constraints`：只写观众必须看见、会影响故事的状态，比如伞开着还是合着、围巾在谁身上、某人是否已经出场。取值用短的 snake_case 英文，比如 `open`/`closed`、`on_sister`/`on_brother`。只关心某人某物出不出现的，事实只写一个取值（比如 `shown`），出不出现由每条规则的 `presence` 表达，不要用 `present`/`absent` 作取值。粗粒度因果事实用 `coarse`，不能偷偷夹入宝石切面等细节要求。需要一致的关键美术设计放进 `design_attributes`：`required` 必须有必要性理由、专门 fact、镜头范围及合适 precision；只是风格建议则写 `art_direction`，不得把必要检查删掉来换通过。需要细节时采用自然尺寸下合理景别，`fine` 检查会直接提供原尺寸帧；像素本来不足仍保留不确定。每条 `anchor` 必须原样引用旁白里的一段。
- 每个镜头都要对每个事实写一条规则。该状态在这一镜必须成立就写 `required`；只是不能画错就写 `optional`；「不该提前出现」的人或物写 `absent`；这一镜确实无所谓，就写 `optional` 并允许全部取值，这种规则不会产生观察。转折之前的镜头尤其要写清：人没出场、门还关着、灯还亮着。

审计请求（`audit`）要列出全部漏洞，不要只写第一处。规划阶段审计不通过时，服务会在画图之前再发一次 `story_plan` 请求，`prompt` 以 “The audit below” 开头并附上审计意见：交回完整的新规划，可以重新切分镜头、改画面提示和规则，旁白一个字也不能变。这一步最多两次。修订任务里审计不通过时发的是 `contract_fix`：交回完整的修正合同，旧规则只能保留或收紧，不能删除或放宽。

## 看图怎么答

- 只写画面里看得见的东西，不按故事去猜。看不清就写 `unclear` 或 `uncertain`。
- 状态观察：`visibility` 为 `visible` 时，`value` 必须是给定词表里的一个，并写 `bbox`，即该帧里的 `[左, 上, 右, 下]`，用 0–1 的比例；不可见时 `value` 写 `""`。对象可定位但状态不清：`unclear / object_state_unreadable` 并给对象 bbox。相关区域完整可见且没有该对象：`absent / region_clear_empty` 并给区域 bbox。关键区域被具体遮挡：`unclear / region_occluded` 并说明遮挡物，不对任意遮挡臆测隐藏对象。相关位置确定在画外：`absent / out_of_frame`、bbox `[]`，这仅表示本帧不可见，不表示故事世界中不存在。不能确定位置：`unclear / unresolved`。能定位且状态可辨：`visible / object_state_visible`。斜线后值填 `visibility_basis`，absent/unclear 的 value 必须为空。如实写就好：「可选」允许物体省略；物体在但状态不清仍按实际报告，由程序判定，不能自行填通过。
- 坐标都相对于那一帧自己，不是相对于整张联系表。
- 原尺寸批量观察按 prompt 中 attachment map 读取共享全帧、裁切和相邻镜头。每个目标仍单独真实观察；相似帧、字幕变化或另一候选版本不能共用通过结果。缺项、重复 ID、哈希、策略或来源不合条件时不会复用。
- 画面观察：每个编号一条。`defect` 里一定写你实际看到了什么，通过也要写。有问题标 `failed`，并写清怎么修、修哪一类。
- 人物一致性：对照顶行的参考图。脸、年龄、发型、体型或衣服不同，就是 `different`。
- 合同审计：发现漏掉的关键状态就写 `failed` 和具体问题，不要为了往下走写 `passed`。

## 交付给用户

优先交付 `entrypoint` 指向的 `START_HERE.html`；入口包含当前视频、时长、候选与视频哈希、验收范围、open_reasons、notes、release_blockers。`lineage.json` 保留冻结计划、旁白、原始提示、图片及修订证据；最终分镜不把已废弃要求当作当前构图。ASR 疑点可点击真实字幕时间区间播放并填写人工记录；该记录不是自动听感通过，也不能改变正式 Release。

每部片子告诉用户：`video` 的本地路径（为 `null` 时明确没有新视频）、`storyboard.md`（故事正文和分镜）、`verdict`、`open_reasons` 与 `notes`，以及实际使用的生图工具名。

做完只看 verdict。它对应 `manifest.acceptance.status`，不要根据任务 `state` 自行判完成。只缺听感时任务仍是 `REVIEW_REQUIRED`，同时可以有 `accepted_preview`；其它错误也可能是 `REVIEW_REQUIRED`，必须读具体 verdict。没有按观察次数计的额度，修订最多三次。agent 模式忽略 `max_host_turns`；`revisions_used` 与 `revision_limit: 3` 才是这条修订链的计数。`max_repairs` 是遗留路线内部设置，不是 agent 额度。

`accepted_preview` 表示证据绑定成立且达到当前预览规则，不表示完整听感或观影验收。人物暂时不可比较等保留意见也在 `notes`，不要概括成所有单项无条件通过。`listening` 默认 `not_run`（未配置适配器）：这不是失败，也不要据此重做，更不能说成正式 Release。绑定正确且只缺听感时，manifest 的 `release_blockers` 是 `["listening"]`。任务 spec 显式配置 `listening_adapter`（CommandAdapter：id/version/argv）时，服务会对成片混音跑该命令；fixture/loudness 桥只供测试，不能冒充真人听感。

转写差异在 notes 里，同音不重配，不能说成没有差异。相似度不低于 0.85 的差异也会列出具体 edit；低于 0.85 另有待修原因。不要自动改正文或重新配音。ASR 不等于听感审核。

运镜通过只表示采样帧的相机变换一致。响度通过只表示成片响度在计量区间内。分镜文档列出已有 method／scope，不把这两项说成画面好或混音好。

工程校验补充：required design 对应镜头约束必须 presence=required，不能用 optional 加全部允许值跳过观察。创作时间线在同一 world 内沿完整先后路径检查，未定时间的中间事件不能遮住前后矛盾；跨 world 不直接比较数字时间。
