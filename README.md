<p align="center"><img src="frontend/public/shield.svg" width="68" alt="SecLog"></p>
<h1 align="center">SecLog · 应急日志响应工作台</h1>

<p align="center">在本机对照应用、网关和主机日志，把可核实的事件整理成一份带证据引用的调查报告。</p>

<p align="center">
  <a href="https://github.com/1t01x1w4/SecLog/actions/workflows/check.yml"><img alt="持续集成" src="https://github.com/1t01x1w4/SecLog/actions/workflows/check.yml/badge.svg?branch=main"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white">
  <img alt="Vue 3" src="https://img.shields.io/badge/Vue-3-42B883?logo=vuedotjs&amp;logoColor=white">
  <img alt="SQLite WAL" src="https://img.shields.io/badge/SQLite-WAL-154968?logo=sqlite&amp;logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&amp;logoColor=white">
</p>

<p align="center">
  <a href="#快速启动">快速启动</a> · <a href="#三分钟演练">三分钟演练</a> · <a href="#实测截图">实测截图</a> · <a href="#规则与权限">规则与权限</a> · <a href="PLAN.md">架构与路线</a> · <a href="VERIFICATION.md">性能实测</a>
</p>

![SecLog 实测安全态势，按来源查看告警、网关关联、日志构成和案件状态](docs/images/overview.png)

## 能查清什么

**应用记录了下载成功，文件真的传完了吗？** 在仓库自带的样例里，[应用事件 503](examples/gateway-audit.csv) 显示 `DOWNLOAD SUCCESS`。[Nginx 第 3 行](examples/nginx-demo.jsonl) 有相同的 `req-503`，却只返回 HTTP 502 和 157 字节。调查员可以把两条记录放进同一条时间线，标明“应用接受了请求，无法确认文件传输完成”，再列出需要补查的证据。

| 调查环节 | 可以做什么 |
| --- | --- |
| 接入与校验 | 导入 VideoSecureSystem 审计 CSV、[Nginx](NGINX.md)、[Linux SSH](LINUX.md) 和 [Windows 安全事件](WINDOWS.md)，核对文件摘要、原始位置、重复和拒收原因 |
| 发现与研判 | 按来源查看安全态势，从待研判数量打开筛选后的告警，核对规则触发条件和上下文 |
| 关联与建案 | 区分请求级匹配、候选、冲突和未关联，引用原始事件，记录调查结论、证据缺口、模拟处置和复核 |
| 导出与追溯 | 分页回看案件，导出脱敏 Markdown、离线 HTML 或带目录的分页 ZIP，保留原始批次、规则版本和历史告警 |
| 本机协作 | 管理账号与角色、配置规则、提交后台分析、查看任务结果和操作审计 |

适合在受信任的单机环境做离线应急演练。示例与截图均使用合成数据。安装完成后，工作台无需外部服务，不会自动封禁账号或修改业务系统。

## 快速启动

### Windows PowerShell

准备 Git、Python 3.12 和 Node.js 24。首次安装依赖需要联网。

~~~powershell
git clone https://github.com/1t01x1w4/SecLog.git
Set-Location SecLog
.\start.ps1 -Setup
~~~

打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)，输入启动终端显示的 **setup code**，自定管理员账号和 12 至 128 个字符的口令。没有默认账号或口令。仅空账号库会生成初始化码，重启后以新码为准。不要公开初始化日志。

之后运行 `.\start.ps1`，按 Ctrl+C 停止。可用 `.\start.ps1 -Port 8766` 改端口。

> **从旧版升级**　先停服备份整个数据目录（默认 `var/`），更新代码后运行 `.\start.ps1 -Setup`。安装脚本会重建前端资源，首次启动会自动迁移到 015。从 014 升级保留既有告警和短词索引，无需重建。更早版本会回填调查历史计数，并在支持 FTS5 trigram 的 SQLite 上建立索引。大案升级请给索引和迁移期间的 WAL 预留空间。已有账号保留，只有空账号库需要初始化管理员。从 008 至 014 升级会保留案件授权和审计链。从更早的版本升级时，旧案件默认仅管理员可见，请在案件工作台重新分配权限，历史审计以当时内容建立校验基线。接入脚本请同步改用登录会话。

### Docker Compose

在仓库根目录执行，避免与原生启动方式占用同一端口。

~~~powershell
docker compose up --build --wait
docker compose logs seclog
~~~

从容器日志读取首次初始化码，打开同一本机地址。使用 `docker compose down` 停止并保留命名卷。容器的 `/data` 与原生模式的 `var/` 相互独立。

## 三分钟演练

