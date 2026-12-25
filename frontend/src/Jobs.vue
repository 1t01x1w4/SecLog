<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch, computed } from "vue";
import {
  api,
  failure,
  stamp,
  perform,
  readonlyUser,
  busy,
  view,
  batches,
} from "./api";
import { type Job, states, modes, submitJob, finished, tracking } from "./jobs";
const rows = ref<Job[]>([]),
  source = ref(batches.value[0]?.source || "");
const pending = computed(
  () => new Set(batches.value.filter((b) => !b.analyzed).map((b) => b.source)),
);
let loading = false;
let timer: number | undefined,
  active = true;
async function load() {
  if (loading) return;
  loading = true;
  clearTimeout(timer);
  try {
    rows.value = await api<Job[]>("jobs");
    if (!active) return;
    const job = rows.value.find((j) => j.id === tracking.value);
    if (job && (job.state === "done" || job.state === "failed"))
      await finished(job);
  } catch (e) {
    failure(e);
  } finally {
    loading = false;
    if (active)
      timer = window.setTimeout(
        load,
        rows.value.some((j) => !j.finished) || tracking.value ? 1000 : 6000,
      );
  }
}
watch(tracking, (id) => {
  if (id) void load();
});
onMounted(load);
onUnmounted(() => {
  active = false;
  tracking.value = 0;
  clearTimeout(timer);
});
</script>
<template>
  <section>
    <div class="row">
      <h2>后台分析</h2>
      <button class="push" @click="view = 'alerts'">查看告警</button>
    </div>
    <p>
      最近 50 个任务，时间均为
      UTC。可离开此页继续调查，刷新后可回看结果。停留在此页时，新提交的任务完成后自动打开告警队列。
    </p>
    <form
      v-if="!readonlyUser"
      class="row"
      @submit.prevent="perform(() => submitJob(source))"
    >
      <select aria-label="分析来源" required v-model="source">
        <option
          v-for="s in new Set(batches.map((b) => b.source))"
          :key="s"
          :value="s"
        >
          {{ s }}{{ pending.has(s) ? " · 待分析" : "" }}
        </option>
      </select>
      <button class="primary" :disabled="busy || !source">提交分析</button>
    </form>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>编号 / 来源</th>
            <th>状态</th>
            <th>提交人</th>
            <th>提交时间</th>
            <th>完成时间</th>
            <th>分析结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="j in rows" :key="j.id">
            <td>#{{ j.id }} · {{ j.source }}</td>
            <td>
              <span class="chip" :class="{ bad: j.error }">{{
                states[j.state]
              }}</span>
            </td>
            <td>{{ j.actor }}</td>
            <td>{{ stamp(j.created) }}</td>
            <td>{{ j.finished ? stamp(j.finished) : "—" }}</td>
            <td>
              <template v-if="j.result"
                ><span v-if="j.result.generation"
                  >第 {{ j.result.generation }} 代 · </span
                >{{ modes[j.result.mode] }} · 核对 {{ j.result.scanned }} 条 ·
                新增 {{ j.result.added }} · 转历史 {{ j.result.superseded
                }}<span v-if="j.result.write_ms !== undefined">
                  · 写回 {{ j.result.write_ms }} ms</span
                ></template
              ><template v-else>{{
                j.error || (j.full ? "强制全量" : "自动选择")
              }}</template
              ><button
                v-if="j.error && !readonlyUser"
                class="link"
                @click="perform(() => submitJob(j.source, !!j.full))"
              >
                重试
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!rows.length">暂无任务，请先导入日志。</p>
  </section>
</template>
