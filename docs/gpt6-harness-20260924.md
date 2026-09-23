# StoryGen Harness 工程修改报告（2026-09-24）

## 1. 架构

本轮基于上传目录工作，不依赖历史评审的完成声明。范围以 `GPT6-WORK-ORDER.md` 为准；没有引入框架、迁移账本或改变公开 HTTP 路径。

agent 主入口是 `harness/pipeline.py::Pipeline.run_agent`。正常新故事在一个函数内可依次读到：`plan_story` 规划与独立合同审计 → `voice_track` 按镜头并行配音并用真实时长卡 brief → `draw_images` 分别发人物参考与镜头图轮次 → `assemble_plan` 组合音频、字幕、运镜计划 → `revision_state_gate`（仅有相关像素修改的修订）→ `candidate_media`／`render_stage` 的 Metal → `technical_review` 的实际解码 → `transcript_review` 的转写 → `decoded_reviews` 的运镜、响度、画面、状态、人物检查 → `complete_candidate` 保留正式发布检查 → `delivery.export` 计算并返回真实预览 verdict。`listening.unavailable` 仍只记录 not_run。

已经冻结的导入或修订计划恢复其素材与音轨，不重复配音或生图。`assemble_authored` 也共用并行配音和渲染前时长门。`freeze_plan`、working-plan／candidate-selection 和 `evaluate_agent` 继续使用既有不可变选择与实现哈希；恢复时已完成的阶段和观察不重交。只改合同、视频未变时沿用 `carry_media_evidence`；换图检查失败的候选没有视频，后续修订不得把父视频填成新产物。

| 层 | 真实位置与边界 |
| --- | --- |
| 协议 | `harness/agent.py` 的 `next_action`／`_next_action`／`progress` 与 `harness/service.py` 的 `Production`、`serve`。待办、等待阶段、修订计数、交付 notes 均由账本派生，不依赖 agent 上轮聊天。 |
| 账本 | `harness/store.py::Store`：epoch、CAS、阶段结果、效果回执、候选、证据、选择和正式 release。阶段沿用 `events`，未改 schema。`set_phase` 写入必须通过 fencing。 |
| 编排 | `harness/pipeline.py::Pipeline.run_agent` 及同文件阶段函数；媒体、配音细节仍在 `media.py`／`speech.py`。旧 `prepare`／`evaluate` 与 `builtin_call` 留给非 agent，agent 主路径不调用额度／效果／host 锁。 |
| 判定 | `harness/judgments.py` 校验结构化观察与合同，`harness/story_state.py` 从事实计算状态，`harness/delivery.py` 给出预览结论；`Store.bind_evidence` 同时服务预览与 `Store.release`。模型不拥有结论写权限。 |

`README.md` 现在只以 agent 服务作为当前产品。`harness admit` 和旧 host 入口在末尾明确标为遗留。README、Skill、`GET /next` 的画图／返修 how、镜头图提示统一保留：

> 画面铺满到边缘，不要留字幕空带；脸和关键道具放在上部四分之三，字幕叠在下方四分之一。

原英文镜头图约束也保留。`docs/agent-acceptance-20260923.md` 与原包逐字节相同。新增回归 `SharedInstructionTests.test_frame_guidance_and_completion_rule_match_every_public_surface` 检查这些入口及“做完只看 verdict”。

## 2. 行为变更表

表内短文件名都位于 `harness/`。新增测试统一位于 `tests/test_work_order_20260924.py`，共 47 项；同格连续短测试名沿用前面的类名。