1. 以管理员或分析员登录，在「日志导入」选择「登录与下载」样例，确认来源 vsec-demo 和 Asia/Shanghai，点击「导入并校验」。批次编号可查看摘要、拒收及冲突原因。重复导入时新增应为 0。
2. 点击批次旁的「分析」提交后台任务。停留在任务页，成功后自动进入告警队列。队列按 UTC 触发时间倒序排列，可用来源筛选。点击 R01 查看 101–105 的失败记录及上下文 106，点击 R02 核实 107–110。第 106 条不能证明前五次失败属于 U-A。
3. 勾选 R01 和 R02，填标题、负责人、关联依据并建立案件。R03 保持待研判。点击时间线事件查看批次、文件摘要和行号。勾选「引用事件」，追加证据缺口和建议任务，再变更为待补证。
4. 预览报告，核实 4 次请求涉及 3 个不同对象。应用日志无法确认传输完成。导出后与 [手写样本](examples/IR-001.md) 对照。核实自由文本后再分享。
5. 追加结论，可写「无法确认」。变更为待复核，追加复核记录，再关闭。重开必须填写理由。任务采用追加记录，建议和模拟执行分开显示。记录执行必须有批准、时间、实际结果和复核依据。
6. 回到日志导入，选择「批准归档」，导入并分析。按 [DEMO-42 工单](examples/DEMO-42.md) 核对相应 R02，填写理由后点「确认正常」。重算保留该决定。

## 实测截图

以下界面由 [Playwright 演练脚本](backend/smoke.py) 在独立数据库中运行 Chrome 实际截取。首页统计覆盖全部演练批次，包含用于验证时间线分页的 105 条记录。只导入网关样例时，请切到 `gateway-demo` 核对结果。

| 规则管理 · 调整多对象下载阈值 | 分析任务 · 对照增量与全量结果 |
| --- | --- |
| ![配置 R02](docs/images/rules.png) | ![任务状态与核对条数](docs/images/jobs.png) |
| **用户权限 · 分配本机角色** | **操作审计 · 核对操作者与结果** |
| ![用户权限](docs/images/accounts.png) | ![操作审计](docs/images/audit.png) |

<details>
<summary>展开查看四源案件与离线 HTML 报告</summary>

Windows 成功登录事件 808 附近同时出现 SSH 认证和应用下载。相同出口地址只提供调查线索，需要进一步核对主机和会话。

![四源案件中的 Windows 事件与跨源候选](docs/images/windows.png)

同一案件导出的 HTML 文件可直接离线打开。报告列出 2 条告警快照、12 条主事件和 4 个文件批次。

![离线打开的 IR-004 报告](docs/images/html.png)

</details>

## 四源演练

### Windows 安全事件与四源对照

在「日志导入」选择 Windows 安全事件，导入导出的 EVTX 或 XML。支持 Security 4624 和 4625。

四源演练可分别导入「① 应用样例」「② Nginx 样例」「③ Windows 样例」「④ SSH 对照」，分析同一来源 gateway-demo。在告警队列勾选当前 R05、R02 建案。点 00:59:50 核对 Windows 记录 808 的跨源候选，再点 01:00:20 对照应用和网关。详见 [接入契约与预期结果](WINDOWS.md)。

### Linux SSH 认证分析

在「日志导入」选择「SSH 认证」，点击「导入并校验」并分析该批次。打开 R04，核实同一主机与来源 IP 的 5 条失败和 1 条成功上下文。传统 syslog 必须填写年份，跨年文件请分批处理。详见 [Linux 接入说明](LINUX.md)。

### Nginx 网关对照

日志导入页分别选择「① 应用样例」和「② Nginx 样例」，各导入一次，保持相同来源。分析后在 R02 中选择 #503，核对应用记录和 HTTP 502。查看 [接入契约、判定规则与样例标注](NGINX.md)。

## 规则与权限

| 权限 | 只读用户 | 分析员 | 管理员 |
| --- | :---: | :---: | :---: |
| 查看共享原始日志、未建案告警、规则与任务 | ✓ | ✓ | ✓ |
| 查看案件、关联告警和下载报告 | 按授权 | 按授权 | 全部 |
| 导入、提交分析、重试任务、研判与建案 | — | ✓ | ✓ |
| 追加调查记录、关联告警、复核和变更案件状态 | — | 可编辑的案件 | 全部 |
| 配置规则、管理账号和案件授权、校验操作审计 | — | — | ✓ |

- **账号**　管理员在「用户权限」创建账号、分配角色或停用账号。点击右上角自己的账号可修改口令。修改口令、保存角色或停用账号会撤销该用户的会话。会话有效期 8 小时，单个账号在 5 分钟内验证失败 5 次会暂时限流。
- **规则**　R01 应用登录、R04 SSH 和 R05 Windows 默认在 5 分钟内累计 5 次失败触发。R02 默认在 10 分钟内请求 3 个不同对象触发。管理员可调整窗口（1 至 1,440 分钟）、阈值（1 至 10,000）和启用状态。R03 文件校验失败按单条触发，仅可启停。
- **版本**　保存规则会创建全局新版本。到「分析任务」逐一选择标为“待分析”的来源提交任务。下次分析自动全量重算该来源，此前仍可看到上次结果。已建案件继续引用原快照，旧页面并发保存会提示刷新。
- **任务**　同一来源仅允许一个排队中或运行中的任务。离开页面后分析继续执行，可回看最近 50 项。失败时回滚并允许重试。重启服务会恢复未完成任务，执行前重新检查提交者权限。
- **审计**　按账号查询登录、账号变更、规则修改、导入、分析、研判、案件流转及报告请求。操作人取自服务端会话。报告请求记录表明有人发起下载或预览，无法证明文件已保存。

