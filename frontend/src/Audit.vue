<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { ElPagination } from "element-plus";
import { api, stamp, failure, busy, perform, type Page } from "./api";
type RecordRow = {
  id: number;
  actor: string;
  action: string;
  target: string;
  recorded: string;
  status: number;
};
const data = ref<Page<RecordRow>>({ items: [], total: 0 }),
  page = ref(1),
  actor = ref("");
const labels: Record<string, string> = {
  change_member: "更新案件权限",
  sync_archive: "请求异机归档",
  submit: "提交分析",
  recalculate: "同步分析",
  create: "创建案件",
  attach: "关联告警",
  append: "追加调查记录",
  transition: "变更案件状态",
  review: "告警研判",
  new_user: "新建账号",
  change_user: "更新账号",
  update_rule: "更新规则",
};
type Integrity = {
  valid: boolean;
  count?: number;
  head?: string;
  error?: string;
};
const check = ref<Integrity>();
function verify() {
  check.value = undefined;
  perform(async () => {
    check.value = await api<Integrity>("audit/integrity");
  });
}
let request = 0;
async function load(n: number) {
  const ticket = ++request;
  const result = await api<Page<RecordRow>>(
    "audit?page=" + n + "&actor=" + encodeURIComponent(actor.value),
  );
  if (ticket === request) {
    data.value = result;
    page.value = n;
  }
}
type Replica = {
  enabled: boolean;
  pinned: boolean;
  failures: number;
  blocked: boolean;
  retry_seconds: number | null;
  running: boolean;
  count: number;
  total: number;
  checked: string | null;
  error: string | null;
};
const replica = ref<Replica>();
let timer: number | undefined;
let active = true;
let poll = 0;
async function status() {
  clearTimeout(timer);
  const id = ++poll;
  try {
    const result = await api<Replica>("audit/replica");
    if (active && id === poll) replica.value = result;
  } finally {
    if (active && id === poll && replica.value?.enabled)
      timer = window.setTimeout(
        () => status().catch(failure),
        replica.value.running ? 1500 : 15000,
      );
  }
}
function sync() {
  perform(async () => {
    await api("audit/replica", {});
    await Promise.all([load(1), status()]);
  });
}
onMounted(() => Promise.all([load(1), status()]).catch(failure));
onUnmounted(() => {
  active = false;
  clearTimeout(timer);
});
</script>
<template>
  <section>
    <div class="row">
      <h2>审计完整性</h2>
      <button class="push" :disabled="busy" @click="verify">校验审计链</button>
    </div>
    <p v-if="!check">
      校验全部账号的 HMAC-SHA256 链和独立归档，不受下方筛选条件影响。
    </p>
    <p role="status" v-else-if="check.valid">
      校验通过 · {{ check.count }} 条记录与归档一致 · 链尾
      <code>{{ check.head }}</code>
    </p>
    <p v-else role="alert" class="pending">校验失败 · {{ check.error }}</p>
    <div class="row" v-if="replica?.enabled">
      <h3>异机归档 · {{ replica.pinned ? "已配置卷标识" : "未绑定卷标识" }}</h3>
      <span
        >上次确认 {{ replica.count }} / {{ replica.total }} 条 ·
        {{
          replica.checked ? stamp(replica.checked) + " UTC" : "尚未完成"
        }}</span
      >
      <button class="push" :disabled="busy || replica.running" @click="sync">
        {{ replica.running ? "正在校验…" : "校验并同步" }}
      </button>
    </div>
    <p v-if="replica?.error" role="alert" class="pending">
      {{ replica.error }}。连续失败 {{ replica.failures }} 次。<template
        v-if="replica.blocked"
        >已暂停自动重试，请保留现场，按恢复指南核验后点击「校验并同步」。</template
      ><template v-else-if="replica.retry_seconds"
        >本轮重试间隔 {{ replica.retry_seconds }} 秒。</template
      >
    </p>
    <p v-if="replica && !replica.enabled">
      异机归档未启用。当前仅校验本机归档。
    </p>
  </section>
  <section>
    <form class="row" @submit.prevent="load(1).catch(failure)">
      <input
        v-model.trim="actor"
        aria-label="审计账号"
        placeholder="按完整账号查询，留空显示全部"
      /><button class="primary">查询记录</button>
    </form>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>编号</th>
            <th>时间（UTC）</th>
            <th>账号</th>
            <th>操作</th>
            <th>对象</th>
            <th>结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.items" :key="r.id">
            <td>#{{ r.id }}</td>
            <td>{{ stamp(r.recorded) }}</td>
            <td>{{ r.actor }}</td>
            <td>{{ labels[r.action] || r.action }}</td>
            <td>{{ r.target || "—" }}</td>
            <td>
              <span class="chip" :class="{ bad: r.status >= 400 }">{{
                r.status
              }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <ElPagination
      layout="total,prev,pager,next"
      :total="data.total"
      :current-page="page"
      :page-size="20"
      @current-change="load($event).catch(failure)"
    />
  </section>
</template>