| 编号 | 文件与函数 | 旧行为 | 新行为 | 测试名 |
| --- | --- | --- | --- | --- |
| 1 | `harness/agent.py::_next_action`；`assets.pending`／`assets._commit`（沿用） | 只返回 `pending[0]`，每张图都要再读待办。 | 返回第一个 pending 所属 job 当前轮的全部 `requests`；次序不变，`request == requests[0]`，数量为实际未回答数。每项仍走原 POST，整轮交齐才入队；不预取下一轮。 | `ProtocolLedgerTests.test_01_entire_round_one_job_partial_receipts_and_requeue` |
| 2 | `store.Store.set_phase`／`phase`；`pipeline.Pipeline.phase`；`agent._next_action`／`progress`；`service.Production.status` | 运行中固定提示等 20 秒。 | 复用 events 写 fenced 阶段，四个允许值映射 15／60／60／30 秒；无阶段 20 秒。没有新增表、列或外部进程轮询。 | `ProtocolLedgerTests.test_02_wait_is_derived_from_latest_fenced_phase` |
| 3 | `pipeline.Pipeline.tick`；`Store.heartbeat`／`check`（沿用） | 0.25 秒的进程轮询每次都写 FULL 事务心跳。 | 用共享线程锁与单调时钟把心跳写入限为至少间隔 5 秒；间隔内仍只读检查取消及 epoch。FULL、0.25 秒轮询、120 秒 stale 均不变。 | `ProtocolLedgerTests.test_03_heartbeat_writes_at_most_every_five_seconds_and_keeps_full`；`test_03_heartbeat_shared_by_threads_and_cancellation_not_throttled` |
| 4 | `media.metal_binary`／`render`；`Pipeline.render_stage` | 每个渲染目录重新编译 Swift。 | 缓存键包含 `render.swift` SHA-256 与 `-O`；落在 store 的 `cache/metal-render/<key>/metal-render`。加文件锁、源码快照、临时输出、fsync 和原子替换，避免并发编译或半成品命中。渲染与复用 `-c:v copy` 不变。 | `MetalCacheTests.test_04_same_source_hits_and_byte_change_misses`；`test_04_parallel_cache_creation_compiles_once`；`test_04_failed_compilation_never_publishes_partial_binary`；`test_04_two_render_directories_share_compilation_and_keep_video_copy` |
| 5 | `Pipeline.voice_shot`／`voice_track`／`check_voice_duration`／`plan_story`／`assemble_authored`／`run_agent`；`speech.synthesize` | 逐镜头串行；authored 无渲染前 brief 时长门；确定性 TTS 故障重复试。 | 每任务至多四路独立目录配音，全部完成后按原帧数公式卡 brief，再请求任何图。authored 共用同一句时长错误。无词边界或音频少于 1000 字节仅一次；连接及超时类错误最多三次，单流 60 秒、外层 300 秒。 | `VoiceConcurrencyTests.test_05_three_isolated_voices_overlap_and_keep_outer_timeout`；`test_05_no_more_than_four_voices_and_duration_checked_after_all`；`AgentPathTests.test_05_all_voices_finish_before_any_image_request`／`test_05_overlong_voice_never_requests_images`／`test_05_authored_uses_same_duration_gate_before_render`；`SpeechDeadlineTests` 的五项测试 |
| 6 | `assets.complete`；`service.Production.revise` | 尺寸和非空白检查已有，仍可交回参考图或原镜头同字节图。 | 保持 `judgments.check_image` 原阈值；哈希命中任一 reference 时拒绝图像回执，替换图命中当前镜头时拒绝创建修订。错误分别指明参考图、修订没有换图。新合格竖图可交付。 | `ProtocolLedgerTests.test_06_reference_bytes_rejected_before_receipt_and_new_portrait_accepted`／`test_06_solid_color_and_existing_resolution_limits_still_rejected`；`AgentPathTests.test_06_identical_replacement_refused_without_child` |
| 7 | `Pipeline.revision_state_gate`／`run_agent`／`carry_media_evidence`／`unchanged_shot_evidence`；`story_state.for_shots`；`delivery.preflight_acceptance`／`export`；`Production.revise` | 换图先渲染整片，之后才发现新图状态错误；默认父候选总有视频。 | 换图、运镜、字幕像素变更先对改过镜头的静帧提出 `state_facts`，沿用事实 schema 和状态重算。失败或不确定不进 Metal，保存无视频候选，返回 REVIEW_REQUIRED／needs_revision。静帧通过后保留全部解码检查。已阻断候选可继续修复，不冒用父片；仅改合同且已有同字节视频不插静帧门。 | `AgentPathTests.test_07_failed_replacement_still_stops_metal_and_preserves_parent`／`test_07_passed_still_then_metal_and_decoded_observations`／`test_07_contract_only_carries_same_video_without_static_gate`／`test_07_camera_and_caption_pixel_edits_get_scoped_static_gate`／`test_07_failed_static_can_be_fixed_without_losing_parent_or_inventing_video`／`test_07_pending_still_survives_resume_without_render_or_duplicate_requests` |
| 8 | `Store.bind_evidence`／`release`；`delivery.export`；`inspection.inspect_states` | 严格绑定主要在 release 内；真实预览未共用完整绑定。 | 抽出同一个证据齐全、owner／subject／kind、状态重算、样本哈希、覆盖检查函数，预览也调用。绑定失败不得 accepted_preview；只缺听感时 disposition 仍 preview、blockers 为 listening，release 继续 Conflict。复用状态观察额外要求与新解码样本哈希完全相同。 | `BoundPreviewTests.test_08_bound_preview_only_listening_blocks_release`／`test_08_preview_and_release_reject_same_sample_hash_error`／`test_08_preview_recomputes_state_instead_of_accepting_written_pass`／`test_08_preview_rejects_missing_visual_coverage`／`test_08_preview_rejects_missing_required_evidence`／`test_08_preview_and_release_share_subject_validation`／`test_08_preview_rejects_incomplete_motion_coverage`／`test_08_changed_decoded_bytes_cannot_reuse_old_state` |
| 9 | `delivery.acceptance`／`storyboard`／`ASR_FLOOR`；`agent._next_action` | 高于 0.85 的 uncertain 差异可能不出现在用户可见待办中。 | 所有 uncertain 写 notes，含 similarity 与最多六处实际 edit，送入 storyboard 与 delivered／revise。低于 0.85 另保留 report_harness_problem；高于门槛可 accepted_preview，但差异不隐藏。错误报告若无任何 edit，标 incomplete，不捏造例子。 | `BoundPreviewTests.test_09_high_similarity_asr_notes_reach_storyboard_and_get_next`／`test_09_low_similarity_asr_has_both_note_and_reason`／`test_09_uncertain_without_edits_is_incomplete_not_silently_accepted` |
| 10 | `delivery.export`／`storyboard`／`MOTION_SCOPE`／`AUDIO_SCOPE`；Skill、README | storyboard 只列 status，易把变换比对和计量理解成主观质量通过。 | motion／audio passed 时打印明确范围；有 method、scope 就逐一保留原文，两者同时出现也不漏。固定说明为“运镜通过只表示采样帧的相机变换一致”“响度通过只表示成片响度在计量区间内”。不改算法和阈值。 | `BoundPreviewTests.test_10_storyboard_scopes_with_original_method_and_scope`／`test_10_storyboard_scope_fallback_without_model_claims` |
| 11 | `Production.submit`／`status`；`Pipeline.builtin_call`／`evaluate_agent`／`run_agent`／`retained`；`agent.progress`／`_next_action` | agent 实际不计 host turn，却仍可能校验额度、写零预留和显示 host 消耗。 | agent 不实例化 Host、不准入 max_host_turns、不走 effects、reserve_budget 或 host.lock；只展示与 lineage 相同的 revisions_used／revision_limit=3。非 agent 的效果和额度协议保留。 | `ProtocolLedgerTests.test_11_host_turn_admission_ignored_only_for_agent`；`AgentPathTests.test_11_agent_never_enters_effects_budget_or_host_lock`／`test_11_retained_status_progress_and_delivery_agree_with_lineage`；`test_agent_asr_resume_keeps_media_and_does_not_reissue_observations` |