### 分配案件权限

1. 管理员打开「案件工作台」，选中案件，展开「案件权限」。分析员创建案件后自动获得编辑权。负责人是展示字段，填写他人姓名不会授权。
2. 对每个账号选择「仅查阅与导出」「可编辑」或「无权限」，点击对应的「保存权限」。只读账号不能授予编辑权。分析员降为只读用户时，已有编辑权限也会降为查阅。
3. 成员刷新页面后可以看到分配的案件。撤销后，新的详情、预览、下载和关联告警请求会返回 404，列表、搜索和态势统计也会隐去对应记录。已交付的数据和已经开始的导出无法撤回。

<details>
<summary>查看案件授权实测截图</summary>

![管理员向演练观察员授予单案查阅与导出权限](docs/images/members.png)

</details>

### 核验操作审计

管理员在「操作审计」点击「校验审计链」，可以对全部记录进行校验，查看数量与链尾。服务端按顺序使用 HMAC-SHA256 绑定前一条校验值、序号、时间、账号、动作、对象和状态。数据库触发器阻止直接修改、删除和覆盖审计行。成功的业务写入与审计在同一事务提交，提交后再同步到独立的 SQLite 归档。

- **备份**　停服后一起保存主库、原件和数据目录内的 `audit-ledger/`，其中 `archive.db` 是审计副本，`key` 是随机密钥，必须限制访问。建议另外保存受保护的异机备份和定期校验得到的记录数、链尾。
- **异常处理**　遇到“归档尚未同步”可待写入结束后复查。服务启动时核对完整链和归档，只补齐签名有效且与已有归档连续的尾部。出现内容不符、主库截断或密钥丢失时，请停服保留现场，核对可信备份，勿删除归档或重建密钥。
- **适用边界**　升级前的历史只能从迁移时建立信任。主库、密钥和归档默认位于同一设备，无法防止掌握全部文件权限的人同时替换三者或回滚整个目录。

### 启用异机归档（可选）

先在异机文件服务器上为本实例准备独立的 SMB 共享或 NFS 挂载目录，在共享内创建空文件 `.seclog-archive` 作为挂载标记。只让服务账号列出、读取和新建分段。请在存储端配置访问控制、传输保护和不可变保留策略（WORM）。审计包含账号、操作对象和结果，分段为明文。密钥、原始证据和 SQLite 文件留在本机。

在启动服务的终端设置绝对路径。未设置时只保留本机归档。

~~~powershell
$env:SECLOG_ARCHIVE_DIR = Read-Host '输入专用共享目录的绝对路径'
.\start.ps1
~~~

**可选卷标识**　将唯一的非敏感标识（1 至 64 个英文字母、数字、点、下划线或连字符）以无 BOM 的 ASCII 写入挂载标记，可带一个行尾换行。启动工作台前设置同值的 `SECLOG_ARCHIVE_ID`，例如 `$env:SECLOG_ARCHIVE_ID = 'audit-east-01'`。同步前、每段写入前及确认前都会检查，用于识别意外挂错的卷。标记可被复制，不能代替存储端身份认证。未配置时兼容原有空标记。

管理员在「操作审计」查看上次确认的记录数和时间，也可点「校验并同步」。`GET /api/audit/replica` 返回状态，同一路径 POST 提交请求。独立线程在启动时及每轮完成 5 分钟后校验已有分段，再追加本地归档中已验证的记录。每个 JSONL 文件最多 1,000 行，文件名使用起止序号。每行依次保存序号、时间、账号、动作、对象、状态和链值。写入后回读确认，程序不覆盖或删除文件。

- 共享不可用时业务仍能写入。I/O 异常按 5、10、20 秒逐步退避，最长间隔 300 秒。卷标识错误、缺段、已确认尾部消失、半写文件和内容不一致会暂停自动重试，排查后手动点击「校验并同步」。重启后重新核验，已确认条数从本机归档读取。保留现场，核对本地链及受保护的副本后再恢复。挂载权限、网络超时和保留期由部署环境管理。
- 定期通过「校验审计链」把本机可信的记录数和链尾另存到受保护的位置。等待异机确认数达到该记录数后，可将分段副本带到可信机器离线复核。以下命令只读取分段和本地 `var/audit-ledger/key`，不会打开数据库。成功返回当前记录数与链尾，失败退出码为 1。校验点之后的完整尾段若丢失，离线核验无法仅凭旧校验点发现。

