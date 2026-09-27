# Astra 夜间实现记录

## 1. 起点与实施范围

仓库：`/Users/liaoruoxing/Documents/ChatGPT/video`。分支：`star/storygen-harness`。起点提交：`f151f239e3102edea400430a7f9aa5098cfd6e8e`，叠加开始时已有的未提交修改。依据是本轮执行要求、`/Users/liaoruoxing/Downloads/ASTRA-DECISIONS (1).md` 和本机实际源码；没有回退已有改动。

本轮实现 S2–S8 的服务代码及离线回归。未提交、未推送、未部署；没有重启或向 `127.0.0.1:8778` 提交生产任务。新表和迁移逻辑仅在临时测试数据库运行，当前生产账本没有被本轮迁移。真实生图、真实配音、整片渲染和听感审核均未运行。

## 2. 核对发现及修复

| 原问题 | 修改位置 | 处理结果 |
| --- | --- | --- |
| 单镜重切只校验拼接，未完整约束原计划及合同；恢复依赖临时状态。 | `judgments.shot_resplit`；`Pipeline.resplit_overlong_shots`、`voice_track`。 | 限定连续原文分区，未超时镜头逐字段不变，人物与事实词表不变；按源镜头映射执行 `check_not_weaker`，独立审计成功后才配子段。原始、重切和映射记录均持久化。 |
| 未改变文字的镜头索引移动可能重新配音。 | `Pipeline.voice_shot`、`_record_voices`。 | 按实际文字、voice、boundary 缓存，复用源镜头的音频及词时间哈希；兼容精确匹配的旧缓存。相同文字去重，最多四路生成。 |
| review 可以领走规划或合同请求，状态接口可能泄露故事。 | `Store.claim_requests`；`assets.request_view`、`owned_pending`；`Production.status`、`dispatch`。 | review 仅领取有服务端路由的 `visual/state_facts/identity`；所有 HTTP 读取出口统一限制内容，规划、审计和修订留给 controller。 |
| 同字节回执重试在身份检查之前返回，且只靠姓名无法防 A→B→A 旧回答。 | `assets.check_submission`、`submit`、`complete`、`complete_judgment`、`_commit`。 | 快速返回前及提交事务内均检查实际领取者和世代。旧世代、其它客户端及缺失的协作世代均拒绝；合法重复不重复记账。 |
| 子修订丢失提交者；直接提交 parent/changes 可能绕开修订校验。 | `Store.admit`、`assert_controller`；`Production.submit`、`revise`。 | 任务归属与准入同事务保存，修订始终继承原提交者，持有生产租约不转移故事所有权。公开 submit 不接受 parent/changes 捷径。 |
| 再次读取图片请求仍可能提示重新生图。 | `Store.claim_requests`；`assets.request`、`request_view`；`agent.next_action_for`。 | 首次授权之后只返回对账指令，图片过期不换人；普通 `/assets` 读取不再授权生成。缺少派发历史的旧图片也不能假定尚未提交。 |
| 同帧相反事实没有进入真实合并链路；身份不确定可能被其它镜头的通过掩盖。 | `inspection.resolve_disputed_observations`、`confirm_state_disputes`、`confirm_identity_disputes`；`story_state.decide`；`delivery.acceptance`。 | 按范围、实际帧哈希和结构化目标归并；争议只新增一次定点确认，原参与者不能确认自己。未解争议优先于 optional 或身份备注豁免。 |
| 观察途中等待，却可能先封存一部分最终报告。 | `Pipeline.decoded_reviews` 的 `observed`。 | 先保存不可变 observation draft；该轮所需观察和争议确认齐备后再调用 `record`，不覆盖已经接受的证据。 |
| 冷启动和首次执行后，原 `marshal.dumps(code)` 指纹发生变化，概览被重复派发。 | `Pipeline.visual_review`；新增 `code_fingerprint`。 | 改为代码内容的稳定结构指纹，并保留 `digest_source` 版本绑定。现场夹具复现了旧指纹变化；新增冷/热执行及九个原尺寸请求的恢复测试。 |

## 3. S2–S8 的落地边界

**S2：局部时长恢复。** `Pipeline.voice_track` 在 `voice-track-original` 保存已完成音频；`resplit_overlong_shots` 保存 `shot-resplit-mapping`；新子段结果保存 `voice-track-resplit`。一轮重切后重新检查单镜与总时长，仍不满足即停止，不进入画图。`Pipeline.assemble_plan` 保持原实现，按新 lengths 重算后续镜头和字幕位置。`speech.VOICE/BOUNDARY` 只是把既有配置显式命名，没有更换声音或服务。

