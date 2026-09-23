# Agent Production Handoff

把仓库交给一个有终端、能生图、能看图的 agent，发下面这段即可。把路径换成它所在机器上的仓库位置，把主题和要求换成你要的。

```text
在 <仓库路径> 工作，不要另外克隆，不要改 harness/ 和 tools/ 的源码，不要调用 Codex。
先读 AGENTS.md，再严格执行 skills/storygen-production/SKILL.md，之后一直用 GET next 问下一步。

主题：<一句话主题>
要求：中文旁白，60–90 秒，竖屏，两个主要人物，有开场悬念、明确的人物关系、一次转折和完整结尾。
风格是电影感叙事插画，人物前后一致。不要小字道具、复杂机械或大量群众。
<要几部就写几部；每部一个主题>

图片用你能调用的生图工具，模型名不确定就填 null。每部片子做到 GET next 返回 idle 为止。
最后告诉我每部片子的视频路径、storyboard.md 路径、verdict、仍存在的问题和你用的生图工具名。
```

这台 Mac 上如果已经跑着旧版服务，`status` 会显示 `code_current: false`，agent 会按技能说明执行 `restart`。

服务依赖 Mac 上的 FFmpeg、Swift/Metal、中文系统字体、Edge TTS 网络和本地 Whisper 模型。换机器时需要在那台机器上 `setup`，不能只复制技能文件。

真实验收过程和结果见 [agent 独立生产验收](agent-acceptance-20260923.md)。

## 旧记录

2026-09-22 傍晚：Codex 额度用尽后，《灯还亮着》的最新预览是任务 `4ce397e873e543298c60c14f27e7ca54`、候选 `fc7f5696301960e55d3b70c902437eff84c3c26a74e25b61899f6521cd31ed47`，视觉与剧情状态未执行。不要恢复任务 `2dc5dac8672c4fa592584a72e65ba90f`，那里有 4 条没有回执的宿主调用。这两条都属于默认账本里的旧 Codex 路线任务，新生产不会用到。
