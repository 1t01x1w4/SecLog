<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import {
  Activity,
  Database,
  FolderOpen,
  RadioTower,
  RefreshCw,
  ArrowRight,
} from "@lucide/vue";
import {
  api,
  batches,
  failure,
  logTypes,
  refresh,
  stamp,
  view,
  showAlerts,
} from "./api";
type Summary = {
  sources: { kind: keyof typeof logTypes; n: number; pending: number }[];
  rules: { rule: string; name: string; n: number }[];
  trend: { day: string; n: number }[];
  cases: { status: string; n: number }[];
  links: Record<string, number>;
  pending: number;
  latest: {
    id: number;
    rule: string;
    severity: string;
    source: string;
    triggered_at: string;
    status: string;
  }[];
};
const data = ref<Summary>(),
  source = ref("");
const series = [
  ["matched", "请求级匹配", "#087f73"],
  ["candidate", "候选", "#e1a540"],
  ["conflict", "冲突", "#c45139"],
  ["unmatched", "未关联", "#9bafbd"],
];
const sum = (rows: { n: number }[]) => rows.reduce((v, row) => v + row.n, 0);
const max = (rows: { n: number }[]) => Math.max(1, ...rows.map((r) => r.n));
const linkCount = computed(() =>
  Object.values(data.value?.links || {}).reduce((v, n) => v + n, 0),
);
const donut = computed(() => {
  if (!linkCount.value) return "#e1eaec";
  let start = 0;
  return (
    "conic-gradient(" +
    series
      .map(([k, , color]) => {
        const end =
          start + (100 * (data.value?.links[k] || 0)) / linkCount.value;
        const segment = color + " " + start + "% " + end + "%";
        start = end;
        return segment;
      })
      .join(",") +
    ")"
  );
});
const metrics = computed(() => {
  const s = data.value;
  if (!s) return [];
  return [
    {
      title: "已入库日志",
      value: sum(s.sources),
      icon: Database,
      titleText: "打开全部导入记录",
      go: () => (view.value = "imports"),
    },
    {
      title: "当前告警",
      value: sum(s.rules),
      icon: RadioTower,
      titleText: "查看当前告警",
      go: () => showAlerts(source.value),
    },
    {
      title: "待研判",
      value: s.pending,
      icon: Activity,
      titleText: "查看待研判告警",
      go: () => showAlerts(source.value, "待研判"),
    },
    {
      title: "未关闭案件",
      value: sum(s.cases.filter((c) => c.status !== "已关闭")),
      icon: FolderOpen,
      titleText: "打开案件工作台",
      go: () => (view.value = "cases"),
    },
  ];
});
let ticket = 0;
async function load() {
  const id = ++ticket;
  const summary = await api<Summary>(
    "overview?source=" + encodeURIComponent(source.value),
  );
  if (id === ticket) data.value = summary;
}
async function reload() {
  await refresh();
  await load();
}
onMounted(() => load().catch(failure));
</script>
<template>
  <div class="row scope">
    <label class="row"
      >来源实例<select v-model="source" @change="load().catch(failure)">
        <option value="">全部来源</option>
        <option v-for="s in new Set(batches.map((b) => b.source))" :key="s">
          {{ s }}
        </option>
      </select></label
    >
    <button @click="reload().catch(failure)"><RefreshCw />刷新</button>
    <small class="push">日志按新增记录统计 · 告警与关联取最近一次分析</small>
  </div>
  <template v-if="data">
    <section v-if="!data.sources.length">
      <h2>开始一次日志调查</h2>
      <p>导入「登录与下载」演练样例，完成分析后在这里查看告警和案件分布。</p>
      <button class="primary" @click="view = 'imports'">
        进入日志导入 <ArrowRight />
      </button>
    </section>
    <p class="pending" v-else-if="data.sources.some((s) => s.pending)">
      存在未分析批次或规则更新。请在「分析任务」中按来源重新分析。
    </p>
    <div class="metrics">
      <button
        v-for="m in metrics"
        :key="m.title"
        :title="m.titleText"
        @click="m.go"
      >
        <div>
          {{ m.title }}<strong>{{ m.value.toLocaleString() }}</strong>
        </div>
        <component :is="m.icon" />
      </button>
    </div>
    <div class="panels">
      <section>
        <h2>告警趋势 <small>最近 14 个有告警的日期 · UTC</small></h2>
        <div v-if="data.trend.length" class="chart">
          <div
            v-for="d in data.trend"
            :key="d.day"
            :title="d.day + ' · ' + d.n + ' 条'"
          >
            <b>{{ d.n }}</b><i
              :style="{ height: (107 * d.n) / max(data.trend) + 'px' }"
            ></i
            ><small>{{ d.day.slice(5) }}</small>
          </div>
        </div>
        <div v-else class="empty">暂无告警</div>
      </section>
      <section>
        <h2>网关关联 <small>应用事件</small></h2>
        <div class="distribution">
          <div class="donut" :style="{ background: donut }">
            <strong>{{ linkCount.toLocaleString() }}</strong>
          </div>
          <div>
            <div class="legend" v-for="[k, label, color] of series" :key="k">
              <i :style="{ background: color }"></i>{{ label
              }}<b>{{ data.links[k] }}</b>
            </div>
          </div>
        </div>
      </section>
      <section>
        <h2>规则命中 <small>当前告警数</small></h2>
        <div class="bar" v-for="rule in data.rules" :key="rule.rule">
          <span>{{ rule.rule }} · {{ rule.name }}</span>
          <div>
            <i :style="{ width: (100 * rule.n) / max(data.rules) + '%' }"></i>
          </div>
          <b>{{ rule.n }}</b>
        </div>
      </section>
      <section>
        <h2>日志构成 <small>按类型</small></h2>
        <div class="bar kinds" v-for="s in data.sources" :key="s.kind">
          <span>{{ logTypes[s.kind] }}</span>
          <div>
            <i :style="{ width: (100 * s.n) / max(data.sources) + '%' }"></i>
          </div>
          <b>{{ s.n.toLocaleString() }}</b>
        </div>
        <div class="row sub">
          <small>案件</small
          ><span v-for="c in data.cases" :key="c.status" class="chip"
            >{{ c.status }} {{ c.n }}</span
          ><small v-if="!data.cases.length">尚未建案</small>
        </div>
      </section>
    </div>
    <section v-if="data.latest.length">
      <h2>
        最新告警<button class="link push" @click="showAlerts(source)">
          查看全部 <ArrowRight />
        </button>
      </h2>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>触发时间（UTC）</th>
              <th>来源</th>
              <th>触发规则</th>
              <th>级别</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in data.latest" :key="a.id">
              <td>{{ stamp(a.triggered_at) }}</td>
              <td>{{ a.source }}</td>
              <td>
                {{ a.rule }} ·
                {{ data.rules.find((r) => r.rule === a.rule)?.name }}
              </td>
              <td :class="a.severity === '高' ? 'warn' : 'amber'">
                {{ a.severity }}
              </td>
              <td>{{ a.status }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section></template
  >
</template>
