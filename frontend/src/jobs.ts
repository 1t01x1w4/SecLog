import { ref } from "vue";
import { ElMessage } from "element-plus";
import { api, refresh, view } from "./api";
export const modes = {
  incremental: "增量分析",
  full: "全量分析",
  unchanged: "没有新增事件",
};
export const states = {
  queued: "排队中",
  running: "分析中",
  done: "已完成",
  failed: "失败",
};
export type Job = {
  id: number;
  source: string;
  actor: string;
  created: string;
  full: number;
  finished: string | null;
  state: keyof typeof states;
  error: string | null;
  result: null | {
    mode: keyof typeof modes;
    generation?: number;
    write_ms?: number;
    scanned: number;
    added: number;
    superseded: number;
  };
};
export const tracking = ref(0);
export async function submitJob(source: string, full = false) {
  const job = await api<Job>("jobs", { source, full });
  tracking.value = job.id;
  view.value = "jobs";
}
export async function finished(job: Job) {
  if (tracking.value !== job.id) return;
  tracking.value = 0;
  if (job.error) {
    ElMessage.error(job.error);
    return;
  }
  const r = job.result;
  if (!r) return;
  await refresh();
  ElMessage.success({
    message:
      modes[r.mode] +
      " · 核对 " +
      r.scanned +
      " 条主事件 · 新增 " +
      r.added +
      " 条告警 · 转历史 " +
      r.superseded +
      " 条",
    duration: 5000,
  });
  if (view.value === "jobs") view.value = "alerts";
}