~~~powershell
$copy = Read-Host '归档副本目录'
$count = Read-Host '已独立保存的记录数'
$head = Read-Host '该记录数对应的链尾'
.\.venv\Scripts\python.exe backend/verify_archive.py $copy --data var --count $count --head $head
~~~

### 异机审计归档恢复

[专用卷验收手册](ARCHIVE.md)包含隔离恢复演练、可选的人工断连步骤、五项不可变存储权限检查及结果判读。请使用独立的测试卷，勿对生产分段执行修改测试。

先停服、保留故障现场和完整冷备份，在隔离的恢复目录演练。需要该实例的 `seclog.db`、受保护的原始 `audit-ledger/key` 以及独立留存的可信记录数和链尾。两种模式默认只演练，核对输出和目标路径后，使用相同参数加 `--apply` 才会写入目标。若恢复时使用的校验点比实际归档旧，无法仅凭该校验点排除其后整个尾段丢失的可能，应优先使用独立保存的最新校验点。

| 遇到的情况 | 恢复方式 |
| --- | --- |
| 共享暂时断开 | 恢复挂载后在「操作审计」点击「校验并同步」，服务会核验已有分段并补齐尾部 |
| 本机 `archive.db` 丢失或损坏 | 用 `restore` 从异机分段重建。恢复目录应包含完整主库和密钥，不要将故障归档或它的事务文件放入该目录 |
| 共享卷丢失、缺段或半写 | 用 `reseed` 从已核验的本机主库和归档重新生成，目标必须是仅含 `.seclog-archive` 标记的新共享目录 |
| 主库缺失、记录分叉或密钥不可用 | 停止恢复，核对可信备份。审计分段不能复原账号、案件、业务记录或日志原件 |

~~~powershell
$data = Read-Host '隔离的停服数据目录'
$count = Read-Host '可信记录数'
$head = Read-Host '对应的可信链尾'
$copy = Read-Host '异机分段副本目录'
.\.venv\Scripts\python.exe backend/restore_archive.py restore $copy --data $data --count $count --head $head
~~~

`restore` 要求异机副本至少覆盖所提供的可信记录数。它逐条核验分段和主库签名，相同前缀之后只接受主库中签名连续的尾部。输出中的 `remote` 是已核对的异机记录数，`from_primary` 是从主库补齐的条数。正式恢复会在本机临时库通过完整性检查后，用同卷硬链接独占创建 `audit-ledger/archive.db`，文件系统需支持硬链接。现有目标不会被替换。

若要重建共享卷，使用下列演练命令。此时 `$data` 必须包含完好的本机归档。

~~~powershell
$newShare = Read-Host '仅有挂载标记的新共享绝对路径'
.\.venv\Scripts\python.exe backend/restore_archive.py reseed $newShare --data $data --count $count --head $head
~~~

`reseed` 正式执行后会回读分段并核对整条链。中途失败请保留残卷，换用空目录重试。确认新卷的存储端不可变策略、权限与传输保护后，再调整 `SECLOG_ARCHIVE_DIR`。恢复后启动服务，执行「校验审计链」和「校验并同步」，确认异机进度追平且没有异常。

## 大文件与增量分析

**并发写入**　同一实例同时最多放行 10 个 POST 请求，超出的请求在进入同步处理前异步等待。写事务按到达队列的顺序进入，提交或回滚后即交给下一位。读请求不进入写入队列。后台计算在分批处理时可短暂让出时间。业务提交后，本机归档只等当前队尾的写事务结束，最多等 50 ms，随后合并核验并同步落盘。空队列无需等待，后来加入的写请求不会延长本次等待。该等待上限不包括磁盘 I/O。实际归档完成后才更新已同步序号。异机同步继续由独立线程执行。

**后台分代发布**　任务把变更分批写入，切换前查询仍显示上一代，新告警也不会提前出现在历史列表。切换时一起提交来源进度、任务状态和审计。任务结果中的 `generation` 为发布该代的任务编号，未变化的检查沿用原编号，旧版和同步分析结果可能没有编号。`write_ms` 记录本轮后台结果从开始分批写入到最后一批提交的时间，包含这一阶段的排队和检查点开销。分批发布期间仍能保存调查记录，同步分析遇到正在发布的任务会返回 409，请稍后重试。

首次分析或从 005 之前版本升级后的首次分析会分段处理整个来源。补录后点「分析」或「检查更新」，自动核对新记录与受影响的旧记录。选中批次编号后可点「全量重算」。历史告警仍保留原有证据，关联变更后请复核新快照。

**发布与前台写入**　批量大小根据每批 SQL 执行和提交的总耗时调整。后台任务计算、发布与清理期间，工作连接和新借出的连接暂停自动检查点。工作连接在首批写入前、发布期间、剩余批次写完时以及正常完成清理后，在写锁外执行 SQLite 被动检查点。长读快照会阻止旧页回收，后台不会等待其结束。

