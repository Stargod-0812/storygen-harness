# 冻结前创作预检

这是生产入口的作者预检，不是新的模型打分器，也不宣称自动理解已达到客观证明。新片遵守本流程；旧任务缺包时保留 legacy 标识，不补造证据。

## 一次完成什么

写出 2–3 个具体冲突开头，选择其中一个并说明为什么、在哪里兑现。按题材创作，不绑定妹妹、未婚夫或任何固定角色模板。随后一次性检查 timeline、evidence、knowledge、causality、payoff 五个方面。编辑建议写 concern，不以“模型觉得不合理”伪装成确定矛盾。合理插叙仍按事件时钟判断，不按句子出现顺序判断。

生产请求包含 key、kind=story、story、seconds 和 creative。creative 的完整可运行结构见 `fixtures/astra20260927/valid-flashback.json` 的 creative；该文件仅是回归样本，题材是重生复仇，不能当作新故事的金标或默认模板，也不能当作审核回执。`contradiction.json` 对应真实原稿，“订婚宴当天重生”却“昨夜重生后录音”；两个文件都有实际来源文件哈希。新故事优先写日常、具体、可画面化的冲突，避免网文套话。

## creative 字段

version 为 1；story_sha256 是完整 UTF-8 旁白的 SHA-256，连标点都绑定。story_version 为创作版本。genre / time_basis 用于题材和叙事时钟说明。

hooks 为 2–3 个对象：id、text、reason（具体的采用或不采用理由）；选中的开头额外有 payoff_anchor。selected_hook 指向其中一个 ID，其 text 必须是当前旁白开头。每个引用必须逐字出现在当前正文；重复引用写 `{"quote":"原文","occurrence":0}`，occurrence 从零开始，避免定位歧义。

events 是少量关键事件：id、world、time、anchor。time 是作者明确的 [最早, 最晚] 相对时间；不确定就 null，不编数字。前世与当世可以使用不同 world。before 用 first、then、anchor 表达真正前置关系，不是镜头排序。evidence 写 source_event、use_event、acquired_by、anchor；knowledge 写 learn_event、act_event、character、anchor。程序只拒绝这些断言内部的矛盾或循环，不能证明作者抽取的断言一定完整、真实。

review 必须包含上述五方面，每项 status 为 clear / concern / not_applicable，note 给理由，anchors 可列原文。concern 单独成为 editorial_advisories，不自动当作客观事实。beats 用 conflict / agency / payoff 三个原文锚点定位结构；冻结之后服务用实际 TTS 词时间计算出现时刻，不使用固定“黄金30秒”门槛。

## 调用

把完整请求写进 draft.json。先调用 `POST drafts/check --json /绝对路径/draft.json`，处理 conflicts，再用相同 story / creative 调用 `POST tasks`。两者都使用生产 skill 中的 harness.client；新片任务 key 唯一。没有新模型调用，也没有为每个句子新建昂贵审核。生成 planning 请求时，现有合同审计同时看构图和可观察性。

不同开头属于不同冻结版本。修改任何正文后重新计算 story_sha256、原文锚点和预检，再用新 key 提交；旧配音时间、字幕和媒体验收不能贴到新版本上。仅替换封面或标题的实验元数据也不能暗改已冻结视频。

## 状态与设计

因果事实例如“戒指落在谁脚边”，设计属性例如宝石形状，生成建议例如景别，不混成一个粗粒度事实。必须一致的关键设计使用 planning 的 design_attributes，并绑定专用 fact、precision、镜头索引和必要性理由；重切镜头时索引必须映射到对应子镜头，不能删除。普通美术建议不冒充叙事事实。

自然尺寸道具需要特写时移动构图，不机械要求占屏比例。readability / scale_check 是可调用的几何预估助手，输出明确标为作者假设，不是图像审核。fine 目标先给原尺寸帧；原生像素仍不足时继续 uncertain，而不是对裁切放大后宣布通过。
