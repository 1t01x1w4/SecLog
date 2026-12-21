# Nginx 与应用审计日志对照

在 SecLog 中，来源实例表示同一业务和网关的配对范围。不同站点、环境或无法确认归属的文件请使用不同来源名。同一组中两类日志可以任意顺序导入，点击「分析」或「检查更新」时统一按 UTC 处理。未重算的检索结果仍对应上次分析。

## 在工作台复现

1. 打开「日志导入」，选「① 应用样例」，点击「导入并校验」。然后选「② Nginx 样例」，再次导入。两次的来源均为 gateway-demo。
2. 点击批次编号检查行号、异常和 SHA-256。「校验副本」重新读取本机副本，摘要变化或不可读时应暂停引用。此操作不能验证上游真实性，也不会自动删除历史记录。
3. 在下方 Nginx 标签筛选 HTTP 502，核对第 3 行。点击任一 gateway-demo 批次的「分析」，打开该来源的 R02，查看 #503 的应用成功记录与网关错误响应。
4. 对照 #504 的两条候选和 #506 的冲突。勾选告警建案，选择事件并引用，记录缺口后预览报告。回到应用事件检索可核对未触发 R02 的 #505，与 #504 共享地址，但账号不同。
5. 试用无请求 ID 的格式时，将 [combined 样本](examples/nginx-combined.txt) 作为 Nginx 日志与 [原版 CSV](examples/vsec-demo.csv) 放在同一个独立来源中。重算后 #107、#109 只显示候选。导入新网关证据前已有的告警和案件保留原有快照。

## 接入契约

- 应用端支持原九列 [审计 CSV](examples/vsec-demo.csv)，或在最后增加 request_id 列，见 [十列样例](examples/gateway-audit.csv)。审计时区仍须显式填写。原事件缺 ID 时，重传带 ID 的同源同事件编号会产生内容冲突，请用新的演练来源做对照。不会从 user_agent、detail 或查询参数猜测 ID。
- 网关端接受 UTF-8 单行 JSON 或标准 combined 访问日志。JSON 使用 [示例文件](examples/nginx-demo.jsonl) 的 time_iso8601、remote_addr、request_method、uri、status、body_bytes_sent，可附加 request_id。时间必须带 Z 或 UTC 偏移量。请求 ID 区分大小写，允许 1 至 128 位 ASCII 字母、数字、下划线、点、冒号和连字符。空值和单个短横线表示缺失。combined 按英文月份和数值偏移解析，不从附加字段读取请求 ID。
- [日志格式示例](examples/nginx-format.conf) 供隔离演示环境参考。应由受信任的网关生成并传递唯一请求 ID，应用再写入审计导出。当前未改动外部业务系统。须先确认链路中的 ID 可信、时钟同步、路径及对象标识一致。参见 [NGINX 日志模块](https://nginx.org/en/docs/http/ngx_http_log_module.html) 与 [内置变量](https://nginx.org/en/docs/http/ngx_http_core_module.html#variables)。
- 支持 POST /api/auth/login、GET /api/videos/{id}/download 和 POST /api/videos/{id}/verify。其他路径记为 OTHER，可检索，不作为已匹配路由。视频 ID 使用字母、数字、下划线、点或连字符。路径不做重写或 URL 解码。仅存标准字段，不把完整 URL、查询字符串、Cookie 或任意头写入关联结果。原始日志副本仍可能含有敏感字段，导入前需脱敏。
- 默认每批最多 20 MiB、20 万条记录，每行最多 16 KiB。网关按来源、去掉换行和 UTF-8 BOM 后的行摘要、同批内相同行的出现序号去重。重导保留每个批次的出处。不同文件中完全相同的独立请求可能被合并，格式变化则可能形成多条记录。保留原件以备核对。

## 判定与证据

| 判定 | 条件和处理 |
|---|---|
| 请求级匹配 | 两侧请求 ID 相等且各自唯一，路由动作和视频对象一致，两个时间戳相差至多 300 秒。代理地址差异单独提示 |
| 候选 | 至少一侧缺少请求 ID，地址、路由动作、视频对象吻合，时间差绝对值不超过 5 秒。登录无需对象。无论候选数量多少均不自动确认 |
| 冲突 | 同一 ID 在任一侧重复，或相同 ID 对应的动作、对象、路由或时间无法核实。不再用弱线索覆盖冲突 |
| 未关联 | 其余情况。双方都有 ID 但值不同的两行不会因同 IP、同对象、时间接近而被关联 |

两个时间阈值均为演练取值。网关记时可能晚于应用写入时间，长传输和时钟偏差会影响判定。计数单位为应用事件，每条最多展示 5 个网关行，保留符合条件的总数，多条候选不可相加。关联结果独立于 R01–R03 的触发与阈值，网关请求不计入应用事件数。

网关快照包含判定依据和原始网关行引用。案件的时间线只读取关联告警冻结的结果，原始应用与网关行都能追溯到批次和文件摘要。迟到证据改变判断时生成新告警版本，旧版标记为历史。人工关联新版本后可并列复查，再补充结论与复核。报告保留 UTC、时间差、状态、响应体字节、批次、行号和 SHA-256，省略结构化请求 ID、原始 IP 和路径。自由文本仍需人工检查。

## 样例标注

| 应用事件 | 预期 | 调查要点 |
|---|---|---|
| 501 | 匹配第 1 行，200 | 8192 字节为网关记录的响应体大小 |
| 502 | 匹配第 2 行，206 | 部分内容。与 501 为同账号不同模拟会话，不能认定为同一会话 |
| 503 | 匹配第 3 行，502 | 应用接受请求，网关返回错误，157 字节可能来自错误页 |
| 504、505 | 各有第 4、5 行两个候选 | 两个账号共用出口，缺少共同请求 ID，无法认定哪次请求对应 499 |
| 506 | 第 6 行冲突 | ID 相同，视频对象不一致 |
| 507 | 未关联 | 第 7 行请求 ID 不同 |

示例中的 exercise-A、B、C 仅是构造数据时的会话标注，算法不读取。任何响应体字节数都不能证明最终接收人、文件完整落地或文件用途。

## CLI 和接口

在项目根目录运行以下命令。此处使用单独的演练库，CLI 每次导入后自动分析。

~~~powershell
$env:SECLOG_DATA = Join-Path $PWD 'var\gateway-exercise'
.venv\Scripts\python.exe backend\cli.py examples\gateway-audit.csv --source gateway-demo --timezone Asia/Shanghai
.venv\Scripts\python.exe backend\cli.py examples\nginx-demo.jsonl --kind nginx --source gateway-demo
Remove-Item Env:SECLOG_DATA
~~~

| HTTP 接口 | 用途 |
|---|---|
| POST /api/imports | multipart 表单 file、source、kind。kind 缺省 audit，必须传 timezone。kind 为 nginx 时采用行内偏移量 |
| GET /api/imports/{id}/integrity | 复算副本 SHA-256，返回 verified、changed 或 unavailable |
| GET /api/gateway | 支持 source、ip、request_id、status、start、end、page、size。refs 列出每个重复来源 |
| POST /api/analyses | JSON 提交 source，响应 correlations 给出 matched、candidate、conflict、unmatched 计数 |
| GET /api/events | 可按 request_id 精确查询。gateway 是当前分析的网关对照列表 |
| GET /api/alerts/{id}、GET /api/cases/{id} | events 内的 gateway 保留告警快照，按 alert_id 区分版本 |

业务 API 需要[登录会话](README.md#接口与命令行)。写入接口沿用 X-SecLog 请求头和同源限制。工作台、CLI 与容器均只做离线批处理。