发布期间每四批执行一次被动检查点，大型历史索引累计插入至少 512 条时提前执行。批次之间的检查点开始前，后台最多等前台写入和归档结束 40 ms。发布批次之间，若前台仍在写入或同步归档，后台通常每次最多让行 8 ms。若队首已等待或执行至少 150 ms，或最近一秒有同样耗时的前台请求完成，且仍有前台写入，改为最多让行 40 ms。此时若还积压至少 16,384 个 WAL 帧，可暂停 80 ms。前台写入达到 500 ms 后，下一批发布最多让出 200 ms 给磁盘恢复。同一批慢写共享恢复时间，两种等待取较大值。上述时间用于调度后台写入，不能保证单次请求在指定时间内完成。

015 之后创建的规则版本，内部索引键加上版本记录编号前缀，避免切换版本时反复改写分散的历史索引页。仅当本次新增告警属于同一个尚未写入的版本区间时，才按普通批量发布。API 和 `public_alerts` 视图仍提供原始指纹。直接读 SQLite 的脚本如需比对指纹，请使用该视图。已有规则版本按升级前的方式查找和保存告警。

已有告警的最大编号达到 50,000 后，涉及旧索引区间或多个版本的新增告警从每批 256 条起步，按实际写入与提交耗时在 128 至 768 条之间调整，有前台请求时下一批最多 384 条，前台出现慢写时最多 256 条。每批先在写锁外预读指纹与快照唯一索引，再由插入语句检查唯一性。后台任务结果中的 `max_batch_ms` 按结果表给出单批写入与主库提交的最大毫秒数，不含排队、预读和检查点。`checkpoint_ms` 和 `max_checkpoint_ms` 分别记录发布阶段被动检查点的累计和单次最大耗时，单位为毫秒。

结束后发布连接恢复原有检查点设置，池中连接下次借出时恢复。保留事务同步级别。后台任务从计算开始就使用独立连接，主库页缓存预算 24 MiB，临时表页缓存预算 8 MiB。大表仍可写入磁盘，普通请求的主库缓存预算仍为每连接 8 MiB。长时间生成报告等读事务可能推迟检查点，请预留 WAL 和临时文件空间。

本地 CLI 可以加 `--large` 导入单个大文件。此模式的上限为 512 MiB、200 万条，终端只显示统计。仍按原文件保存一个批次、连续行号或 Windows 事件序号和 SHA-256。网页与普通 CLI 继续使用 20 MiB、20 万条的默认限制。下面示例用两份合成样例验证同来源补录，写入独立目录。

~~~powershell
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

### 筛选调查历史与定位证据

1. 在「案件工作台」选中案件，在「调查历史」填写关键词、类型或完整记录人账号。展开「日期与引用条件」可按 UTC 起止日、引用状态和原事件编号筛选。点击「筛选记录」，条件同时生效。
2. 输入调查记录编号（例如报告中的 `#14` 填 `14`），点击「定位记录」。工作台跳到该记录在当前条件下所在的页并高亮，可向前或向后翻页。若当前条件排除了目标，请清空筛选再定位。
3. 在有引用的记录上点击「查看引用事件」，自动打开对应时间线页，选中并滚动到原事件。未提交的笔记仍在，保存前请核对当前所选事件。切换案件后筛选条件会重置。

![定位筛选后的调查笔记](docs/images/history.png)

**案件详情与翻页**　案件详情及保存、流转、关联后的响应中，`alerts` 和 `entries` 各自只返回编号最大的 25 条，页内编号升序。总数见 `alert_count`、`entry_count`。工作台按编号倒序展示，两区可以独立点「更早」「较新」。时间线翻页不会清掉历史页或未提交的笔记，保存后回到最新记录。结案校验、整案导出均覆盖全部历史。

接入脚本如需遍历全部历史，从 `GET /api/cases/{id}/history/entries?size=100` 或 `GET /api/cases/{id}/history/alerts?size=100` 开始，读取 `items`。将每次响应的 `next_before` 作为下一次的 `before`，空值表示已到最早记录。每页默认 25 条，范围 1 至 200。每次请求重新检查案件权限。跨请求读取期间新增的高编号记录需从首页重新获取。只翻时间线可用 `GET /api/cases/{id}/timeline?page=2&size=50`。

在「案件工作台」中用翻页按钮或输入页码跳转，每页 50 条主事件。按 UTC、原事件编号、内部事件编号排序。多条告警引用同一事件时只展示一次，保留全部告警编号，触发角色优先。补充关联可能改变位置，调查历史按事件编号引用证据。

`GET /api/cases/{id}?page=2&size=50` 和 `GET /api/alerts/{id}?page=2&size=50` 返回当页 `events`、总条数 `event_total`、页码 `event_page` 和每页条数 `event_size`。页码从 1 开始，每页 1 至 200 条，默认 50 条，越界返回空数组。早期脚本若直接取详情的 events，请按总条数循环读取。案件详情通过位置索引定位，独立告警详情仍需排序。