第 7 项还补了新边界的回归：静帧失败候选的 artifacts 没有 video，`carry_media_evidence`／`unchanged_shot_evidence` 不能继续以必有 video 的旧假设读取；`Production.revise` 在这种情况下创建带冻结素材的计划修订，成功后才有新视频。目标是保留父版本并允许继续修复，不增加自动修订额度。

新增第 8 项绑定没有把“观察不通过”和“证据伪装”混为一谈。合法的 failed／uncertain 可以展示在预览中；候选、类型、样本或覆盖错绑则不能得到 accepted_preview。静帧阻断产物走显式 pre_render_revision 导出，只带静帧检查和缺项，不伪造最终媒体验收。

## 3. 明确未做的事项

下面逐条照抄工作单“不要做”。每条的“未改代码”指没有实施该禁止变更；相关文件中工作单要求的正向修复仍按第 2 节列明。

- 不要把配音和生图重叠。时长门在画图之前。

未改代码：未作该禁止变更。`run_agent` 等待 `voice_track` 全部返回并通过 `check_voice_duration`，才调用 `draw_images`；并发上限是每任务四个 TTS 子进程。

- 不要把 `synchronous=FULL` 改成 `NORMAL`。

未改代码：`Store.connection` 仍使用 FULL。仅 `Pipeline.tick` 控制心跳写频率，不降低事务耐久性。

- 不要删除 `release`，不要实现听感适配器，不要把 ASR 或 LUFS 写成听感通过。

未改代码：未删除 release、未新增听感适配器。第 8 项只提取共享绑定；`Store.release` 与 releases 表仍在，`listening.py` 整文件字节不变。

- 不要改 `motion.verify` 的仿射分辨率来「提速」。

