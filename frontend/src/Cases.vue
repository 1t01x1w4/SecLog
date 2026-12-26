<script setup lang="ts">
import { ref, watch } from "vue";
import {
  api,
  busy,
  perform,
  selected,
  view,
  refresh,
  author,
  isAdmin,
  stamp,
  failure,
  type Case,
  type Timeline,
} from "./api";
import HistoryWindow from "./HistoryWindow.vue";
import CaseMembers from "./CaseMembers.vue";
import CasePicker from "./CasePicker.vue";
import Evidence from "./Evidence.vue";
const item = ref<Case>(),
  kind = ref("研判"),
  content = ref(""),
  event = ref(0),
  cite = ref(true),
  next = ref(""),
  reason = ref("");
const newTask = () => ({
  target: "",
  owner: "",
  approval: "待批准",
  executed_at: "",
  result: "",
  verification: "",
});
const task = ref(newTask());
function clear() {
  content.value = "";
  reason.value = "";
  next.value = "";
  task.value = newTask();
  kind.value = "研判";
}
watch(
  selected,
  async (id, _, cleanup) => {
    let active = true;
    cleanup(() => {
      active = false;
    });
    item.value = undefined;
    clear();
    if (!id) return;
    try {
      const result = await api<Case>("cases/" + id);
      if (active && selected.value === id) item.value = result;
    } catch (e) {
      if (active) failure(e);
    }
  },
  { immediate: true },
);
function goTo(page: number) {
  perform(async () => {
    const id = selected.value;
    const target = item.value;
    const result = await api<Timeline>(`cases/${id}/timeline?page=${page}`);
    if (target && item.value === target && id === selected.value)
      Object.assign(target, result);
  });
}
function save(move: boolean) {
  perform(async () => {
    const id = selected.value;
    const body = move
      ? { status: next.value, reason: reason.value }
      : {
          kind: kind.value,
          content: content.value,
          event_id: cite.value ? event.value : null,
          task:
            kind.value === "任务"
              ? {
                  ...task.value,
                  executed_at: task.value.executed_at
                    ? new Date(task.value.executed_at).toISOString()
                    : "",
                }
              : null,
        };
    const result = await api<Case>(
      "cases/" +
        id +
        (move ? "/transitions" : "/entries") +
        "?page=" +
        item.value?.event_page,
      { ...body, author: author.value },
    );
    if (selected.value === id) {
      item.value = result;
      clear();
    }
    await refresh();
  });
}
</script>
<template>
  <CasePicker
    ><button class="push" @click="view = 'reports'">
      预览报告
    </button></CasePicker
  >
  <section v-if="item">
    <h2>
      {{ item.title }} <small>{{ item.source }} · {{ item.status }}</small>
    </h2>
    <CaseMembers v-if="isAdmin" :key="item.id" :cid="item.id" />
    <p v-else-if="!item.can_edit" class="chip off">此案件仅可查阅和导出</p>
    <HistoryWindow
      :cid="item.id"
      title="关联告警"
      section="alerts"
      :initial="item.alerts"
      :total="item.alert_count"
      v-slot="{ rows }"
    >
      <div class="row">
        <span v-for="a in rows" :key="a.id" :class="{ warn: !a.current }">
          {{ a.rule }} #{{ a.id }} {{ a.current ? "" : "重算前快照，请核对" }}
        </span>
      </div>
    </HistoryWindow>
    <div class="columns">
      <Evidence
        :key="item.id + '-' + item.event_page"
        :timeline="item"
        :force-utc="!!item.force_utc"
        @page="goTo"
        @select="event = $event"
      />
      <div>
        <form
          v-if="item.can_edit && item.status !== '已关闭'"
          @submit.prevent="save(false)"
        >
          <h3>追加调查记录</h3>
          <select aria-label="记录类型" v-model="kind">
            <option
              v-for="k in [
                '研判',
                '笔记',
                '影响',
                '证据缺口',
                '补证',
                '任务',
                '结论',
                '复核',
              ]"
              :disabled="k === '复核' && item.status !== '待复核'"
            >
              {{ k }}
            </option>
          </select>
          <textarea
            required
            v-model.trim="content"
            maxlength="2000"
            :placeholder="
              kind === '任务'
                ? '建议措施'
                : '记录依据与判断，证据不足可写无法确认'
            "
            aria-label="调查内容"
          ></textarea>
          <template v-if="kind === '任务'">
            <div class="pair">
              <input
                v-model.trim="task.target"
                placeholder="目标"
                aria-label="目标"
                required
              /><input
                v-model.trim="task.owner"
                placeholder="负责人"
                aria-label="负责人"
                required
              />
            </div>
            <label
              >批准状态<select v-model="task.approval">
                <option>待批准</option>
                <option>已批准</option>
                <option>未批准</option>
              </select></label
            >
            <label
              >模拟执行时间（本机时区，可留空）<input
                type="datetime-local"
                v-model="task.executed_at"
            /></label>
            <input
              v-model.trim="task.result"
              placeholder="模拟实际结果"
              aria-label="模拟实际结果"
            /><input
              v-model.trim="task.verification"
              placeholder="复核依据"
              aria-label="复核依据"
            />
          </template>
          <label class="row"
            ><input type="checkbox" v-model="cite" />引用事件 #{{
              item.events.find((e) => e.id === event)?.source_event_id
            }}</label
          >
          <button class="primary wide" :disabled="busy">保存记录</button>
        </form>
        <form v-if="item.can_edit" class="sub" @submit.prevent="save(true)">
          <h3>{{ item.status === "已关闭" ? "重新打开" : "变更状态" }}</h3>
          <select required aria-label="下一状态" v-model="next">
            <option value="">选择下一状态</option>
            <option v-for="s in item.next">{{ s }}</option>
          </select>
          <input
            required
            v-model.trim="reason"
            placeholder="变更理由"
            aria-label="变更理由"
          /><button :disabled="busy">确认变更</button>
          <p>结案前需引用证据、填写结论，在待复核阶段追加本轮复核。</p>
        </form>
      </div>
    </div>
    <HistoryWindow
      :cid="item.id"
      title="调查历史"
      section="entries"
      :initial="item.entries"
      :total="item.entry_count"
      v-slot="{ rows }"
    >
      <div v-for="r in rows" :key="r.id" class="sub">
        <small
          >{{ stamp(r.recorded_at) }} UTC · {{ r.author }} · {{ r.kind }}
          {{ r.event_id ? "· #" + r.source_event_id : "" }}</small
        >
        <div>{{ r.content }}</div>
        <p v-if="r.task">
          {{ r.task.target }} · {{ r.task.owner }} · {{ r.task.approval }}
          {{ r.task.executed_at }} {{ r.task.result }} {{ r.task.verification }}
        </p>
      </div>
    </HistoryWindow>
  </section>
</template>