**S3：身份与谱系。** `Store.register_client/client_context` 保存固定角色及凭证摘要，`Production.authenticate/dispatch` 统一处理 HTTP 权限。仅受信任主凭证可以登记客户端；worker 不能通过修改 header 升级角色。`client.request/main` 新增 `--client/--role/--token-file/--generation` 及对应 `STORYGEN_*` 环境变量。无 Role 的旧客户端默认 local controller，原 `GET /next → POST complete` 流程已有端到端夹具覆盖。

**S4：图片领取与恢复。** `Store.claim_requests/note_dispatch` 在事务内条件更新并只返回实际领取成功的行。draw 每次及未完成领取集合最多四张；第二次领取已有图即 `reconcile_only`。图片永不按超时自动换人重画。原领取者晚到的合法图可在任务恢复为 QUEUED 后入账，不能用 controller 租约变更丢弃原图。没有路由信息的历史图片保留原 controller 对账路径。

**S5：review 投影。** `assets.request_view/owned_pending`、`agent.worker_progress`、`Production.status/dispatch` 共用字段限制：review 看不到完整 spec、故事标题、故事板、审计或合同请求，也看不到其它工人的请求。实际像素、原字幕、参考图和中立事实词表仍然存在；没有裁掉字幕来制造盲测。`Pipeline.identity_review` 不再附加生成阶段的人物描述，只用中立 ID 与实际参考图。

**S6：纯观察重派。** 独立 `asset_routes` 保存服务端 family/scope/target/依赖，不改持久化 request JSON。`Store.claim_requests` 只允许已声明的纯观察超时重派；普通续租不升世代，换人升世代。`assets.check_submission/_commit` 核验 client 和 generation，三次派发 A→B→A 也不会接受第一次 A 的回答。无完整路由的历史判断继续留在原 controller 路径。

**S7：事实争议。** `inspection.resolve_disputed_observations` 不比较任意 defect 文本；只比较带账本来源的同帧、同目标明确事实。普通 overview→native 的显式精化不算同级冲突。`confirm_state_disputes/confirm_identity_disputes` 使用既有观察类型发一个新请求，读取同一原尺寸帧，硬排除原参与者。`assets.verify_origin/bind_dispute_record/bind_observations` 把事实、原始回执、确认者、世代与实际目标重新核对，`Store.bind_evidence` 在预览和 release 共用这些校验。没有合格确认者就等待；确认仍看不清就保留 uncertain，不启动自动重画或无限裁判循环。

**S8：原尺寸第二波。** `Pipeline.visual_review`、`inspection.inspect_states/call_json/refinement_route` 为 native 请求记录 overview 来源、目标和依赖。优先由另一人处理，但单 reviewer 可以完成普通升级。只保留 bbox、原帧、1:1 裁切和既有邻接帧；不把上一轮 defect/判定文本写回提示。沿用 `assets.gather` 和现有 visual 升级上限，没有拆分普通 identity 批次。

## 4. 没有照搬决定稿的地方及原因

1. **未先执行 S1 真实片。** 本轮明确禁止真实生图、真实配音和整片渲染，因此按最新授权完成代码与离线测试；没有拿夹具替代真实片完成条件。S1 和实际模型质量仍未验收。
2. **保留 local 的单人兼容路径。** 普通无 Role 的 local 请求使用世代 0，可以沿用不附 generation 的旧提交；注册协作客户端必须带世代。身份固定的协作模式不能退回 local，也不能省略世代。这个兼容只覆盖既有本地可信入口，不允许工人利用它冒名。
3. **历史未知图片不自动补造“尚未提交”的事实。** 缺少完整派发记录时无法安全授权重画，原 controller 只能对账。已经有回执的结果继续保留，不迁移成新的生成请求。
4. **S7 定点身份确认不等于拆分 identity 观察族。** 普通 `identity_review` 批次未拆；只有已发生的同帧身份冲突才走已有 identity 类型做一次原尺寸确认，符合“不新增观察族”的边界。
5. **额外修复了冷/热代码指纹和参考图修订绕过。** 前者实际造成重复请求，后者会把人物参考图当作替换镜头。两项均直接影响恢复与既有交图不变量，不能留给后续人工规避。
6. **第二轮时长仍超限保留已配音结果并待审。** 不自动反复拆故事，不静默放宽合同，也不从三次成片/六次静帧修订额度借额外次数。用户直接提供素材的 authored 入口不擅自切出缺少素材的新镜头。

## 5. 实际验证

在该 Mac 仓库根执行原指定命令：

```sh
.venv/bin/python -m unittest discover -s tests -q
```

修改前：191 项，全部通过。最终：**234 项，234 通过，0 失败，0 错误，0 跳过**；最终运行耗时 43.946 秒，进程退出码 0。解释器为本机 `.venv` 的 Python 3.11.14。