**调查历史接口**　`GET /api/cases/{id}/history/entries` 继续返回页内升序的 `items`。筛选和计数限定在当前有权访问的案件内，工作台按编号倒序展示。API 的筛选字段如下。

| 参数 | 语义 |
| --- | --- |
| `kind`、`author` | 记录类型、完整记录人账号，精确匹配 |
| `q` | 正文或任务字段值中的连续文字，最长 120 字符，英文 ASCII 不区分大小写，百分号和下划线按原字符匹配 |
| `start`、`end` | UTC 记录日期，格式为 YYYY-MM-DD，包含所选两日 |
| `cited`、`source_event_id` | 是否引用证据（true / false）、原事件编号精确值 |
| `locate` | 调查记录编号，返回所在页。在该案及筛选条件下查无记录时返回 404 |
| `before`、`after`、`through` | 分别取更早或较新的匹配记录，`through` 固定本次浏览的最大记录编号 |

首次查询或定位会返回 `total` 和 `page`。翻页时保持原筛选和页大小，传回 `through`，用 `next_before` 作为 `before`，或用 `next_after` 作为 `after`。两个方向与 `locate` 三者只选其一。重新筛选后才会纳入其他人后续追加的高编号记录。经代理部署时请避免将含调查文本的查询参数写入访问日志。

`GET /api/cases/{id}/entries/{entry_id}/timeline?size=50` 会重新校验案件和记录归属，返回时间线页及选中事件的内部编号 `focus_id`。记录没有引用时返回 404。

**调查历史全文检索**　`q` 的含义仍是连续文字。至少三个字符的关键词优先通过 SQLite FTS5 trigram 在指定案件内查候选，再逐字段核实。可以直接输入中文、引号、百分号或任务编号，搜索框不解析布尔表达式。数据库触发器在同一事务中维护索引和案件记录数。单个汉字和连续两个汉字使用按案件区分的短词索引。其他不足三个字符的查询仍按案件扫描。仅搜单字或双字汉字时，可直接从该案索引统计命中记录数，同一条记录只计一次。对三个及以上字符的纯关键词搜索，抽查首尾各最多 32 条，若两端各命中至少 28 条，改用扫描减少常见词查询开销。高频词可配合类型、日期等条件缩小范围。

若迁移时 SQLite 缺少 FTS5 或 trigram，继续使用原有扫描路径。已建索引的数据库请保持部署环境支持同一扩展。请通过 SecLog 写入调查记录。015 的触发器直接读取变更行，使用服务注册的 `han_terms` 函数。每个数据库连接最多缓存 128 组短文本分词结果，按案件和汉字片段区分，长于 128 个字符的文本不进入缓存。索引增加写入量和磁盘占用，百万条合成记录的空间、批量写入和查询对照见[验收记录](VERIFICATION.md)。

### 调查报告

在「调查报告」切换到目标案件。主事件、告警或调查记录任一超过 50 条时，`report.md?preview=true` 仅显示最多 50 条主事件的精简时间线。点击「导出 Markdown」或「导出 HTML」都会下载整案，当前页码不影响内容。两种格式都按约 64 KiB 分段传输，各自保存为一个文件。文件名形如 IR-004.html，使用浏览器离线打开即可。打印样式按 A4 横向排版。报告内嵌样式，不包含 JavaScript、外部字体或远程图片。

**生成与传输**　主事件、告警或调查记录任一达到 4,096 条时，权限和请求审计检查完成后先发送案件编号和三项计数。ZIP 首个文件是 `overview.txt`，HTML 将概览写入页面描述，Markdown 在开头展示概览。标题、人员和正文在脱敏统计完成后才生成。小报告仍先生成完整文件再发送。

每个实例最多同时生成 3 份报告。每份报告使用一个读快照，生成线程独立写入缓冲文件，客户端可同步读取已写入的部分，每块最多 64 KiB。生成完成即释放快照，无需等待慢客户端下载。每个输出段最多 8 MiB，超过 1 MiB 才写入临时文件。每段读完立即关闭并归还配额。发送概览后仍可能有较长的统计等待，请留意代理空闲超时。若生成中断，传输会异常结束，丢弃残件并重新下载。

**临时空间**　每个服务进程统一计算脱敏统计库和未读输出的预算。可在启动前设置以下环境变量，Compose 亦支持。输出临时文件优先使用 `SQLITE_TMPDIR`（容器默认 `/data`），否则使用系统临时目录。请确保存储卷受访问控制。

| 变量 | 默认值 | 含义 |
| --- | ---: | --- |
| `SECLOG_REPORT_TEMP_MIB` | 2048 | 报告共用预算，单位 MiB，最低 32。每个正在生成的报告预留四分之一，限制其 SQLite 统计库页数。输出转存时每段预留 8 MiB |
| `SECLOG_REPORT_RESERVE_MIB` | 256 | 分配时要求额外保留的可用空间，单位 MiB，最低 0 |

