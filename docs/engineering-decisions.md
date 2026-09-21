# 实施取舍与能力边界

Pro 的导入即批准、技术通过冒充品质通过、逐镜 camera 未执行、提交前覆盖正式文件、未知效果盲重试和按素材代替按实际使用审查等发现成立。新实现独立放在 harness；旧 productions 不修改。

采用单机 SQLite 事务、内容寻址产物、fencing epoch、每次尝试独立目录、进程组回收、冻结候选、服务端固定必需检查、局部返修和实际 App Server 事件接入。没有把 19 表设计模型或 26 个协议示例测试当作生产实现。

用户没有要求美元严格封顶。保留宿主 turn 次数预算，金额写 unknown；每 turn 仅生成一次是行为约束，收到多个图片事件时拒收，不能声称存在工具调用前的强制额度控制。对不确定效果禁止自动重发，从该 effect 的原始完成事件恢复。

当前 host 是本机 Codex App Server。npm CLI 0.144.3 的真实请求因模型版本要求被拒；应用自带 0.155.0-alpha.9.2 已跑通规划与原生 imageGeneration 事件。每张图片使用事件 savedPath 导入，不扫 generated_images 最新文件，不相信模型自报路径作为接入证据。具体 image2.5 模型 ID 没有可核实字段，交付只声明内置生图。

本机同用户的目录和数据库触发器不构成对抗恶意 worker 的 OS 安全边界。不加入名义 HMAC 来掩盖同用户可读密钥。发布账本只由可信 Python 控制器写；模型仅返回结构化观察。

视觉裁判读取实际渲染帧，每个镜头首中末、每页字幕都有覆盖 ID。独立 ASR 读取最终混音，不给预期故事作为提示。数字、负号、小数和否定词保留。同音名字不自动触发重新配音。帧图审查不是动态视频观察，ASR 不是听感审查；这两类未配置能力仍会阻止正式 Release。

需要区分目前可执行的批量候选生产、影子质检与理想中的完全无人值守发布。全链路自动放行仍需要真实时序视频／听感观察适配器和独立标签校准；不能用 mock 填上这两个字段。人工审片可以评估成片，但不构成已经实现自动验收。

参考：MLX Whisper 的 transcribe 接口见 https://github.com/ml-explore/mlx-examples/blob/main/whisper/mlx_whisper/transcribe.py 。SQLite WAL 持久化语义见 https://www.sqlite.org/wal.html 。本机 sqlite3 库实测 3.53.0。

宿主音频探针进一步确认：实验性 `thread/realtime/start` 存在，但当前真实调用返回 `realtime conversation requires API key auth`。接口存在不代表当前 ChatGPT 登录可调用，未读取或切换 API key。原始证据在 realtime-probe/events.jsonl；此能力继续标为阻断。

真实故障回归：完整片的 357 个唯一取样帧组成线性 select 表达式时超过 FFmpeg 解析深度，改成平衡表达式，400 点真实 FFmpeg 用例通过。控制器被 SIGKILL 后孤儿编码进程仍写盘的测试失败，改为启动许可管道＋kqueue 监护注册握手后复测通过。35 个当前测试包含这些故障，不与 Pro 的 26 个协议模型测试混算。
