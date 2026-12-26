import { computed, ref } from "vue";
import { ElMessage } from "element-plus";
export type GatewayRow = {
  id: number;
  request_id: string;
  observed_ip: string;
  occurred_at_utc: string;
  action: string;
  object_id: string;
  method: string;
  status: number;
  body_bytes_sent: number;
  import_id: number;
  row_no: number;
};
export type Association = {
  state: "matched" | "candidate" | "conflict";
  reason: string;
  alert_id: number | null;
  total: number;
  requests: (GatewayRow & {
    sha256: string;
    delta_seconds: number;
    note: string;
  })[];
};
export const associationNames = {
  matched: "请求级匹配",
  candidate: "候选",
  conflict: "冲突",
};
export const logTypes = {
  audit: "应用",
  nginx: "Nginx",
  linux: "Linux SSH",
  windows: "Windows",
} as const;
export type Batch = {
  kind: keyof typeof logTypes;
  ignored: number;
  log_year: number | null;
  id: number;
  source: string;
  timezone: string;
  sha256: string;
  added: number;
  duplicates: number;
  rejected: number;
  conflicts: number;
  analyzed: number;
  received_at: string;
};
type EventRef = {
  kind: "audit" | "linux" | "windows";
  host: string;
  id: number;
  source_event_id: string;
  actor_id: string;
  action: string;
  outcome: string;
  occurred_at_utc: string;
  account_domain: string | null;
  record_id: string | null;
  event_code: number | null;
  logon_type: number | null;
};
type PeerGroup = {
  kind: EventRef["kind"];
  total: number;
  alert_id: number | null;
  events: (EventRef & {
    delta_seconds: number;
    import_id: number;
    row_no: number;
    sha256: string;
  })[];
};
export type Log = EventRef & {
  failure_status: string | null;
  peers: PeerGroup[];
  auth_method: string;
  remote_port: number | null;
  invalid_user: number;
  request_id: string;
  gateway: Association[];
  source: string;
  observed_local: string;
  object_id: string;
  observed_ip: string;
  role: string;
  alert_ids: string;
  has_login?: number;
  refs: {
    import_id: number;
    row_no: number;
    sha256: string;
    timezone: string;
    log_year: number | null;
  }[];
};
export type Timeline = {
  event_total: number;
  event_size: number;
  event_page: number;
  events: Log[];
};
export type Alert = Timeline & {
  id: number;
  source: string;
  title: string;
  rule: string;
  status: string;
  group_key: string;
  severity: string;
  triggered_at: string;
  current: number;
  hint: string;
  trigger_id: string;
  reviews: {
    author: string;
    reason: string;
    status: string;
    recorded_at: string;
  }[];
};
export type Case = Timeline & {
  can_edit: boolean;
  id: number;
  title: string;
  owner: string;
  source: string;
  status: string;
  next: string[];
  force_utc: number;
  alert_count: number;
  entry_count: number;
  alerts: Pick<Alert, "id" | "current" | "rule">[];
  entries: {
    id: number;
    kind: string;
    author: string;
    content: string;
    recorded_at: string;
    event_id: number | null;
    source_event_id: string | null;
    task: Task | null;
  }[];
};
export type Task = {
  target: string;
  owner: string;
  approval: string;
  executed_at: string;
  result: string;
  verification: string;
};
export type Page<T> = { items: T[]; total: number };
export const roles = { admin: "管理员", analyst: "分析员", viewer: "只读用户" };
export type Role = keyof typeof roles;
export type User = { name: string; role: Role };
export const user = ref<User>();
export const author = computed(() => user.value?.name ?? "");
export const readonlyUser = computed(() => user.value?.role === "viewer");
export const isAdmin = computed(() => user.value?.role === "admin");
export const batches = ref<Batch[]>([]);
export const cases = ref<Case[]>([]);
export const selected = ref(0);
export type View =
  | "overview"
  | "imports"
  | "alerts"
  | "cases"
  | "reports"
  | "jobs"
  | "rules"
  | "users"
  | "audit";
export const view = ref<View>("overview");
let nextAlerts = { source: "", status: "" };
export function showAlerts(source = "", status = "") {
  nextAlerts = { source, status };
  view.value = "alerts";
}
export function takeAlertFilters() {
  const filters = nextAlerts;
  nextAlerts = { source: "", status: "" };
  return filters;
}
export const busy = ref(false);
export const stamp = (s: string) => s.slice(0, 19).replace("T", " ");
export async function api<T>(path: string, body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  const res = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: {
      "X-SecLog": "1",
      ...(!form && body ? { "Content-Type": "application/json" } : {}),
    },
    body: form ? body : JSON.stringify(body),
  });
  if (res.status === 401 && user.value) location.reload();
  if (!res.ok)
    throw new Error(
      (await res.json().catch(() => null))?.detail ||
        "请求未完成，请检查本地服务",
    );
  return path.split("?")[0].endsWith(".md")
    ? ((await res.text()) as T)
    : res.json();
}
export function failure(e: unknown) {
  ElMessage.error(e instanceof Error ? e.message : "操作失败");
}
export async function perform(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  try {
    await action();
  } catch (e) {
    failure(e);
  } finally {
    busy.value = false;
  }
}
export async function refresh() {
  batches.value = await api<Batch[]>("imports");
  cases.value = await api<Case[]>("cases");
  if (!cases.value.some((c) => c.id === selected.value))
    selected.value = cases.value[0]?.id || 0;
}
export function query(filters: Record<string, string>, page: number) {
  const params = new URLSearchParams({ page: String(page), size: "15" });
  for (const [k, v] of Object.entries(filters))
    if (v) params.set(k, ["start", "end"].includes(k) ? v + "Z" : v);
  return params.toString();
}
