<script setup lang="ts">
import { ref, reactive, onMounted } from "vue";
import { FileUp, Play, FolderInput, Search } from "@lucide/vue";
import { ElPagination, ElMessage } from "element-plus";
import GatewayEvidence from "./GatewayEvidence.vue";
import GatewaySearch from "./GatewaySearch.vue";
import PeerEvidence from "./PeerEvidence.vue";
import windowsSample from "../../examples/windows-security.xml?raw";
import linkedSSH from "../../examples/linked-ssh.txt?raw";
import linux from "../../examples/linux-auth.txt?raw";
import paired from "../../examples/gateway-audit.csv?raw";
import nginx from "../../examples/nginx-demo.jsonl?raw";
import sample from "../../examples/vsec-demo.csv?raw";
import approved from "../../examples/approved.csv?raw";
import {
  api,
  associationNames,
  logTypes,
  batches,
  refresh,
  busy,
  view,
  perform,
  query,
  failure,
  type Log,
  type Page,
  type Batch,
} from "./api";
const year = ref("");
const kind = ref<Batch["kind"]>("audit"),
  gatewayTab = ref(false),
  selectedLog = ref<Log>();
function clearFile() {
  year.value = "";
  file.value = undefined;
  if (input.value) input.value.value = "";
}
function chooseLinux() {
  clearFile();
  source.value = "linux-demo";
  kind.value = "linux";
  zone.value = "Asia/Shanghai";
  year.value = "2026";
  file.value = new File([linux], "linux-auth.txt");
}
function chooseHost(windows: boolean) {
  clearFile();
  source.value = "gateway-demo";
  zone.value = "Asia/Shanghai";
  kind.value = windows ? "windows" : "linux";
  file.value = new File(
    [windows ? windowsSample : linkedSSH],
    windows ? "windows-security.xml" : "linked-ssh.txt",
  );
}
function choosePair(access: boolean) {
  clearFile();
  source.value = "gateway-demo";
  kind.value = access ? "nginx" : "audit";
  zone.value = "Asia/Shanghai";
  file.value = new File(
    [access ? nginx : paired],
    access ? "nginx-demo.jsonl" : "gateway-audit.csv",
  );
}
const source = ref("vsec-demo"),
  zone = ref("Asia/Shanghai"),
  file = ref<File>(),
  input = ref<HTMLInputElement>();
function eventFilters(kind: Log["kind"], source = "") {
  return {
    kind,
    source,
    host: "",
    event_code: "",
    logon_type: "",
    user: "",
    request_id: "",
    ip: "",
    action: "",
    start: "",
    end: "",
  };
}
const filters = reactive(eventFilters("audit"));
const page = ref(1),
  logs = ref<Page<Log>>({ items: [], total: 0 }),
  focus = ref<Batch>(),
  issuePage = ref(1);
