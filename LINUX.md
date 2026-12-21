# Linux SSH 认证日志

## 工作台演练

1. 在「日志导入」选择「SSH 认证」。内置 [合成样例](examples/linux-auth.txt) 使用 linux-demo、Asia/Shanghai 和 2026 年。
2. 点击「导入并校验」。11 行中有 9 条认证结果，另有 2 条连接和会话消息。点击批次编号可查看忽略原因、行号并复算原件摘要。重导时新增 0、重复 9、忽略 2。
3. 在「Linux SSH」标签下按主机 bastion-b 筛选，应看到 2 条记录。批次的「分析」按钮按来源更新告警，不受当前表格筛选影响。
4. 打开 R04。目标主机 bastion-a 的失败证据应来自第 2、3、5、6、7 行。第 9 行为另一个账号的成功认证，仅供核对。同一出口下另一主机的记录和其他地址的成功认证不在该告警中。
5. 选择 R04 建案。点击时间线可查看账号、无效用户标记、主机、来源端口、认证方式、UTC、批次行号与文件摘要。补充授权与会话证据后再研判。报告按 UTC 展示，主机、地址、SSH 账号和应用账号分别使用代号。公开前仍需核对来源名、操作人和自由文本。

## 接入契约

- 离线导入 UTF-8 的 auth.log 或 secure 文本，默认每批上限 20 MiB、20 万行，每行最多 16 KiB。支持包含主机名和 sshd 或 sshd-session 服务名的单行记录。可带进程号。
- 识别 Failed 和 Accepted，方法包括 password、publickey、keyboard-interactive、keyboard-interactive/pam 和 none。要求账号、IPv4 或 IPv6 来源及来源端口。尝试账号可能不存在，不作为已确认身份。密钥指纹、完整消息和会话细节不进入结构化结果。原件仍按原样保存在本机，导入前须脱敏。
- 仅有月、日和时间的传统 syslog 需要指定四位年份及 IANA 时区。遇到需要年份的认证行且没有提供年份时整批回滚。一个批次只补一个年份，跨年文件请先按年拆分。不能确认时不要猜填。夏令时跳过或重复的当地时间按坏行隔离。
- 带完整 ISO 时间和偏移量的行（例如 2026-11-13T01:00:00Z）使用自身偏移量换算 UTC，导入时仍需指定展示时区，可不填年份。同一来源的 Linux 展示时区保持一致，应用 CSV 的时区独立。
- 有 syslog 前缀但不属于上述 SSH 认证结果的消息计入「忽略」。无法识别前缀、认证字段无效、编码错误或超长行计入「拒收」。两种状态均可按原始行号回查。
- 日志行没有全局事件编号。使用归一化的 UTC、原行文本摘要和同批相同行序号构造内部编号。同批完全相同的多行分别保留，重复导入保留新的批次引用。重叠文件中完全相同的独立事件可能被合并，需对照原件。

## R04 与证据边界

每个来源实例按目标主机和来源 IP 分组，主机名转小写。5 分钟滑动窗口左开右闭，至少 5 条失败触发一次，持续命中时扩充证据。首次触发后 10 分钟内同主机、同地址的成功登录仅列为上下文，不推断是否同一操作者。阈值仅用于演练。

SSH 不参与 Nginx 请求级匹配，不计入 R01 或网关未匹配数。分析员可将同来源的不同告警加入一个案件，需填写关联理由。主机账号、应用账号即使同名也不能自动认定为同一人。当前未采集 PAM 会话、sudo 命令或其他系统活动，无法仅凭认证结果认定主机失陷。

## CLI 与接口

业务 API 需要[登录会话](README.md#接口与命令行)。以下演练采用默认规则。

从项目根目录执行，测试数据进入独立目录。

~~~powershell
$env:SECLOG_DATA = Join-Path $PWD 'var\linux-exercise'
.venv\Scripts\python.exe backend\cli.py examples\linux-auth.txt --kind linux --source linux-demo --timezone Asia/Shanghai --year 2026
Remove-Item Env:SECLOG_DATA
~~~

- POST /api/imports 使用 multipart 表单。传入 kind=linux、source、timezone、file，传统日志另传 year。写入需 X-SecLog 请求头，值为 1。
- GET /api/imports/{id}/issues 同时返回 ignored、rejected 和 conflicts。批次摘要包括 log_year、ignored 和原来的各项计数。
- GET /api/events?kind=linux&host=bastion-a 按主机筛选。可叠加 source、ip、user、action、start、end、page 和 size。省略 kind 时同时查询应用和 Linux 事件。
- POST /api/analyses 按 source 重算。GET /api/alerts?rule=R04 查看队列，沿用原告警快照、人工建案及复核流程。
