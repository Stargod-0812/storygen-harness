# Codex 合并与继续验收清单

## 1. 应用补丁

基线是用户上传的 `StoryGen-Harness-Implemented-20260921(1).zip` 解压根目录。先确认工作区自己的修改已提交或另存。补丁包不包含媒体和模型权重，不能独立代替原项目。

```sh
cd /path/to/StoryGen-Harness-Implemented
# PATCH_DIR 指向本补丁包的解压目录
export PATCH_DIR=/path/to/StoryGen-State-Loop-Patch
# 补丁之外的原包 MANIFEST 保留为历史；改过的源文件当然不再匹配旧 MANIFEST。
git apply --check "$PATCH_DIR/storygen-state-loop.patch"
git apply "$PATCH_DIR/storygen-state-loop.patch"
```

预期无冲突。失败时比对 `BASELINE-SHA256.json` 的原文件哈希和当前分支，不使用 `--reject` 后直接声称合并完成。也可比对 `overlay/`；patch 和 overlay 是两种同内容交付方式，不要重复覆盖已应用的补丁。

## 2. 离线协议回归

目标仍为 Mac Python 3.11。能联网的目标环境沿用原项目依赖：

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements-harness.txt
.venv/bin/python -m compileall -q harness tests scripts
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m ruff check harness tests scripts
```

本轮运行结果见补丁 `evidence/final-tests.log` 和 `evidence/TEST-RESULTS.json`：90 项，83 通过、7 跳过，无失败。跳过项为 5 个 macOS/kqueue 和 2 个 macOS 字体测试；目标 Mac 上应全部执行。Ruff 本轮未运行，Codex 必须独立执行并修复风格/未使用导入问题；不得用跳过替代目标平台验收。

核心回归可单独运行：

```sh
.venv/bin/python -m unittest discover -s tests -p test_state_patch.py -v
```

需确认以下具体测试行为，不能只看总数：

| 测试类/用例 | 预期 | 失败条件 |
| --- | --- | --- |
| `StateLoopIntegrationTests.test_actual_loop_repairs_early_lamp_and_reuses_accepted_head_on_resume` | 假宿主在真实代码链路中产生 off 图片；错误 s0 替换，正确 s1 保留；恢复零新增宿主调用 | 两镜一起替换、回到 on、恢复再次生图 |
| `StateContractTests.test_open_watch_after_closure_is_a_state_error` | back_cover=open 对 closed 规则失败 | 将后盖/表盘语义混淆或自己填写 passed 通过 |
| `NativeObservationTests.test_clock_local_mask_detects_omitted_hands` | 缺失的参数化钟针在局部 mask 报错 | 用全图均值或匹配分数证明时刻正确 |
| `StateLoopIntegrationTests.test_low_budget_never_submits_repair_image_or_full_render` | 保留基线，图片生成次数 0，没有全片渲染 | 先扣生成额度，再发现没钱复核 |
| `StateLoopIntegrationTests.test_unknown_second_repair_keeps_first_accepted_version` | 第一轮接受版保留，第二次未知请求不重发 | 恢复重复提交或倒退原图 |
| `StateReleaseGateTests` | 拒绝仅预检、错帧哈希、伪 summary；重放同一发布不重复记录 | state summary 可遮盖实际事实错误 |
| `ReceiptRecoveryBoundaryTests` | 唯一真实完成事件才对账；只读调用不接受生图，多图片拒收 | 根据最新文件猜测结果或忽略第二个失败图片效果 |

所有假宿主和颜色标记夹具只证明控制链路。不要将这些测试产出的 `passed` 复制进真实数据库。

## 3. 对附件媒体重新验证（不消费宿主额度）

```sh
.venv/bin/python scripts/check_patch_media.py \
  --project-root . --output .review/media-replay --decode
```

预期：三份预览完整解码 returncode=0；31 个 example 素材的哈希匹配文件名；计划 78 镜、144 字幕、15569 帧；灯/车票 QA 视频字节匹配，轻量第七次停摆会输出哈希不匹配警告。

查看生成的灯第 50/350 帧、怀表第 1255 帧。原始大小分别为 540×960 和 360×640，不得升采样后宣称新增细节。源图 `example/assets/d2ffd17299095b946889c97f509d283bddad3ca33a1c04b88910a8dcc5f7ed30` 应与归还场景的 ShotUse 对照。脚本不创建模型结论；哈希警告应保留。任何解码错误/素材哈希错误都是失败条件。

## 4. 在 Mac 上运行真实预检（会消费已登录宿主额度）

先停止旧 worker。使用单独数据目录，不在历史 ledger 上试探更新。

```sh
.venv/bin/python -m harness --root .harness-state-review doctor
# 如默认位置不存在，按本机实际路径指定；不要猜版本号。
# export STORYGEN_CODEX=/actual/path/to/the/app/bundled/codex
.venv/bin/python -m harness --root .harness-state-review import-plan \
  example/render-plan.json --key seventh-state-inspect-v1 \
  --max-host-turns 500 --max-repairs 0