预留值按上限计算，实际占用通常更低。不含业务数据库、WAL、客户端文件和其他程序的写入。每次申请还要检查当前卷剩余空间。申请失败时不占着快照等待其他下载，发送前返回 HTTP 507，已经开始的传输会中断。等待其他下载结束或释放空间后重试。若单案统计库触及页数上限，需增加预算再重启服务。

**大型案件**　选择「导出分页报告 ZIP」或下载 `GET /api/cases/{id}/report.zip`。完整解压到独立目录后打开 `index.html`，展开页码范围可直达指定记录。时间线、Windows 安全事件、Nginx 证据和跨源候选分别分页，每页最多 500 条，共用同一读快照和脱敏代号。页首和页尾均可翻页或返回目录。告警与调查记录各自不超过 500 条时仍在首页展示。超过阈值的类别独立分卷，按编号顺序分页，保留历史快照标记、任务结果与复核依据。任一类别超过 50 页后，先按记录范围选择一组，再点击具体页码。文件摘要仍在首页。分享时应保留整个目录结构。

<details>
<summary>查看离线目录实测截图（25,051 条告警和 25,051 条调查记录）</summary>

![分页调查报告的证据目录和页码范围](docs/images/paged-index.png)

</details>

HTML 按下载时的案件状态生成，时间线统一使用 UTC。报告保留告警版本与历史标记、原始批次位置、文件 SHA-256、候选和冲突依据。两种格式共用脱敏逻辑。导出前请核对所选案件，分享前请人工复查报告中的自由文本和事件编号。

## 接口与命令行

[接口清单](PLAN.md) · [认证与任务测试](backend/tests/test_operations.py) · [调查流程测试](backend/tests/test_api.py)

先在浏览器完成管理员初始化。业务 API 要求登录会话。POST 使用固定 Content-Length 和请求头 `X-SecLog: 1`。以下示例在本机登录，查询态势后退出，需在项目根目录安装开发依赖。

~~~python
from getpass import getpass
import httpx2

with httpx2.Client(base_url="http://127.0.0.1:8765/api/", headers={"X-SecLog": "1"}) as client:
    login = client.post("login", json={"name": input("账号 > "), "password": getpass("口令 > ")})
    login.raise_for_status()
    try:
        result = client.get("overview", params={"source": "gateway-demo"})
        result.raise_for_status()
        print(result.json()["links"])
    finally:
        client.post("logout", json={}).raise_for_status()
~~~

- `POST /api/imports` 使用 multipart 表单 file、source、kind，应用和 Linux 日志另需 timezone，传统 syslog 还需 year。
- `POST /api/jobs` 提交 `{"source":"gateway-demo"}`，返回 202 和任务编号。轮询 `GET /api/jobs/{id}` 查看 queued、running、done 或 failed。设置 `"full":true` 强制全量分析。
- 管理员通过 `GET /api/cases/{id}/members` 查看授权，通过同一路径 POST 提交 `{"username":"alice","permission":"read"}`，权限值为 read、edit、remove。全量校验使用 `GET /api/audit/integrity`，请检查返回体中的 `valid`。
- `GET /api/events` 和 `GET /api/alerts` 返回 items、total，筛选时间 start 和 end 需带时区。旧版案件接口仍接受 author 字段，记录时使用登录账号。
- `backend/cli.py` 直接使用本机数据目录，成功导入和分析以 `[CLI]` 记入审计。它依赖操作系统文件权限，不使用浏览器会话。请限制对数据目录的访问。

## 安全与运维边界

- 只在受信任设备上运行，保持回环绑定和单个服务进程。案件权限保护案件内容、关联告警和报告。原始日志、批次、来源统计和任务结果仍在本机账号间共享，暂不支持按来源隔离或自动清理。不要转发到公网。
- 使用随机盐和 scrypt 保存口令校验值。会话 Cookie 设置 HttpOnly 和 SameSite=Strict，数据库只保存令牌摘要。请保护终端日志、数据目录和备份，避免让无关人员接触初始化码。
- 原件、坏行和调查明细会明文保留在本机。可用 `SECLOG_DATA` 设置独立受限目录。停止服务后一起备份数据库、WAL 相关文件和原件。文件 SHA-256 用于核对副本。
- 仅通过导入流程追加事件。直接改库会破坏进度和快照。后台分析在 WAL 读快照上用临时表计算，发布时复查来源、规则与提交人权限。若输入已变，请重新提交。后台发布分批使用短写事务，首次旧数据补全、导入、同步 API 和 CLI 分析仍可能长时间持有写锁。请为临时表、上一代变更记录和 WAL 预留磁盘。异常中断后，先重启工作台完成恢复，再使用 CLI。后台任务由进程内单个工作线程执行，不支持多进程共享任务库。
- 导出时替换账号、IP 和对象，来源、原事件 ID、人员标签和调查文本仍可能包含敏感信息。分享前务必人工复查。大案导出会使用临时磁盘，长读事务可能使 WAL 增长。浏览器打开超大 HTML 需要额外内存，建议优先导出分页报告。

