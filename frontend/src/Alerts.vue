<script setup lang="ts">
import { reactive, ref, computed, onMounted, watch } from "vue";
import { ElMessage, ElPagination } from "element-plus";
import {
  api,
  author,
  readonlyUser,
  busy,
  perform,
  failure,
  query,
  refresh,
  cases,
  view,
  takeAlertFilters,
  selected,
  stamp,
  type Alert,
  type Page,
  type Case,
} from "./api";
import Evidence from "./Evidence.vue";
const filters = reactive({
  ...takeAlertFilters(),
  rule: "",
  start: "",
  end: "",
});
const history = ref(false),
  page = ref(1),
  data = ref<Page<Alert>>({ items: [], total: 0 }),
  focus = ref<Alert>(),
  checked = ref<number[]>([]);
const title = ref(""),
  owner = ref(author.value),
  linkReason = ref(""),
  reviewReason = ref(""),
  attach = ref(0);
const eligible = computed(() =>
  cases.value.filter(
    (c) => c.can_edit && !["已关闭", "待复核"].includes(c.status),
  ),
);
watch(checked, (ids) => {
  if (!ids.length) linkReason.value = "";
});

// The list is interactive while its first detail request is still in flight.
let requestId = 0;
async function load(n: number) {
  const request = ++requestId;
  const result = await api<Page<Alert>>(
    "alerts?" + query({ ...filters, history: String(history.value) }, n),
  );
  if (request !== requestId) return;
  data.value = result;
  page.value = n;
  checked.value = [];
  focus.value = undefined;
  reviewReason.value = "";
  if (result.items.length) await loadDetail(result.items[0].id);
}
onMounted(() => load(1).catch(failure));
async function loadDetail(id: number, eventPage?: number) {
  const request = ++requestId;
  const suffix = eventPage ? "?page=" + eventPage : "";
  const detail = await api<Alert>("alerts/" + id + suffix);
  if (request !== requestId) return;
  if (focus.value?.id !== id) reviewReason.value = "";
  focus.value = detail;
}
function open(id: number, eventPage = 1) {
  perform(() => loadDetail(id, eventPage));
}
function review(status: string) {
  perform(async () => {
    const id = focus.value!.id;
    await api("alerts/" + id + "/review", {
      author: author.value,
      reason: reviewReason.value,
      status,
    });
    await load(1);
    ElMessage.success("已记录研判");
  });
}
function build() {
  perform(async () => {
    const payload = {
      author: author.value,
      reason: linkReason.value,
      alert_ids: checked.value,
    };
    const c = await (attach.value
      ? api<Case>("cases/" + attach.value + "/alerts", payload)
      : api<Case>("cases", {
          ...payload,
          title: title.value,
          owner: owner.value,
        }));
    await refresh();
    selected.value = c.id;
    view.value = "cases";
  });
}
</script>
<template>
  <section>
    <form class="row" @submit.prevent="perform(() => load(1))">
      <input
        placeholder="来源实例"
        aria-label="来源实例"
        v-model.trim="filters.source"
      />
      <select aria-label="规则" v-model="filters.rule">
        <option value="">全部规则</option>
        <option>R01</option>
        <option>R02</option>
        <option>R03</option>
        <option>R04</option>
        <option>R05</option>
      </select>
      <select aria-label="状态" v-model="filters.status">
        <option value="">全部状态</option>
        <option>待研判</option>
        <option>待调查</option>
        <option>正常业务</option>
        <option>已建案</option>
      </select>
      <label
        >起始 UTC<input type="datetime-local" v-model="filters.start" /></label
      ><label
        >截止 UTC<input type="datetime-local" v-model="filters.end"
      /></label>
      <label class="row"
        ><input type="checkbox" v-model="history" />含历史</label
      ><button :disabled="busy">筛选</button>
    </form>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>建案</th>
            <th>告警与规则</th>
            <th>级别</th>
            <th>来源</th>
            <th>分组</th>
            <th>触发时间 UTC</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="a in data.items"
            :key="a.id"
            :class="{ selected: focus?.id === a.id }"
          >
            <td>
              <input
                type="checkbox"
                :aria-label="'选择 ' + a.rule + ' #' + a.id"
                v-model="checked"
                :value="a.id"
                :disabled="
                  readonlyUser ||
                  !a.current ||
                  ['正常业务', '已建案'].includes(a.status)
                "
              />
            </td>
            <td>
              <button class="link" @click="open(a.id)">
                #{{ a.id }} · {{ a.rule }} {{ a.title }}
              </button>
            </td>
            <td>
              <b :class="a.severity === '高' ? 'warn' : 'amber'">{{
                a.severity
              }}</b>
            </td>
            <td>{{ a.source }}</td>
            <td>{{ a.group_key }}</td>
            <td>{{ stamp(a.triggered_at) }}</td>
            <td>{{ a.current ? "" : "历史 · " }}{{ a.status }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <ElPagination
      v-if="data.total"
      layout="total,prev,pager,next"
      :page-size="15"
      :total="data.total"
      :current-page="page"
      @current-change="perform(() => load($event))"
    />
    <div v-else class="empty">
      没有匹配的告警。请检查筛选条件或先在日志导入页分析来源。
    </div>
  </section>
  <section v-if="checked.length">
    <h2>关联 {{ checked.length }} 条告警</h2>
    <form class="row" @submit.prevent="build">
      <select v-model="attach" aria-label="目标案件">
        <option :value="0">建立新案件</option>
        <option v-for="c in eligible" :value="c.id">
          #{{ c.id }} {{ c.title }}
        </option>
      </select>
      <template v-if="!attach"
        ><input
          required
          v-model.trim="title"
          placeholder="案件标题"
          aria-label="案件标题" /><input
          required
          v-model.trim="owner"
          placeholder="负责人"
          aria-label="负责人"
      /></template>
      <input
        required
        v-model.trim="linkReason"
        aria-label="关联依据"
        placeholder="关联依据与不确定性"
      /><button class="primary" :disabled="busy">
        {{ attach ? "确认关联" : "建立案件" }}
      </button>
    </form>
  </section>
  <section v-if="focus">
    <h2>
      #{{ focus.id }} · {{ focus.title }}
      <small>触发点 #{{ focus.trigger_id }}</small>
    </h2>
    <p>{{ focus.hint }}</p>
    <div class="columns">
      <Evidence
        :key="focus.id + '-' + focus.event_page"
        :timeline="focus"
        @page="open(focus.id, $event)"
      />
      <div>
        <h3>单条研判 · #{{ focus.id }}</h3>
        <p v-for="r in focus.reviews">
          {{ r.author }} · {{ stamp(r.recorded_at) }} UTC · {{ r.status }} ·
          {{ r.reason }}
        </p>
        <template
          v-if="
            !readonlyUser &&
            focus.current &&
            focus.status !== '已建案' &&
            !checked.length
          "
        >
          <textarea
            v-model.trim="reviewReason"
            placeholder="填写研判依据，例如已核对的工单编号和对象范围"
            aria-label="研判依据"
          ></textarea>
          <div class="row">
            <button
              :disabled="busy || !reviewReason"
              @click="review('正常业务')"
            >
              确认正常</button
            ><button
              :disabled="busy || !reviewReason"
              @click="review('待调查')"
            >
              待调查
            </button>
          </div>
          <p>勾选上方告警可建案或补充到现有案件。</p></template
        >
        <p v-else>
          {{ checked.length ? "当前正在选择建案告警。" : "此快照只读。" }}
        </p>
      </div>
    </div>
  </section>
</template>