const issues = ref<{ row_no: number; reason: string }[]>([]);
function choose(normal = false) {
  kind.value = "audit";
  file.value = new File(
    [normal ? approved : sample],
    normal ? "approved.csv" : "vsec-demo.csv",
  );
  source.value = normal ? "archive-demo" : "vsec-demo";
  zone.value = "Asia/Shanghai";
  if (input.value) input.value.value = "";
}
function upload() {
  perform(async () => {
    if (!file.value) return;
    const form = new FormData();
    form.append("file", file.value);
    form.append("source", source.value);
    form.append("kind", kind.value);
    if (kind.value === "audit" || kind.value === "linux")
      form.append("timezone", zone.value);
    if (kind.value === "linux" && year.value)
      form.append("year", String(year.value));
    const result = await api<Batch>("imports", form);
    await refresh();
    Object.assign(
      filters,
      eventFilters(
        result.kind === "nginx" ? "audit" : result.kind,
        result.source,
      ),
    );
    gatewayTab.value = result.kind === "nginx";
    await search(1);
    await show(result, 1);
    ElMessage.success(
      "批次 #" + result.id + " 已导入，新增 " + result.added + " 条",
    );
  });
}
const verification = ref("");
function verify(id: number) {
  perform(async () => {
    verification.value = "";
    const result = await api<{
      status: "verified" | "changed" | "unavailable";
    }>("imports/" + id + "/integrity");
    if (focus.value?.id === id)
      verification.value = {
        verified: "副本摘要一致",
        changed: "副本已变化，请暂停引用",
        unavailable: "无法读取原始副本",
      }[result.status];
  });
}
async function show(b: Batch, p: number) {
  verification.value = "";
  focus.value = b;
  issuePage.value = p;
  issues.value = await api("imports/" + b.id + "/issues?page=" + p);
}
const modeNames = {
  full: "全量分析",
  incremental: "增量分析",
  unchanged: "没有新增事件",
};
function analyze(name: string, full = false) {
  perform(async () => {
    const r = await api<{
      mode: keyof typeof modeNames;
      scanned: number;
      events_with_peers: number;
      counts: Record<string, number>;
      added: number;
      superseded: number;
      correlations: Record<string, number>;
    }>("analyses", { source: name, full });
    await refresh();
    ElMessage.success({
      message:
        modeNames[r.mode] +
        " · 本次核对 " +
        r.scanned +
        " 条主事件 · 来源合计 " +
        Object.entries(r.counts)
          .map(([k, v]) => k + " · " + v)
          .join(" / ") +
        "，新增 " +
        r.added +
        "，转历史 " +
        r.superseded +
        " · 网关匹配 " +
        r.correlations.matched +
        "，候选 " +
        r.correlations.candidate +
        "，冲突 " +
        r.correlations.conflict +
        "，未关联 " +
        r.correlations.unmatched +
        " · 有跨源候选的事件 " +
        r.events_with_peers +
        " 条",
      duration: 5000,
    });
    view.value = 1;
  });
}
function switchEvents(next: Log["kind"]) {
  gatewayTab.value = false;
  if (filters.kind !== next) {
    Object.assign(filters, eventFilters(next));
  }
  search(1).catch(failure);
}
let searchSequence = 0;
async function search(n: number) {
  const sequence = ++searchSequence;
  selectedLog.value = undefined;
  page.value = n;
  const response = await api<Page<Log>>("events?" + query(filters, n));
  if (sequence === searchSequence) logs.value = response;
}
onMounted(() => search(1).catch(failure));
</script>
<template>
  <div class="import-grid">
    <section>
      <h2><FolderInput />导入审计日志</h2>
      <form @submit.prevent="upload">
        <label
          >日志类型<select v-model="kind" @change="clearFile">
            <option value="audit">应用审计 CSV</option>
            <option value="windows">Windows 安全事件（EVTX / XML）</option>
            <option value="linux">Linux SSH 认证（auth.log / secure）</option>
            <option value="nginx">
              Nginx 访问日志（JSON Lines / combined）
            </option>
          </select></label
        >
        <div class="pair">
          <label
            >来源实例<input
              required
              v-model.trim="source"
              pattern="[a-zA-Z0-9_.\-]{1,64}"
          /></label>
          <div v-if="kind === 'nginx'">时间来源<br />日志内的时区偏移</div>
          <div v-else-if="kind === 'windows'">
            事件时间<br />SystemTime 转 UTC
          </div>
          <label v-else
            >原始时区<input
              required
              v-model.trim="zone"
              list="zones"
            /><datalist id="zones">
              <option>Asia/Shanghai</option>
              <option>UTC</option>
            </datalist></label
          >
        </div>
        <label v-if="kind === 'linux'"
          >日志年份（传统 syslog 必填，带偏移时间可留空）<input
            v-model="year"
            type="number"
            min="1000"
            max="9997"
            placeholder="原始年份，跨年文件请拆分"
        /></label>
        <label
          class="drop"
          @dragover.prevent
          @drop.prevent="file = $event.dataTransfer?.files[0]"
          ><FileUp /><b>{{ file?.name || "选择日志文件或拖放到此处" }}</b
          ><small v-if="kind === 'windows'"
            >Security · 4624 / 4625 · 最大 20 MiB</small
          ><small v-else>UTF-8 · 最大 20 MiB · 每条记录一行</small
          ><input
            ref="input"
            type="file"
            :accept="
              kind === 'windows'
                ? '.evtx,.xml'
                : kind === 'linux'
                  ? undefined
                  : kind === 'audit'
                    ? '.csv'
                    : '.log,.jsonl,.txt'
            "
            @change="file = ($event.target as HTMLInputElement).files?.[0]"
        /></label>
        <div class="row">
          <span>使用样例</span
          ><button type="button" class="link" @click="choose()">
            登录与下载</button
          ><button type="button" class="link" @click="choose(true)">
            批准归档</button
          ><button type="button" class="link" @click="chooseLinux">
            SSH 认证
          </button>
        </div>
        <div class="row">
          <span>关联演练</span
          ><button type="button" class="link" @click="choosePair(false)">
            ① 应用样例</button
          ><button type="button" class="link" @click="choosePair(true)">
            ② Nginx 样例
          </button>
          <button type="button" class="link" @click="chooseHost(true)">
            ③ Windows 样例
          </button>
          <button type="button" class="link" @click="chooseHost(false)">
            ④ SSH 对照
          </button>
        </div>
        <small
          >将所需样例导入同一来源，任选一个批次分析。补录后再次分析会自动更新关联。</small
        >
        <p v-if="file?.name === 'approved.csv'">
          模拟工单 DEMO-42 批准 U-ARC 于 11 月 11 日 08:00 至 08:10 归档 V-20 至
          V-22。
        </p>
        <button class="primary wide" :disabled="busy || !file">
          导入并校验
        </button>
      </form>
    </section>
    <section>
      <h2>
        批次与数据质量 <small>{{ batches.length }} 个批次</small>
      </h2>
      <div class="scroll batches">
        <table>
          <thead>
            <tr>
              <th>批次 / 来源</th>
              <th>新增</th>
              <th>重复</th>
              <th>拒收</th>
              <th>冲突</th>
              <th>忽略</th>
              <th>来源分析</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="b in batches"
              :key="b.id"
              :class="{ selected: b.id === focus?.id }"
            >
              <td>
                <button class="link" @click="show(b, 1).catch(failure)">
                  #{{ b.id }} {{ b.source }} ·
                  {{ logTypes[b.kind] }}
                </button>
              </td>
              <td>{{ b.added }}</td>
              <td>{{ b.duplicates }}</td>
              <td>{{ b.rejected }}</td>
              <td>{{ b.conflicts }}</td>
              <td>{{ b.ignored }}</td>
              <td>
                <button @click="analyze(b.source)" :disabled="busy">
                  <Play />{{ b.analyzed ? "检查更新" : "分析" }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="!batches.length" class="empty">
        暂无批次
        <p>首次演练可选择「登录与下载」样例，导入后点击「分析」。</p>
      </div>
      <div class="sub" v-if="focus">
        <b
          >批次 #{{ focus.id }} · {{ focus.timezone }}
          {{ focus.log_year || "" }}</b
        ><code>SHA-256 · {{ focus.sha256 }}</code>
        <div class="row">
          <button :disabled="busy" @click="verify(focus.id)">校验副本</button
          ><button :disabled="busy" @click="analyze(focus.source, true)">
            全量重算</button
          ><span
            role="status"
            :class="{ warn: verification !== '副本摘要一致' }"
            >{{ verification }}</span
          >
        </div>
        <p v-for="r in issues" :key="r.row_no">
          {{ focus.kind === "windows" ? "事件序号" : "行" }} {{ r.row_no }} ·
          {{ r.reason }}
        </p>
        <ElPagination
          v-if="focus.conflicts + focus.rejected + focus.ignored > 100"
          layout="prev,next"
          :page-size="100"
          :total="focus.conflicts + focus.rejected + focus.ignored"
          :current-page="issuePage"
          @current-change="show(focus!, $event).catch(failure)"
        />
      </div>
      <p>
        首次分析覆盖整个来源。补录后自动核对新增及受影响的事件。选择批次编号可对该来源全量重算。
      </p>
    </section>
  </div>
  <section>
    <h2>
      <Search />事件检索
      <button
        v-for="k in ['audit', 'linux', 'windows'] as const"
        :key="k"
        :class="{ selected: !gatewayTab && filters.kind === k }"
        @click="switchEvents(k)"
      >
        {{
          !gatewayTab && filters.kind === k
            ? logTypes[k] + " " + logs.total + " 条"
            : logTypes[k]
        }}</button><button
        :class="{ selected: gatewayTab }"
        @click="gatewayTab = true"
      >
        Nginx
      </button>
    </h2>
    <GatewaySearch
      v-if="gatewayTab"
      :source="filters.source"
      :batch="focus?.id ?? 0"
    />
    <template v-else>
      <form class="row" @submit.prevent="search(1).catch(failure)">
        <input
          v-model.trim="filters.source"
          placeholder="来源实例"
          aria-label="来源实例筛选"
        /><input
          v-if="filters.kind !== 'audit'"
          v-model.trim="filters.host"
          placeholder="主机"
          :aria-label="
            filters.kind === 'windows' ? 'Windows 主机筛选' : 'SSH 主机筛选'
          "
        /><input
          v-else
          v-model.trim="filters.request_id"
          placeholder="请求 ID"
          aria-label="应用请求 ID"
        /><input
          v-model.trim="filters.user"
          placeholder="账号 ID"
          aria-label="账号 ID"
        /><input
          v-model.trim="filters.ip"
          placeholder="来源 IP"
          aria-label="来源 IP"
        /><template v-if="filters.kind === 'windows'">
          <select aria-label="Windows 事件 ID" v-model="filters.event_code">
            <option value="">全部事件 ID</option>
            <option value="4624">4624 登录成功</option>
            <option value="4625">4625 登录失败</option>
          </select>
          <input
            v-model.trim="filters.logon_type"
            aria-label="登录类型"
            placeholder="登录类型，如 10"
            pattern="[0-9]{1,5}"
          /> </template
        ><input
          v-else
          v-model.trim="filters.action"
          placeholder="动作"
          aria-label="动作"
        /><label
          >起始 UTC<input
            type="datetime-local"
            v-model="filters.start" /></label
        ><label
          >截止 UTC<input type="datetime-local" v-model="filters.end" /></label
        ><button>查询</button>
      </form>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>源 ID</th>
              <th>{{ filters.kind === "windows" ? "UTC" : "当地时间" }}</th>
              <th>来源实例</th>
              <th>账号</th>
              <th>动作</th>
              <th>结果</th>
              <th>{{ filters.kind !== "audit" ? "主机" : "对象" }}</th>
              <th>IP</th>
              <th>
                {{
                  filters.kind === "windows"
                    ? "记录号 / 类型 / 状态"
                    : filters.kind === "linux"
                      ? "认证方式 / 来源端口"
                      : "网关对照"
                }}
              </th>
              <th>跨源候选</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="e in logs.items" :key="e.id">
              <td>{{ e.source_event_id }}</td>
              <td>{{ e.observed_local }}</td>
              <td>{{ e.source }}</td>
              <td>
                {{ e.account_domain ? e.account_domain + " / " : ""
                }}{{ e.actor_id || "—" }}
                {{ e.invalid_user ? "（无效用户）" : "" }}
              </td>
              <td>{{ e.event_code || e.action }}</td>
              <td>{{ e.outcome }}</td>
              <td>{{ e.host || e.object_id || "—" }}</td>
              <td>{{ e.observed_ip }}</td>
              <td v-if="e.kind === 'windows'">
                {{ e.record_id }} / {{ e.logon_type }} /
                {{ e.failure_status || "—" }}
              </td>
              <td v-else-if="e.kind === 'linux'">
                {{ e.auth_method }} / {{ e.remote_port }}
              </td>
              <td v-else>
                <button class="link" @click="selectedLog = e">
                  #{{ e.source_event_id }} ·
                  {{
                    e.gateway.length
                      ? associationNames[e.gateway[0].state]
                      : "无关联"
                  }}
                </button>
              </td>
              <td>
                <button
                  type="button"
                  v-if="e.peers.length"
                  class="link"
                  @click="selectedLog = e"
                >
                  {{ e.peers.reduce((n, g) => n + g.total, 0) }} 条</button
                ><span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!logs.total">尚无符合条件的事件。</p>
      <ElPagination
        v-else
        layout="prev,pager,next"
        :page-size="15"
        :total="logs.total"
        :current-page="page"
        @current-change="search($event).catch(failure)"
      />
      <GatewayEvidence
        v-if="selectedLog?.kind === 'audit'"
        :event="selectedLog"
      />
      <PeerEvidence v-if="selectedLog" :event="selectedLog" />
    </template>
  </section>
</template>
