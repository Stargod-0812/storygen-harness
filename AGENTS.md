# StoryGen

这个仓库是中文竖屏故事视频的生产服务。拿到主题和要求之后，由你自己写故事、画分镜、看实际画面并提交观察。服务负责配音、字幕、运镜、合成、解码和运镜核对。不要调用 Codex，也不要申请 Codex 额度。

先读并严格执行 `skills/storygen-production/SKILL.md`。之后一直用 `GET next` 问下一步，不要自己推断流程。服务只听 `127.0.0.1`。账本在 `.storygen-service/`，不要提交到 Git。

一台 Mac 上需要 Python 3.11、uv、FFmpeg、Swift，以及能访问 Edge TTS 的网络。未配置 `listening_adapter` 时听感为 `not_run`：这不是失败，不要为此重做片子，也不要把它写成通过。测试可用 `python -m harness.listening fixture` 作为 argv 桥。