## 本地验证

完成 Windows 安装后，在项目根目录执行。脚本使用临时数据库，浏览器截图写入 `var/verification/`。

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r backend/dev.txt
.\.venv\Scripts\ruff.exe check backend
.\.venv\Scripts\ruff.exe format --check backend
npm --prefix frontend run build
Push-Location backend
try { ..\.venv\Scripts\python.exe -m pytest -q } finally { Pop-Location }
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe backend/smoke.py
~~~

### 持续并发验收

在项目根目录单独运行以下命令。测试创建独立临时库，默认使用 5 万条四源样本，持续 10 分钟。8 个写入线程分别向同一案件追加笔记，3 个读取线程查看历史与已发布代次，后台不断切换 R02 规则版本并做全量分析。每个客户端请求结束后间隔 40 ms。到期时等当前代次完成，然后检查笔记与审计一一对应、任务状态、主库完整性、外键、审计链和本机副本。

~~~powershell
.\.venv\Scripts\python.exe backend/stability_benchmark.py --size 50000 --seconds 600 --writers 8 --readers 3
~~~

要同时模拟慢速报告下载，可增加 `--report-seconds`。脚本用单独连接读取真实分页 ZIP，收到第一块后暂停消费，随后读完整个报告，校验同一快照的代次、调查条数和各分卷内容。统计跨过的发布和新增记录，测试结束时确认 WAL 可回填。需要给临时目录预留足够磁盘空间。若指定时间内未与发布及编辑重叠，验收会失败。默认与工作台使用相同的分段传输策略。加上 `--pin-report` 可模拟下载期间仍持有读快照的对照场景。

~~~powershell
.\.venv\Scripts\python.exe backend/stability_benchmark.py --size 50000 --seconds 600 --writers 8 --readers 3 --report-seconds 12
.\.venv\Scripts\python.exe backend/history_benchmark.py --size 1000000 --repeats 3
~~~

第二条命令在单个案件内写入百万条合成调查记录，测量中文关键词、任务字段、无结果、高频词以及按编号定位的查询中位数。加 `--varied` 为每条记录附加变化的汉字，单独测试分词缓存未命中的情况。

要测试同一磁盘的数据库争用，可在命令末尾追加 `--disk-mib-s 12`。单独的 SQLite 库在同一临时目录循环覆盖 32 个 1 MiB 数据块，使用 WAL 和 FULL 同步。参数为目标每秒有效载荷 MiB（0 关闭，最高 64）。阻塞后不追赶，报告同时记录实际写入速率、提交峰值和检查点耗时，并拆分最慢写入的队列等待、取连接与开启事务、语句执行、提交、归档及收尾耗时。物理写入还包括 WAL 和检查点，长测前请确认磁盘写入预算。

持续并发脚本的进度按约一分钟一次写入标准错误，最终 JSON 输出到标准输出。可用 `--seconds 3600` 做一小时测试。持续变更规则会累积历史告警，运行前请为临时数据库和 WAL 预留空间。不要使用 Python 优化模式运行验收脚本，以免跳过断言。常规 pytest 仅运行小规模短时用例。

要同时验收三份百万事件报告，在同一案件生成 5 万条额外告警和调查记录，运行以下命令。第一个下载持续消费，其余两个收到首块后等待生成结束再继续。脚本检查每份 ZIP 的目录、记录顺序和 CRC，并输出临时空间预留峰值和结束时的余额。客户端接收文件也需要本地磁盘空间。

~~~powershell
.\.venv\Scripts\python.exe backend/case_benchmark.py --size 1000000 --history 50000 --paged --downloads 3
~~~

[性能复测](VERIFICATION.md)另列出四源百万条导入、增量分析与整案导出的命令和测量口径。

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
| backend/app/evidence.py、cases.py、history.py | 证据引用、关联、研判与状态转换 |
| backend/app/snapshots.py | 批量保存新快照，复用既有告警，更新变化的关联 |
| backend/app/reports.py、transfer.py、spool.py、book.py、report_data.py、*.j2 | 整案统计、脱敏和 Markdown、HTML 分段导出 |
| backend/app/main.py、api.py | 本机请求限制、路由和静态资源 |
| backend/app/access.py、operations.py | 认证、权限、审计、规则配置和态势聚合 |
| backend/app/policy.py、jobs.py、staging.py、generations.py | 规则版本查询、后台计算、结果发布与启动恢复 |
| backend/verify_archive.py、restore_archive.py、archive_drill.py | 离线验证、恢复本机审计归档、重建共享卷和验收演练 |
| backend/app/case_access.py、ledger.py、replica.py | 案件访问控制、审计签名与归档校验 |
| frontend/src | Vue 工作台、证据时间线、管理页面和 API 类型 |
