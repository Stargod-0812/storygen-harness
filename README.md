# StoryGen Harness

## 独立生产服务与 Agent 入口

新增单 Mac 服务：独立 Python 环境、固定代码快照、SQLite 队列、隔离 worker、外部图片请求、候选修订与绑定证据的预览导出。其他 agent 使用 [storygen-production Skill](skills/storygen-production/SKILL.md) 接手，无需原聊天记录。

```sh
python3 tools/production_service.py setup
python3 tools/production_service.py start
python3 -m harness.client --root .storygen-service/runtime GET tasks
```

部署与限制见 [服务说明](docs/production-service.md)。默认交付为 preview；视觉和叙事检查未校准，自动听感检查尚未准入，不能宣称无人值守正式发布。旧命令行仍可诊断已有账本，批量生产建议通过服务提交。


此前复审修复及 98 项测试结果见 [修复记录](docs/state-loop-fixes.md)。ASR 临时失败后的显式恢复只重试本地 ASR，保留旧证据并复用原渲染。

剧情状态与恢复补丁见 [修改说明](docs/state-patch.md) 和 [Codex 执行清单](docs/CODEX-STATE-PATCH.md)。该补丁阶段的回归与旧包历史媒体验收分别报告。独立服务阶段的真实生产验证另见服务验收记录。

本机中文竖屏故事视频流水线。输入故事正文，调用 Codex 内置生图、Edge Yunxi 配音、Metal 运镜与 FFmpeg 合成，保存候选视频、独立转写和逐帧 AI 观察。

状态区分生成完成与质量放行。当前视觉裁判处于未校准观察模式；音频听感与细小钟针的专项动态观察尚无已验证适配器，因此候选会停在 `REVIEW_REQUIRED`，不能把它宣称为全无人值守成品质检完成。

## 运行

在本目录使用 Python 3.11、FFmpeg、Swift 和已登录的 Codex 桌面应用。字体引用本机 `/System/Library/Fonts/STHeiti Medium.ttc`。内置生图采用宿主实际可用能力；工具未返回可核实的具体模型版本时，不宣称强制选中了 image2.5。

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements-harness.txt
.venv/bin/python -m harness doctor
.venv/bin/python -m harness admit story.txt --key my-story-v1 --max-host-turns 100
.venv/bin/python -m harness batch --workers 2
.venv/bin/python -m harness status
```

`STORYGEN_CODEX` 可显式指定宿主二进制。默认使用桌面应用自带版本；已验证旧 npm CLI 0.144.3 的 App Server 会被当前模型拒绝，新应用自带 0.155.0-alpha.9.2 可用。没有 API 生图后备路线。

生图和 AI 观察会使用已登录宿主的额度。`max-host-turns` 是单任务宿主请求次数上限，不是美元费用上限，也不能强制一个模型 turn 内仅有一次图像工具调用。收到多个原生图片回执时拒收；无回执的请求保留未知，禁止盲重发。

## 状态与恢复

```sh
.venv/bin/python -m harness run JOB_ID
.venv/bin/python -m harness cancel JOB_ID
.venv/bin/python -m harness reconcile JOB_ID
.venv/bin/python -m harness resume JOB_ID
.venv/bin/python -m harness inspect-release JOB_ID
```

`reconcile` 只接受该 effect 对应 attempt 中真实完成的 App Server 事件。缺少完整回执仍保持未知，不把本地文件缺失解释为远端没有执行。活跃 worker 不允许被直接接管；心跳过期后恢复会递增 fencing epoch。恢复复用校验过的已完成阶段，旧结果不覆盖。

SQLite 使用 WAL 与 FULL synchronous。CAS 按 SHA-256 存储产物，导入采用独立临时文件、fsync 和排他链接，命中缓存也重新校验文件。不同任务、尝试、候选和发布都有独立身份。每个 worker 的命令运行在独立进程组，超时或取消会终止进程；Metal/ASR 有跨进程资源锁。

这是一台可信 Mac 上的控制服务和 worker，不是抵御同一 OS 用户恶意修改数据库的安全沙箱。不要把数据库放在网络共享目录。

## 质量与返修

渲染计划显式指定帧范围、逐镜 zoom/focus、钟针和字幕。未知字段、字幕越界、文本丢失或镜头空洞会失败。技术检查完整解码音视频，并观察每个镜头首／中／末帧和每一页字幕。

ASR 使用本地 MLX Whisper 读取实际最终混音，不以故事作为识别提示；保留数字、小数、负号和否定词。人名同音、转写差异归为不确定，禁止据此自动改正文或重念。转写不等于听感验收，帧图不等于动态观影。

先按冻结的剧情状态约束观察实际相机裁切后的素材；原尺寸确认的状态冲突按素材/属性归并，自动编辑必要图并只替换冲突 ShotUse。每作品最多两次，确定无改善时提前停止。先保护生成与复核额度，目标未消除、无关状态退步或独立保全检查不通过就拒绝候选。所有预检完成后才全片合成，再检查实际解码帧；最终媒体特有的问题继续异常，不盲目再生图。时钟语义、字幕时间修改需明确动作，支持：

```sh
.venv/bin/python -m harness repair CANDIDATE_HASH action.json --key repair-v1
```

动作 `kind` 允许 `replace_image`、`camera`、`caption_timing`；禁止修改质量政策、正文或降低阈值。新任务保存基线和失效范围。生成图片的落库本身不会产生 approved 状态。

新政策正式 Release 必须同时具有技术、ASR、视觉、动态、听感和剧情状态六类当前候选证据。剧情状态预检不能替代实际成片检查；原五类门槛没有降低。不能以手工编辑布尔字段模拟生产观察。目前运动核对通过独立 Pillow 变换与实际 Metal 解码帧比较；它不代表完整观影，含动态钟针的片段仍记 uncertain。听感尚缺可靠适配器，故不能完成自动 Release。

## 验证与旧项目

```sh
.venv/bin/python -m unittest discover -s tests -v
```

测试覆盖并发预算、未知效果、幂等、租约、取消、文件损坏、错绑证据、覆盖不足、数值语义、宿主通知乱序及返修回归。测试 fixture 不是媒体质量标签。

旧工程保留在 `tools/`，原片保留在 `productions/seventh-stop/`。Harness 从旧片导入时快照所有依赖，不修改原图、旁白或正式成片。Pro 评审采纳情况见 [独立评审](docs/pro-review-assessment.md)。

## 上传包的历史媒体验收

历史报告位于 `docs/acceptance.md`，其中记载原生生图回执、两部新短片、全长重渲染、独立 ASR 和 AI 观察的运行情况。该阶段仅对附件媒体进行完整解码、哈希和指定帧核查；历史报告不作为后续候选的通过结果。实时音频接口要求 API key；本地 Gemma 3n 试验遇到 GPU 超时及空回答，未获能力准入。没有自动降级到收费 API。

`tools/` 属于保留的旧人工流程，其 approved/passed 字段不进入 Harness 发布决策。新生产通过本机服务提交；`python -m harness` 保留为底层诊断入口。
