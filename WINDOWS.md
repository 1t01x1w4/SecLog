# Windows 安全事件与四源对照

## 本地复现

工作台只读取导出的文件。没有实时采集，也不会连接域控制器。请先在独立的演练来源上使用合成样例。

1. 打开「日志导入」，依次选「① 应用样例」「② Nginx 样例」「③ Windows 样例」「④ SSH 对照」。每选一个就点「导入并校验」。四批均用 gateway-demo，导入顺序不限。
2. 任选一批点「分析」或「检查更新」。按 Windows 主机 node-a.lab、事件 ID 4625、登录类型 10 筛选，得到 5 条记录。点跨源候选可查看时间差、原始批次、位置和 SHA-256。
3. 勾选当前的 R05 和 R02，填写关联依据并建案。时间线按 UTC 排序。选 00:59:50 的记录 808，查看 7 条应用候选中最近的 3 条，以及 13 秒后的 SSH 认证。另一个主机 jump-02 账号同名但地址不同，不应关联。
4. 选应用事件 503 查看网关 HTTP 502。下载报告，核对 12 条主事件、独立的候选表、网关对照以及 4 份文件摘要。

命令行可用同一个来源检验不同导出格式的去重。以下命令将样例放在独立的验证目录，并在结束后恢复原数据目录设置。

~~~powershell
Set-Location E:\Github\SecLog
$previousData = $env:SECLOG_DATA
try {
    $env:SECLOG_DATA = 'var/verification/windows-example'
    .\.venv\Scripts\python.exe backend\cli.py examples\windows-demo.evtx --kind windows --source win-example
    .\.venv\Scripts\python.exe backend\cli.py examples\windows-security.xml --kind windows --source win-example
} finally {
    $env:SECLOG_DATA = $previousData
}
~~~

## 导入契约

业务 API 需要[登录会话](README.md#接口与命令行)，写入另需 `X-SecLog: 1`。

- POST /api/imports 使用 multipart 字段 file、source、kind=windows。按文件签名选择二进制 EVTX 或 XML。XML 支持单个 Event 或 Events 下多个 Event，使用标准事件命名空间或无命名空间。默认每个批次最多 20 MiB、20 万条记录。Windows 的 row_no 从 1 开始，表示文件内事件顺序，包含忽略和拒收的位置。
- 仅索引 Security 通道、Microsoft-Windows-Security-Auditing 提供程序下的 [4624 登录成功](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4624) 与 [4625 登录失败](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4625)。其他事件计入忽略。使用目标账号与域、目标计算机、登录类型、认证包、来源 IP 和端口、失败状态。无来源 IP 的事件仍可检索。
- SystemTime 须带时区，时间统一转 UTC，分析精度为微秒。计算机名小写化，IPv4 映射地址转 IPv4。来源实例内按主机及 EventRecordID 去重，内容比较包含事件码、时间和命名数据字段。相同 ID 内容变化记冲突，保留首次记录。日志清除或主机重建造成编号复用时请核对原文件与采集周期。
- 使用 [evtx](https://pypi.org/project/evtx/) 读取二进制记录，按 [EVTX 文件与块结构](https://github.com/libyal/libevtx/blob/main/documentation/Windows%20XML%20Event%20Log%20%28EVTX%29.asciidoc) 检查文件头 CRC 和声明的块长度，开启解析库校验。XML 禁止 DTD 和实体扩展。解析失败或结构超限回滚整批。单条字段异常记拒收。完整性检查不能证明日志来源可信，工具不恢复损坏或已删除的记录。
- 可用 GET /api/events?kind=windows&source=gateway-demo&event_code=4625&logon_type=10&host=node-a.lab 检索。POST /api/analyses 按来源增量分析，传入 full=true 可全量重算，events_with_peers 统计有至少一个跨源候选的主事件数量。

## 判定与证据边界

R05 将来源实例、目标计算机、来源 IP、登录类型分别作为分组条件。仅统计类型 3（网络）和 10（远程交互），分别计数。在 (t−5 分钟, t] 内达到 5 次失败时触发，计数降到阈值以下后可重新触发。首次触发后 10 分钟内的同组成功登录仅作上下文。规则阈值为演练默认值。

| 样例记录号 | 预期用途 |
|---|---|
| 800、801、803、804、805 | node-a.lab 的 5 次类型 10 登录失败，触发一条 R05 |
| 802、806 | 另一主机，排除 |
| 807 | 同一主机的类型 3 登录，排除 |
| 808 | 类型 10 登录成功，仅作上下文 |
| 809、810 | 前者为本地登录，后者为非目标事件 |

跨源候选仅比较同一来源实例中不同种类的事件，包括 Windows 类型 3/10、Linux SSH 和应用 LOGIN/DOWNLOAD。只比较相同观察地址且相差不超过 120 秒的记录，排除空地址、回环、未指定、链路本地和组播地址。每类保留总数和距离最近的 3 条，差值为候选时间减主事件时间。共享出口、代理与时钟偏差会影响结果。账号同名不能确认身份，时间接近不能证明因果，不自动建案。Nginx 继续使用[应用请求对照规则](NGINX.md)，不会通过候选传递请求级匹配。

事件检索反映最近一次分析。补录后重算，如果主证据、候选列表或数量改变，会生成新告警快照。已有案件保留原关联，需人工核对后补充新版。只计主事件，候选和重复引用均不额外计数。

[XML 样例](examples/windows-security.xml) 为手工构造的合成数据。[二进制样例](examples/windows-demo.evtx) 使用 [weave 生成工具](https://github.com/import-pandas-as-numpy/weave/tree/d55f49865dbefe019fb1e46e2a841245c36b68e2) 离线生成，运行平台无需安装该工具。
