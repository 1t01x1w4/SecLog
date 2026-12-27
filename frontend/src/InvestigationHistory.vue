<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { api, busy, perform, stamp, type Case } from "./api";
import HistoryPager from "./HistoryPager.vue";

const props = defineProps<{ item: Case }>();
defineEmits<{ cite: [id: number] }>();
type Result = {
  items: Case["entries"];
  next_before: number | null;
  next_after: number | null;
  through: number;
  total?: number;
  page?: number;
};
const filters = () => ({
  q: "",
  kind: "",
  author: "",
  cited: "",
  start: "",
  end: "",
  source_event_id: "",
});
const form = ref(filters());
const locate = ref("");
const applied = ref("");
const highlight = ref<number>();
const container = ref<HTMLElement>();
const current = ref<Result>();
const total = ref(props.item.entry_count);
const page = ref(1);
const size = 25;
const rows = computed(() =>
  (current.value?.items ?? props.item.entries).slice().reverse(),
);
const pages = computed(() => Math.ceil(total.value / size));

function reset() {
  form.value = filters();
  applied.value = "";
  locate.value = "";
  current.value = undefined;
  highlight.value = undefined;
  page.value = 1;
  total.value = props.item.entry_count;
}
watch(() => props.item.entries, reset);

function read(params: URLSearchParams, target?: number) {
  const item = props.item;
  const search = params.toString();
  if (target) {
    const older = target > page.value;
    const cursor = older
      ? (current.value?.next_before ?? rows.value.at(-1)?.id)
      : current.value?.next_after;
    const through = current.value?.through ?? rows.value[0]?.id;
    if (through) params.set("through", String(through));
    if (target !== 1 && cursor)
      params.set(older ? "before" : "after", String(cursor));
  } else if (locate.value) {
    params.set("locate", locate.value);
  }
  params.set("size", String(size));
  perform(async () => {
    const result = await api<Result>(
      `cases/${item.id}/history/entries?${params}`,
    );
    if (item !== props.item) return;
    current.value = result;
    applied.value = search;
    total.value = result.total ?? total.value;
    page.value = result.page ?? target ?? 1;
    highlight.value = Number(params.get("locate")) || undefined;
    locate.value = "";
    await nextTick();
    const match = container.value?.querySelector<HTMLElement>("[data-match]");
    if (match) {
      match.focus({ preventScroll: true });
      match.scrollIntoView({ block: "center" });
    }
  });
}
function submit() {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(form.value))
    if (value) params.set(key, value);
  read(params);
}
function move(target: number) {
  read(new URLSearchParams(applied.value), target);
}
</script>

<template>
  <div ref="container" class="history">
    <HistoryPager
      title="调查历史"
      :page="page"
      :pages="pages"
      :total="total"
      @move="move"
    />
    <form aria-label="筛选调查历史" @submit.prevent="submit">
      <div class="filters">
        <label
          >关键词<input
            v-model.trim="form.q"
            maxlength="120"
            placeholder="记录内容或任务详情"
        /></label>
        <label
          >类型<select v-model="form.kind" aria-label="历史类型">
            <option value="">全部类型</option>
            <option
              v-for="k in [
                '关联',
                '流转',
                '笔记',
                '研判',
                '影响',
                '证据缺口',
                '补证',
                '结论',
                '任务',
                '复核',
              ]"
              :key="k"
            >
              {{ k }}
            </option>
          </select></label
        >
        <label
          >记录人<input
            v-model.trim="form.author"
            placeholder="完整账号"
            maxlength="100"
        /></label>
        <label
          >记录编号<input
            v-model.trim="locate"
            inputmode="numeric"
            pattern="[1-9][0-9]*"
            maxlength="19"
            placeholder="输入编号定位"
        /></label>
      </div>
      <details>
        <summary>
          日期与引用条件{{
            form.cited || form.start || form.end || form.source_event_id
              ? " · 已设置"
              : ""
          }}
        </summary>
        <div class="filters">
          <label
            >开始日期（UTC）<input
              type="date"
              v-model="form.start"
              :max="form.end || undefined"
          /></label>
          <label
            >结束日期（UTC）<input
              type="date"
              v-model="form.end"
              :min="form.start || undefined"
          /></label>
          <label
            >引用状态<select v-model="form.cited">
              <option value="">全部记录</option>
              <option value="true">已引用事件</option>
              <option value="false">未引用事件</option>
            </select></label
          >
          <label
            >原事件编号<input
              v-model.trim="form.source_event_id"
              placeholder="完整原事件编号"
              maxlength="256"
          /></label>
        </div>
      </details>
      <div class="row">
        <button :disabled="busy" class="primary">
          {{ locate ? "定位记录" : "筛选记录" }}
        </button>
        <button type="button" :disabled="busy" @click="reset">清空筛选</button>
        <small v-if="highlight" role="status">已定位 #{{ highlight }}</small>
        <small v-else-if="applied" role="status">匹配 {{ total }} 条</small>
      </div>
    </form>
    <p v-if="!rows.length" role="status">
      没有匹配的调查记录，请调整筛选条件。
    </p>
    <article
      v-for="r in rows"
      :key="r.id"
      class="sub"
      tabindex="-1"
      :data-match="highlight === r.id ? 'yes' : undefined"
    >
      <div class="row">
        <strong>#{{ r.id }}</strong
        ><span>{{ r.kind }}</span>
        <small
          >{{ stamp(r.recorded_at) }} UTC · {{ r.author }}
          {{ r.event_id ? "· #" + r.source_event_id : "" }}</small
        >
        <button
          v-if="r.event_id"
          class="link"
          :disabled="busy"
          @click="$emit('cite', r.id)"
        >
          查看引用事件
        </button>
      </div>
      <div class="content">{{ r.content }}</div>
      <p v-if="r.task">
        {{ r.task.target }} · {{ r.task.owner }} · {{ r.task.approval }}
        {{ r.task.executed_at }} {{ r.task.result }} {{ r.task.verification }}
      </p>
    </article>
  </div>
</template>

<style scoped>
.history form {
  background: #f5f8f9;
  padding: 16px;
  border-radius: 8px;
}
.filters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(190px, 100%), 1fr));
  gap: 12px;
}
.filters label,
.filters input,
.filters select {
  min-width: 0;
}
summary {
  cursor: pointer;
  color: var(--brand);
}
details[open] summary {
  margin-bottom: 12px;
}
article {
  overflow-wrap: anywhere;
}
article strong {
  color: var(--brand);
}
.content {
  white-space: pre-wrap;
  margin-top: 6px;
}
article[data-match] {
  background: var(--soft);
  border-inline-start: 4px solid var(--brand);
  padding: 14px;
  border-radius: 4px;
}
</style>
