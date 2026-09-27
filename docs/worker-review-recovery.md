# 注册审核工人、直接提交与恢复

## 能保证什么

服务认证提交凭证、固定角色、领取代数、目标输入哈希和不可变回执，不认证某个模型实例、人员或进程的真实身份。独立凭证不是独立推理。一个主控用多个身份替同一份推理代交，不能称为独立审核；缺少真实非参与者时保留冲突。

新回执由服务写入 submission，包括 submitted_by、registered_role、credential_registered、generation。observer_execution_identity 永远如实为 not_attested。旧回执不补写身份；最终来源报告显式区分 legacy_receipts_not_attested。

## 新的协作生产

只在确有对应执行者时，由可信主控先注册。以下命令不输出令牌；身份目录与账本同在不提交 Git 的目录中。

```sh
python3 -m harness.worker_client register --root .storygen-service/runtime --identity .storygen-service/clients/controller --client story-controller --role controller
python3 -m harness.worker_client register --root .storygen-service/runtime --identity .storygen-service/clients/draw --client story-draw --role draw
python3 -m harness.worker_client register --root .storygen-service/runtime --identity .storygen-service/clients/review --client story-review --role review
```

注册端由主控已有本机权限授权；凭证在发送注册前以 0600 持久化，因此响应丢失时重复注册不会换身份。不要把 access.token 给普通工人，不要打印或发送任何令牌。身份目录交由相应已授权执行者使用。该机制是应用级权限边界，不是对同一操作系统用户的沙箱隔离。

主控用 `harness.client --root .storygen-service/runtime --client story-controller --role controller --token-file .storygen-service/clients/controller/credential.token POST tasks --json /绝对路径/task.json` 创建新任务，并用同一身份 GET next。已有 local 任务不能无声改成新控制者；继续用原身份处理其生命周期。

工人循环使用自己的身份目录，不从主控接收手写“已通过”结果：

```sh
python3 -m harness.worker_client next --identity .storygen-service/clients/review
python3 -m harness.worker_client complete --identity .storygen-service/clients/review --id 本轮请求ID --generation 本轮代数 --json /绝对路径/真实观察.json
```

draw 工人对应使用 draw 目录。review 只获得观察所需盲化附件，不拿故事正确答案。非参与者冲突审核仍由已有 dispute 路由排除原观察者，工人必须真实读取当轮附件，按每个目标返回观察。主控不能通过一个 reviewer 字段覆盖服务身份。

## 响应丢失或服务重启

先保存现场错误和时间，不推测根因，不重发生图。worker_client 完成提交前先查服务回执，再写 outbox。每次尝试独立保存，请求记录不可覆盖，同一请求使用进程间锁串行提交。服务恢复后先查：

```sh
python3 -m harness.worker_client receipt --identity .storygen-service/clients/draw --id 原请求ID
```

received 表示服务已收下；pending 不表示外部工具没有完成，也不授权再调用。GET next 返回 reconcile_only 时，只核对原工具调用并提交原图。外部效果未知就停在对账。观察过期须续领；旧代数或他人凭证提交被拒绝。已收回执的同内容重试幂等，不替换原内容、不重复扣修订预算。

runtime/lifecycle.jsonl 记录启动、正常退出/信号、调度阶段和异常、HTTP耗时及响应丢失；不记录请求正文或令牌。磁盘不可写时退回 controller stderr。上次没有正常退出记录只标 cause_unknown，不能据此编造被谁杀死。没有自动新增进程守护或部署动作。

隔离故障测试 `test_real_http_lost_reply_refusal_restart_and_image_reconciliation` 使用随机端口和临时账本、合成测试图片，真实关闭 TCP 响应并停止/重启测试服务。它证明协议恢复，不是新视频的生成或视觉验收。

## 被拒绝的提交如何纠正

服务明确返回 HTTP 409，随后回执仍为 pending 时，客户端保存 rejected 结果，允许用纠正后的内容创建下一次尝试。此前的错误请求和拒绝回执保留。断连、500、对账失败均属于结果未知，只能核对或重交原内容，不能替换内容或重新生图。received 只接受相同内容，派发代数过期先 GET next。图片尝试同时固定文件内容哈希，不能通过替换同路径文件绕过检查。

旧版 outbox 没有拒绝记录，按结果未知处理；不要删除旧记录来强制重试。可先重交旧记录中的原内容；获得明确拒绝且核实 pending 后，客户端留存拒绝记录，允许新尝试纠正。此操作只提交已有结果，不调用生成工具。新记录原子落盘，避免中途退出留下半份 JSON。
