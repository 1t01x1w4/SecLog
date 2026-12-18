# SecLog · 应急日志工作台

从 VideoSecureSystem 离线审计 CSV、Nginx 访问日志、Linux SSH 认证日志和 Windows 安全事件开始，核实可观察到的事实，决定哪些告警值得合并调查，再用带事件引用的结论、模拟处置与复核记录生成 Markdown 或独立 HTML 报告。

面向单机单用户的合成数据演练。运行期间无需访问外部服务。不会调用业务系统、阻断访问或更改账号。详见 [方案与开源参照](PLAN.md) 和 [验收记录](VERIFICATION.md)。

## 启动

在项目根目录执行。Windows 推荐 Python 3.12 和 Node.js 24。首次安装依赖需要联网。

~~~powershell
Set-Location E:\Github\SecLog
.\start.ps1 -Setup
~~~

以后运行 `.\start.ps1` 即可，修改前端源码后需先运行 `npm --prefix frontend run build`。浏览器访问 [本机工作台](http://127.0.0.1:8765)，终端 Ctrl+C 停止服务。可用 `.\start.ps1 -Port 8766` 改端口。启动自动执行 Alembic 迁移。

也可单独使用 Docker Compose，避免同时占用同一端口。

~~~powershell
docker compose up --build --wait
docker compose ps
~~~

使用 `docker compose down` 停止，命名卷保留。容器内 /data 和原生模式的 var/ 是相互独立的数据目录。

## Windows 安全事件与四源对照

在「日志导入」选择 Windows 安全事件，导入导出的 EVTX 或 XML。支持 Security 4624 和 4625。已有安装请先停服备份数据目录，再执行 `.\start.ps1 -Setup` 安装依赖并升级至 006。

四源演练可分别导入「① 应用样例」「② Nginx 样例」「③ Windows 样例」「④ SSH 对照」，分析同一来源 gateway-demo。在告警队列勾选当前 R05、R02 建案。点 00:59:50 核对 Windows 记录 808 的跨源候选，再点 01:00:20 对照应用和网关。详见 [接入契约与预期结果](WINDOWS.md)。

## Linux SSH 认证分析

在「日志导入」选择「SSH 认证」，点击「导入并校验」并分析该批次。打开 R04，核实同一主机与来源 IP 的 5 条失败和 1 条成功上下文。传统 syslog 必须填写年份，跨年文件请分批处理。详见 [Linux 接入说明](LINUX.md)。

## 第二阶段 · Nginx 网关对照

日志导入页分别选择「① 应用样例」和「② Nginx 样例」，各导入一次，保持相同来源。分析后在 R02 中选择 #503，核对应用记录和 HTTP 502。查看 [接入契约、判定规则与样例标注](NGINX.md)。

## 三分钟演练

1. 在右上角填写操作人。选择「登录与下载」样例，确认来源 vsec-demo 和 Asia/Shanghai，点击「导入并校验」。批次编号可查看摘要、拒收及冲突原因。重复导入时新增应为 0。
2. 点击批次旁的「分析」更新该来源的告警。队列按 UTC 触发时间倒序排列，可用来源筛选。点击 R01 查看 101–105 的失败记录及上下文 106，点击 R02 核实 107–110。第 106 条不能证明前五次失败属于 U-A。
3. 勾选 R01 和 R02，填标题、负责人、关联依据并建立案件。R03 保持待研判。点击时间线事件查看批次、文件摘要和行号。勾选「引用事件」，追加证据缺口和建议任务，再变更为待补证。
4. 预览报告，核实 4 次请求涉及 3 个不同对象。应用日志无法确认传输完成。导出后与 [手写样本](examples/IR-001.md) 对照。核实自由文本后再分享。
5. 追加结论，可写「无法确认」。变更为待复核，填写操作人和复核记录，再关闭。重开必须填写理由。任务采用追加记录，建议和模拟执行分开显示。记录执行必须有批准、时间、实际结果和复核依据。
6. 回到日志导入，选择「批准归档」，导入并分析。按 [DEMO-42 工单](examples/DEMO-42.md) 核对相应 R02，填写理由后点「确认正常」。重算保留该决定。

## 大文件与增量分析

首次分析或从 005 之前版本升级后的首次分析会分段处理整个来源。补录后点「分析」或「检查更新」，自动核对新记录与受影响的旧记录。选中批次编号后可点「全量重算」。历史告警仍保留原有证据，关联变更后请复核新快照。

本地 CLI 可以加 `--large` 导入单个大文件。此模式的上限为 512 MiB、200 万条，终端只显示统计。仍按原文件保存一个批次、连续行号或 Windows 事件序号和 SHA-256。网页与普通 CLI 继续使用 20 MiB、20 万条的默认限制。下面示例用两份合成样例验证同来源补录，写入独立目录。

~~~powershell
Set-Location E:\Github\SecLog
$previousData = $env:SECLOG_DATA
try {
    $env:SECLOG_DATA = 'var/verification/incremental-example'
    .\.venv\Scripts\python.exe backend\cli.py examples\gateway-audit.csv --large --source example --timezone Asia/Shanghai
    .\.venv\Scripts\python.exe backend\cli.py examples\nginx-demo.jsonl --large --source example --kind nginx
} finally {
    $env:SECLOG_DATA = $previousData
}
~~~

CLI 加 `--full` 可在导入后强制全量分析。API 调用 `POST /api/analyses`，默认只需提交 `{"source":"example"}`，重算时加 `"full":true`。返回的 mode 为 full、incremental 或 unchanged。scanned 表示本次参与关联核对的主事件数，不包含窗口内查询的候选行、网关行或规则组回读。counts 和 correlations 是该来源当前的合计。

升级前请停服备份数据目录，给索引、原件和临时文件预留磁盘空间。高密度来源、超大案件和共享出口会增加磁盘及计算开销。运行方式和实测数据见[百万级验收](VERIFICATION.md)。

首次向空的主事件表或网关表导入至少 2 MiB 文件时，导入器在同一写事务内临时移除定义匹配的部分辅助索引，写完后重建。保留唯一约束、来源游标和自定义索引。追加批次仍直接维护索引。升级会为已有案件生成时间线位置，建案及补充关联时更新该案的位置。

## 案件时间线与报告

在「案件工作台」中用翻页按钮或输入页码跳转，每页 50 条主事件。按 UTC、原事件编号、内部事件编号排序。多条告警引用同一事件时只展示一次，保留全部告警编号，触发角色优先。补充关联可能改变位置，调查历史按事件编号引用证据。

`GET /api/cases/{id}?page=2&size=50` 和 `GET /api/alerts/{id}?page=2&size=50` 返回当页 `events`、总条数 `event_total`、页码 `event_page` 和每页条数 `event_size`。页码从 1 开始，每页 1 至 200 条，默认 50 条，越界返回空数组。早期脚本若直接取详情的 events，请按总条数循环读取。案件详情通过位置索引定位，独立告警详情仍需排序。

在「调查报告」切换到目标案件。超过 50 条主事件时，`report.md?preview=true` 仅显示前 50 条的精简时间线。点击「导出 Markdown」或「导出 HTML」都会下载整案，当前页码不影响内容。两种格式都按约 64 KiB 分段传输，各自保存为一个文件。文件名形如 IR-004.html，使用浏览器离线打开即可。打印样式按 A4 横向排版。报告内嵌样式，不包含 JavaScript、外部字体或远程图片。

HTML 按下载时的案件状态生成，时间线统一使用 UTC。报告保留告警版本与历史标记、原始批次位置、文件 SHA-256、候选和冲突依据。两种格式共用脱敏逻辑。导出前请核对所选案件，分享前请人工复查报告中的自由文本和事件编号。

服务启动后也可通过 API 下载。以下示例读取编号 1 的已有案件。

~~~powershell
Set-Location E:\Github\SecLog
Invoke-WebRequest 'http://127.0.0.1:8765/api/cases/1/report.html' -OutFile '.\var\IR-001.html'
~~~

## 命令行与 API

命令行使用同一套解析、存储与规则逻辑。下列操作会在本地库新增样例批次。

~~~powershell
Set-Location E:\Github\SecLog
.venv\Scripts\python.exe backend\cli.py examples\vsec-demo.csv --source vsec-demo --timezone Asia/Shanghai
~~~

HTTP 路由见 [接口清单](PLAN.md)。写入需固定 Content-Length 和请求头 `X-SecLog: 1`。导入表单字段为 file、source、kind，应用和 Linux 另需 timezone。查询示例要求服务已启动。

~~~powershell
$base = 'http://127.0.0.1:8765/api'
Invoke-RestMethod "$base/imports"
Invoke-RestMethod "$base/events?source=vsec-demo&action=DOWNLOAD&page=1&size=15"
Invoke-RestMethod "$base/alerts?source=vsec-demo&history=true"
Invoke-RestMethod "$base/cases"
~~~

事件和告警列表使用 items、total 返回分页结果，时间范围 start、end 需带时区。批次异常见 `GET /api/imports/{id}/issues?page=1`。补充关联用 `POST /api/cases/{id}/alerts`，提交 alert_ids、author 和 reason。完整调用样例在 [接口测试](backend/tests/test_api.py)。

## 安全与运维边界

- 仅在受信任的单人设备上运行，保持回环绑定。操作人可编辑，缺少身份认证、角色隔离和防篡改审计。请求来源检查不能防止本机其他进程访问。不要做公网转发或对接生产库。
- 接受 UTF-8 审计 CSV（可选 request_id 末列）、Nginx JSON Lines / combined 以及 Linux SSH 认证文本，每条记录一行。来源实例的原始时区必须已知。默认文件上限 20 MiB，单批最多 20 万条，单行 16 KiB。Windows EVTX 和 XML 也受文件大小和记录数限制，按事件序号定位。拒收与冲突不参与检测。原始文件包括坏行和明细，会明文保留在本地。
- 原生数据目录默认为 var/，可在启动前设置 SECLOG_DATA 到受限路径。停止服务后将数据库和原始文件一起备份及恢复。没有自动清理策略，需自行安排留存和删除。报告按需生成，下载文件由浏览器管理。
- 在报告中按本次导出替换账号、IP 和对象，保留来源、原事件 ID、时间、人员标签和调查文本。自动替换无法覆盖所有敏感内容。文件摘要只能用于比对副本。
- 增量检查按来源记录处理进度，仅支持通过导入流程追加事件。直接改库或删除事件会破坏进度和快照的一致性。SQLite 单写事务仍需串行等待。整案导出先汇总统计与脱敏词，再逐行生成。大量不同标识会占用临时磁盘。下载期间读事务可能延迟写入。超大 HTML 文件离线打开时，浏览器仍需为整份文档分配内存。建议优先导出 Markdown。

## 代码入口

| 位置 | 职责 |
|---|---|
| backend/app/ingest.py、streaming.py、batches.py、bulk.py | 分段读取、校验、时区、批次写入与去重 |
| backend/app/analysis.py | 来源进度、补录影响范围、分段关联和事务内更新 |
| backend/app/nginx.py、correlation.py | 网关解析入库、请求对照、候选判定和证据回查 |
| backend/app/linux_auth.py | Linux SSH 认证结果、时间校验及合成事件 ID |
| backend/app/windows.py | Windows 安全日志 EVTX 和 XML 的解析、校验及去重标识 |
| backend/app/peers.py | 跨源候选检索、数量统计与快照回查 |
| backend/app/detection.py | 无数据库依赖的五条规则及滑动窗口 |
| backend/app/db.py、backend/migrations | SQLite、事务和模式版本 |
| backend/app/evidence.py、cases.py | 证据引用、关联、研判与状态转换 |
| backend/app/snapshots.py | 批量保存新快照，复用既有告警，更新变化的关联 |
| backend/app/reports.py、report_data.py、report.*.j2 | 整案统计、脱敏和 Markdown、HTML 分段导出 |
| backend/app/main.py、api.py | 本机请求限制、路由和静态资源 |
| frontend/src | 四个业务视图、公用证据时间线与 API 类型 |