新增 `tests/test_astra_implementation.py` 共 43 项。覆盖真实协议方法的 local 与协作端到端夹具、原作者谱系和父任务绕过、并发领取上限、过期图片对账、A→B→A 世代、重复回执、所有 review 读取出口、局部重切合同强度、后续镜头音频复用与字幕时间轴重算、二次时长停止、同帧事实冲突、确认者排除、争议回执绑定、optional/identity 不确定保留，以及九个 native 请求和单 reviewer 完成。

代表测试：
- `ProtocolEndToEnd.test_no_role_local_get_next_completes_the_existing_flow`；`test_cooperative_controller_draw_review_complete_without_leaking_plan`。
- `ResplitRecovery.test_resplit_first_shot_reuses_shifted_following_audio_and_rebuilds_timeline`；`test_second_overlong_result_stops_and_resume_keeps_all_audio`；`test_resplit_rechecks_total_duration_without_drawing`。
- `DispatchBoundaries.test_draw_caps_inflight_at_four_under_concurrency`；`test_image_identical_retry_still_requires_owner_and_generation`；`test_observation_aba_generation_and_late_duplicate`。
- `FactualConflictIntegration.test_same_frame_dispute_requires_another_client_then_changes_derived_verdict`；`test_unclear_confirmation_stays_uncertain_even_for_optional_props`；`test_origin_and_confirmation_tampering_rejected_by_shared_gate`；`test_native_visual_requests_are_parallel_blind_and_single_reviewer_can_finish`。
- `SchedulingAndMigration.test_missing_historical_image_dispatch_is_not_assumed_unsubmitted`；`test_late_image_can_be_saved_while_resumed_job_is_queued`；`test_code_fingerprint_is_stable_after_running_and_detects_changed_literals`。

已有测试仅作必要夹具修正：`test_agent_production.py` 的不同模拟解码帧增加稳定像素标识，避免不同剧情状态实际拿到相同字节；修订次数测试改用不等同于参考图的图片。`test_astra_night.py` 的派发测试改为明确 visual 类型，争议测试添加来源并验证倒序。`test_work_order_20260924.py` 的观察回调增加 routing 参数，未删除原样本哈希断言。没有通过降低业务阈值消除失败。

原始日志：`/tmp/storygen-astra-night-dq7q27op/baseline-tests.log`、`/tmp/storygen-astra-night-dq7q27op/final-tests.log`。控制测试的音频、图片、渲染和观察使用明确夹具；已有 HTTP 测试使用临时根目录及临时端口，不接触 8778。测试通过不能证明真实图片、配音或模型裁判的质量。

## 6. 保持不变及尚未验证

逐函数对比开始时的工作区，`Pipeline.tick/draw_images/run_agent/revision_state_gate/assemble_plan`、`Store.connection/check/record_evidence/release`、`judgments.check_not_weaker`、`agent.revision_usage` 的 AST 未变。原有规划审计阻断、四路配音先于生图、静帧门、三次成片与六次静帧额度、epoch fencing 和样本哈希规则继续运行；预览与正式发布仍共用 `bind_evidence`，本轮只增加来源核验。

以下文件与本轮开始时的 SHA-256 一致：`harness/render.swift`、`harness/motion.py`、`harness/audio_metrics.py`、`harness/listening.py`、`harness/process.py`、`uv.lock`、`海雾灯塔的守夜人_3分钟成片.mp4`。其中 `process.py` 仍保留原先未提交的修改，未被本轮覆盖。没有删除或修改 `metal.lock/asr.lock`，没有降低分辨率或帧率，没有改变 SQLite `synchronous=FULL`，也没有修改“画面铺满、不要留字幕空带”的已有生图要求。

没有建立独立租约随机令牌、九次修订票据、新的道具连续性观察族或新的构图观察族。注册客户端凭证只承担固定身份认证，与禁止新增的每次领取 token 不同。

`listening=not_run` 继续作为尚未执行的检查保留：可以形成满足其它证据条件的预览，不能正式 release。ASR、响度和 motion 的技术通过不被升级为听感或语义质量通过。没有添加听审适配器，没有更换生图供应商，没有宣称锁定任何未获回执的图片模型版本。

协作角色隔离经过协议测试，仍不等于同一 Mac 上的进程隔离、全新模型上下文或裁判独立性证明。真实宿主是否遵守一次生图授权、断线后能否找回原结果、真实素材的修复质量、视觉裁判误报率与模型听感能力，均未由本轮离线测试证明。这里通过保留未知状态避免重复授权，不承诺控制宿主内部未暴露的多次收费效果。

本轮未读取或写入生产 `.storygen-service/`、`.harness/` 和仓库 `deliveries/`。生产服务没有应用新代码；何时部署由后续明确的运维操作决定。本报告及源码修改留在原工作区，没有 commit 或 push。
