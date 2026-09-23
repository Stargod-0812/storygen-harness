# StoryGen：单 Mac 中文竖屏故事视频服务

把中文故事交给本机服务。agent 只通过 HTTP 读取待办、提交分镜、用自己实际可用的内置工具画图、对图片交结构化观察。服务负责配音、字幕、配乐、推拉运镜、Metal／FFmpeg 合成和证据判定。产品是插画静帧视频，不生成角色动作或口型。

agent 不需要原聊天记录。每次从 `GET /next` 恢复工作，不凭记忆重交请求。当前正式听感检查没有合格适配器，`listening=not_run`；合格预览可以交付，正式 `release` 仍被阻止。

## 安装与运行

生产环境是 Mac，使用 Python 3.11、FFmpeg、Swift、Metal 和本机中文字体。首次安装与日常服务管理：

```sh
python3 tools/production_service.py setup
python3 tools/production_service.py start
python3 tools/production_service.py status
python3 -m harness.client --root .storygen-service/runtime GET next
```

代码更新后由操作者检查 `code_current` 并安排 `restart`。本轮工作单只改代码和跑临时目录测试，不启动、重启或写入用户的 `.storygen-service/`。

新故事的请求体：

```json
{"key":"雨夜-v1","kind":"story","story":"完整中文旁白……","seconds":[60,90]}
```

将请求体写入文件，再用 `POST tasks --json /绝对路径/body.json` 提交。客户端读取本机令牌，不要将令牌发到聊天。默认 `observer_mode=agent`、`image_mode=external`、`checks=full`、`goal=preview`。这里的 external 指由当前 agent 提交图片，不是后备收费 API。服务不为 agent 调用 Codex，也不替换它的生图工具；没有真实版本回执时，图片 `model` 保持 `null`。

## 只跟随 GET /next

`answer_request` 一次返回同一个任务、当前已发出且尚未回答的全部 `requests`，保留 `assets.pending` 的顺序。每条请求带自己的 `submit`、`prompt`、`reference_paths`、`how`；旧字段 `request` 与 `requests[0]` 相同。不会夹入别的任务或尚未发出的下一轮。

这一轮全部交完，服务才继续；可以并行处理同一轮里的图片请求。每条仍提交到 `POST /assets/{id}/complete`。提交两条之后，下一次查询只显示剩余的未回答请求。已经接受的回执不能被另一份回答覆盖。

画面铺满到边缘，不要留字幕空带；脸和关键道具放在上部四分之三，字幕叠在下方四分之一。

不要写「底部留给字幕」。图片要满足既有竖屏尺寸和非空白检查，不能直接交回参考图；换图修订也不能交回与当前镜头字节相同的图片。参考图、图片来源回执和生成者自检都不等于质量批准。

`wait` 是下一次查询的睡眠提示，不是任务期限：`voicing` 15 秒、`rendering` 60 秒、`transcribing` 60 秒、`checking` 30 秒；账本没有阶段时 20 秒。服务继续自己的工作，agent 不轮询外部进程。

其它 action 按 `how` 执行：`revise`、`resume`、`reconcile`、`rewrite_story`、`report_failure`、`idle`。`progress` 来自账本。没有按观察次数计的额度，修订最多三次。agent 模式忽略 `max_host_turns`；任务状态与进度以 `revisions_used`、`revision_limit` 显示同一条修订链的计数。

## 实际生产顺序

`Pipeline.run_agent` 是主路径入口：规划与独立合同审计 → 每任务最多四路按镜头配音 → 所有配音完成后用真实时长检查 brief → 人物参考图一轮 → 镜头图一轮 → 组合音轨、字幕与相机计划 → 换像素修订的静帧状态门 → Metal → 实际解码帧与最终音轨检查 → 预览结论。

配音与生图不重叠。时长不合格时，在任何图片请求之前停止；外部已配图的 authored 输入也使用同一句时长错误，在渲染前停止。TTS 的无词边界或音频不足 1000 字节只试一次；连接类错误最多三次，单次流最长 60 秒，外层子进程仍是 300 秒。

换图修订先让 agent 看改过镜头的新静帧并交 `state_facts`。服务按原状态合同重算；失败或看不清时不进 Metal，保存可继续修订的候选及明确原因，没有新视频就返回 `video: null`，不把父片冒充新片。通过静帧门后仍运行成片解码、转写、运镜、画面、状态、人物与响度检查。静帧看不到的字幕遮挡等问题交给成片检查。