未改代码：`harness/motion.py` 整文件字节不变，未以缩放或降低分辨率换速度。

- 不要放宽 `check_image` 的长宽比、短边和低标准差拒绝。纯色图现在就会被拒绝。

未改代码：`harness/judgments.py` 整文件字节不变，包括 `check_image` 的 0.52–0.60 比例、512 短边和标准差 6 阈值；仅调用之后增加同字节拒收。

- 不要把 `host.lock` 当成 agent 生图的锁。agent 在 `assets.request` 就返回了，这把锁只包住 Codex host 调用。不要为了并行生图去掉 `metal.lock` 和 `asr.lock`。

未改代码：未把该锁当成 agent 生图锁，也未删除 Metal／ASR 锁。`Pipeline.builtin_call` 是非 agent 唯一 host 效果入口；`render_stage` 和 `transcript_review` 的原锁保留。

- 不要移植到 Linux，不要去掉 `guard.py` 的 kqueue 要求。

未改代码：没有生产 Linux 分支。`guard.py` 和 `process.py` 整文件不变；容器测试隔离字体／网络／媒体依赖，Mac 专项缺失则跳过。

- 不要削弱 epoch fencing、证据与样本哈希绑定、`check_not_weaker`、观察与结论分离。

未改代码：没有放宽这些约束。共享 `Store.bind_evidence` 复核来源，状态观察复用进一步要求实际帧哈希一致；`check_not_weaker` 与观察 schema 原样保留。

- 不要把 `accepted_preview` 改名为 release，不要把 `REVIEW_REQUIRED` 改成已发布。技能说明里「做完只看 verdict」保持为真。

未改代码：没有重命名或伪造发布状态。agent 的完成记录继续以 `acceptance.status` 为 verdict；只缺听感时可 accepted_preview，仍不是正式 release。

- 不要重跑真实视频生产来证明这些改动。不要把夹具测试写成画质或听感验收。

未改代码：没有添加或执行真实生产任务。所有测试的图片、音频和视频桩均只证明协议、控制、绑定和复用逻辑；不证明画质或听感。

实际代码核对：`judgments.check_image` 的纯色拒绝已经存在，未宣称本轮新增；`host.lock` 已经只保护旧 host 调用，未当作并行图片瓶颈拆锁。`Pipeline.final_budget_size` 的 agent 分支原本返回 0，问题是主编排仍经过零额度预留路径。本轮增加 `run_agent`／`evaluate_agent` 并隔离 `builtin_call`，旧兼容函数仍在，实际 agent 主路径不再调用它的额度逻辑。

没有执行 commit、push、Codex 或任何真实生产服务启动命令；没有创建或写入 `.storygen-service/`。未设置或猜测图片生成版本。未打包虚拟环境、字体、模型权重或大型媒体。

## 4. 测试

在修改后 `storygen/` 目录执行的完整命令：

```sh
.venv/bin/python -m unittest discover -s tests -q
```

实际退出码 **0**；发现并运行 **183 项**，其中 **175 项通过、8 项跳过、0 个失败、0 个错误**。新增 47 项均运行通过。跳过的是网页环境里没有的 macOS kqueue 和系统字体，不是未实现的测试。环境、命令、计数和不变量文件哈希在 [验证记录](gpt6-harness-20260924-verification.json)。

另外从原上传 ZIP 重新解压了一份干净目录，执行 `git apply --check`、实际 `git apply` 并逐文件比对改后字节，均成功；随后在该目录运行同一条 unittest 命令，仍为 **183 项、175 通过、8 跳过、0 失败／错误**。该复验使用同一套网页环境里的 Python 3.13.5。

网页环境只有 Python 3.13.5，没有 macOS 的 kqueue 和系统字体，所以下面 8 项在那里跳过。

控制流程测试在临时目录执行：TTS、ASR、编译器、Metal 与模型回执均使用针对边界的桩。原 `tests/test_agent_production.py` 的流程夹具隔离 Mac 字体，mock renderer 接受新增 cache 参数，轮数按新静帧阶段调整；`tests/test_service.py` 改用与参考图字节不同的合法图。没有删测试或降低原断言。真实字幕布局的测试保留原断言，缺生产字体时跳过，不能用空白字图桩证明字幕布局。

网页环境跳过的 8 项：