```

保存返回的 job 为 `JOB_ID`，执行：

```sh
.venv/bin/python -m harness --root .harness-state-review preflight JOB_ID
.venv/bin/python -m harness --root .harness-state-review status
```

这是观察模式，`max-repairs=0` 不发送修复图片请求。现有计划缺 state_contract，会先提取、独立审核，再观察真实 source/camera 视图。审核指出关键事件无法由现有静帧表达时应进入 REVIEW_REQUIRED；不要为了走通而删约束。如果预检通过，结果包含 `preflight_status=passed`，但 job 仍为 REVIEW_REQUIRED，因为未执行最终媒体检验。

500 是请求次数配置示例，不是推荐成本或美元承诺；长片最坏情况高于短片。检查 ledger 预算记录、观察输入 CAS 哈希、根因数量和 UNKNOWN。达到预算上限停止可接受，伪造通过或切收费 API 不可接受。

## 5. 中文《灯》短故事端到端真跑

原附件没有《灯》的原始图片/分镜。要核验新策略，使用新任务从正文生成；这是新样本，不是对旧片原资产完成修复的证明。

```sh
cat > .review/lamp-story.txt <<'STORY'
雨停后，小林推开旧书店的门。老板把一盏铜色台灯放在柜台上，说这是最后一件东西。
小林拧亮开关，灯罩里掉出一张泛黄的纸条。上面写着：别急着告别，明天还会有人来读书。
第二天，书店门口多了一张小桌。那盏台灯亮着，小林坐在桌后，把第一本书递给路过的孩子。
STORY
.venv/bin/python -m harness --root .harness-state-review admit \
  .review/lamp-story.txt --key lamp-state-real-v1 --width 540 --max-host-turns 100
.venv/bin/python -m harness --root .harness-state-review run NEW_LAMP_JOB_ID
```

检查规则把开灯前后拆开；前段可省略灯但不能画出发光状态。观察员没有收到期望值，且发光/反射不确定时升级原尺寸。发生返修时检查 state-repair-record：目标、原图哈希、只改必要 ShotUse、目标消失、其它状态不退步、成对保全，以及开始生成之前已经保护的最终验证额度。

预期最终可能仍为 REVIEW_REQUIRED（听感 not_run、ASR/视觉/时序任何未知），也可能在宿主/契约/预算处提早阻断。**不能以 RELEASED 作为本轮的成功条件**。成功条件是实际缺陷被观察/修复或诚实阻断、原候选不被覆盖、全链路证据可溯源。没有可信图片模型版本回执就保留未知。

## 6. 真实中断与恢复

先在隔离任务中注入，保留 ledger、CAS、attempt，不清理“无用”未知图片请求。

```sh
.venv/bin/python -m harness --root .harness-state-review stop JOB_ID
.venv/bin/python -m harness --root .harness-state-review reconcile JOB_ID
.venv/bin/python -m harness --root .harness-state-review resume JOB_ID
.venv/bin/python -m harness --root .harness-state-review preflight JOB_ID
```

分别在提交后、回执已写但确认事务前、工作头提交后、最终评估完成后停止。预期：有唯一完整回执才确认；无回执继续 BLOCKED；同一 effect 行数不增加；已接受工作头及其引用的 plan/image/audio 哈希不倒退。没有 `reconcile` 的真实证据时，禁止改 effect=CONFIRMED 或另换 key 重发。

数据库当前是可信本地进程边界。不要把测试中的直接 SQL/fake receipt 当成生产恢复方法。

## 7. 听审能力准入

没有适配器：

```sh
.venv/bin/python -m harness.listening --output .review/listening-unavailable
# 预期打印 not_run、production_enabled=false，退出码 2。
```

有可真实接收音频的本地 bridge 后，显式创建配置，不能偷偷补 API key 或改成其它收费 provider：

```json
{"id":"operator-selected-local-listener","version":"exact-build-id","argv":["/absolute/path/to/python","/absolute/path/to/audio_bridge.py"]}
```

bridge 通过 stdin 接受 `{audio_file,task}`，stdout 只返回 `{quality,heard_description,issues}`。issues 包含 `kind,start,end,description`。实际音频必须真的进入模型；不能只把路径当文字发给模型。

人工独立标注的 manifest：

```json
{"independent_labels":true,"cases":[
  {"id":"opaque-001","category":"clean","path":"clips/001.wav","sha256":"实际文件SHA256"}
]}
```

按同样格式补齐 `silence/noise/clipping/masked_speech/truncated_speech`，各文件字节不同，PCM16、至少一秒；这些标签不能只靠程序生成后自称人工验收。准备完运行：

```sh
.venv/bin/python -m harness.listening --manifest .review/listening-suite.json \
  --adapter .review/listener-config.json --output .review/listening-probe --timeout 90
```

每类至少重复两次，空答、退化重复、超时、缺时间证据、错误分类、未真的使用音频均为失败。会把匿名化音频交给 bridge，正文/标签不发送。即使 probe 全通过，`production_enabled` 仍 false；需要单独进行真实中文故事/最终混音留出集校准并审查适配器。未完成前不得替换 Pipeline 的 `listening.unavailable()`。

## 8. 合并后仍需补齐

实际 Mac 全套测试、真实宿主回执断线测试、真实灯/表返修和目标消失证据；原尺寸视觉裁判与 Metal clock mask 容差校准；可靠听审 bridge 和人工留出集。最后一类渲染后才出现的字幕遮挡/精确音画 cue 不在自动图像返修范围，继续异常或原有手动修复。先提交本补丁，不顺手重构队列、数据库或渲染器。