只改合同且视频字节不变时，继续复用同一视频的已有媒体证据，不加静帧门、不重渲染。状态观察的复用还必须匹配新成片实际帧哈希，其它证据沿用既有冻结输入和覆盖校验；合同仍只能增加或收紧，不得放宽。

## 判定与交付

做完只看 verdict。`GET /next` 的 `delivered[].verdict` 对应 `manifest.acceptance.status`：`accepted_preview`、`needs_revision`、`incomplete` 或 `released`。任务停在 `REVIEW_REQUIRED` 本身不代表必须重画；只缺听感时可得到 `accepted_preview`，不转为正式发布。

普通导出包含 `video.mp4`、`story.txt`、`storyboard.md`、`manifest.json` 和 `evidence.json`。静帧门阻断的修订没有 `video.mp4`，只有候选、证据、分镜与待修原因。预览和 `Store.release` 共用 `Store.bind_evidence`：要求证据齐全、候选和类型一致、覆盖完整、状态结论从观察重算、状态来源哈希绑定技术检查的实际样本。绑定失败不能显示 `accepted_preview`。绑定正确且只差听感时，manifest 是 `disposition: preview` 和 `release_blockers: ["listening"]`；`release` 仍要求听感通过。

所有不确定的转写都有 `acceptance.notes`，并出现在分镜文档和 `GET /next` 的交付记录中，包含相似度和实际差异。相似度低于 0.85 还保留待修项；不低于 0.85 可接受为预览，但不能说没有差异。同音不重配，不改口播文本。转写不等于听感审核。

运镜通过只表示采样帧的相机变换一致。响度通过只表示成片响度在计量区间内。分镜文档同时列出报告已有的 `method`／`scope`，不能把这些 `passed` 描述成画面或混音的主观质量通过。

## 四层边界与恢复

协议在 `harness/agent.py` 与 `harness/service.py`；SQLite 账本、epoch、CAS、证据和正式发布在 `harness/store.py`；阶段编排在 `harness/pipeline.py`；观察校验和结论在 `judgments.py`、`story_state.py`、`delivery.py` 与共享绑定函数。

SQLite 保持 WAL 和 `synchronous=FULL`，数据库放本机持久盘。进程退出与取消仍按 0.25 秒轮询，心跳写入最多五秒一次，stale 接管阈值仍为 120 秒。Metal 和 ASR 锁继续保留。Swift 编译缓存位于 store 根目录 `cache/metal-render/<key>/metal-render`，键包含 `render.swift` 的 SHA-256 和 `-O`；文件锁与原子提交保证缓存命中不再编译。

未知外部回执只对账，不自动重发。恢复使用已提交的阶段、不可变回执和已选候选；旧 epoch 不得写入。验证实现哈希改变后，旧检查点按既有规则要求重新验证，不自动把旧证据标成新版通过。此服务是可信单 Mac 的执行边界，不能防御同一操作系统用户恶意篡改代码或数据库。

## 开发验证

工作单指定的独立开发环境与命令：

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements-harness.txt
.venv/bin/python -m unittest discover -s tests -q
```

本轮结果、环境限制及第 1–11 项对应文件与测试见 [工程报告](docs/gpt6-harness-20260924.md)。测试只用临时目录；合成图和伪造媒体字节是控制流程夹具，不构成真实画质、声音或 Metal 验收。

## 遗留入口和历史资料

`python -m harness admit`、`batch`、`run` 与 Codex host 仍保留为遗留／诊断入口，不作为当前产品的首次运行方式。只有非 agent 分支保留 `begin_effect`、`reserve_budget`、`host.lock` 和 host-turn 限额；它们不限制当前 agent 的画图或观察。`tools/` 中的旧人工流程不能用自己的 `approved` 字段替代服务判定。

服务接手先看 [Skill](skills/storygen-production/SKILL.md) 和 [接口说明](skills/storygen-production/references/api.md)。[2026-09-23 验收记录](docs/agent-acceptance-20260923.md) 是保留的历史证据，含原有空白字幕带问题，不作为此次改动的质量通过证明。其它历史报告保持原文件，不继承其中的完成声明。