- `test_agent_production.JudgmentValidationTests.test_two_line_captions_wrap_at_voice_word_boundaries`：requires production macOS font。
- `test_harness.CaptionPunctuationTest.test_closing_punctuation_never_starts_line`：requires production macOS font。
- `test_harness.CrashRecoveryTest.test_killed_controller_cannot_leave_encoder_writing`：requires macOS kqueue process supervision。
- `test_harness.CrashRecoveryTest.test_killed_controller_group_cannot_leave_encoder_writing`：requires macOS kqueue process supervision。
- `test_harness.MediaTest.test_caption_overflow_is_rejected`：requires production macOS font。
- `test_harness.ProcessTest.test_deadline_terminates_worker`：requires macOS kqueue process supervision。
- `test_harness.ProcessTest.test_heartbeat_failure_cancels_process`：requires macOS kqueue process supervision。
- `test_harness.ReviewRegressionTest.test_host_notifications_before_rpc_reply_are_retained`：requires macOS kqueue process supervision。

另已实际执行并通过：

```sh
.venv/bin/python -m compileall -q harness tests
```

首次完整回归发现静帧阻断候选缺 video 的恢复假设，修正后新增连续返修测试并重新运行完整 183 项。网页环境的失败列表为空。

本次未运行 macOS Metal、真实宿主生图、真实网络 TTS、真实 ASR、主观听审或完整影片生产。编译缓存测试证明命中／失效／并发发布协议，不能证明目标 Mac 上的 Swift 二进制已经编译成功。配音测试证明并发上限、顺序和超时机制，不能证明服务端声音质量或网络稳定性。

目标 Mac 复验（Python 3.11，仓库 `.venv`，同一条 `unittest discover -s tests -q`）：183 项全部通过，上面列出的 8 项平台跳过在本机执行通过，0 失败、0 错误。唯一改动是 `MetalCacheTests.test_04_same_source_hits_and_byte_change_misses` 的路径比较改为 `.resolve()`。`metal_binary` 用 `Path.resolve()` 把缓存放在 store 根下，macOS 上临时目录的 `/var` 是指向 `/private/var` 的符号链接，原断言把这两条路径当成了不同目录。缓存位置和「同一源码只编译一次」的行为没有改。

## 5. 不变量

以下五条已重新读取实现并保留；列出的回归均在本次完整测试中执行通过，不依赖被跳过的 Mac 专项。

| 不变量 | 实际实现与检查 | 测试名 |
| --- | --- | --- |
| stale epoch 不能写 | `Store.check`、`heartbeat`、`set_phase` 和原阶段／选择／证据事务仍先检查 epoch 与 RUNNING；限频心跳也不跳过只读取消检查。 | `test_harness.LedgerTest.test_stale_resume_fences_old_worker`；`test_work_order_20260924.ProtocolLedgerTests.test_02_wait_is_derived_from_latest_fenced_phase`；`test_03_heartbeat_shared_by_threads_and_cancellation_not_throttled` |
| 观察者手写 passed 无效 | `judgments` schema 和回执校验仍只接受事实；`story_state.assess` 与 `Store.bind_evidence` 从事实重算，不能用报告顶层 passed 遮住冲突。 | `test_state_patch.StateContractTests.test_early_lamp_controller_fails_even_if_observer_writes_passed`；`test_state_patch.StateReleaseGateTests.test_top_level_pass_cannot_hide_contradictory_fact`；`test_work_order_20260924.SharedInstructionTests.test_state_rpc_cannot_submit_handwritten_passed` |
| state source_hash 绑定样本 | `Store.bind_evidence` 将每条观察绑定 technical 实际样本的 digest；预览同样执行。`inspection.inspect_states` 仅复用哈希相同的状态观察。 | `test_state_patch.StateReleaseGateTests.test_state_evidence_must_match_actual_sample_hash`；`test_work_order_20260924.BoundPreviewTests.test_08_preview_and_release_reject_same_sample_hash_error`；`test_08_changed_decoded_bytes_cannot_reuse_old_state` |
| 合同不能放宽 | `Production.revise` 继续调用 `judgments.check_contract`／`check_not_weaker`；子集静帧检查只过滤相关镜头，不改事实词表与规则语义。 | `test_work_order_20260924.AgentPathTests.test_invariant_contract_cannot_be_weakened`；`test_07_contract_only_carries_same_video_without_static_gate` |
| listening=not_run 不能 release | `listening.py` 字节未变；`Store.release` 在共享绑定后仍要求所有 required 报告 passed。预览可单独注明 listening blocker。 | `test_harness.LedgerTest.test_unknown_listening_blocks_release`；`test_work_order_20260924.BoundPreviewTests.test_08_bound_preview_only_listening_blocks_release` |
