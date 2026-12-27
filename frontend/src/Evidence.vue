<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElPagination } from "element-plus";
import { associationNames, busy, type Timeline } from "./api";
import GatewayEvidence from "./GatewayEvidence.vue";
import PeerEvidence from "./PeerEvidence.vue";
const props = defineProps<{
  timeline: Timeline;
  forceUtc?: boolean;
  focusId?: number;
}>();
const events = computed(() => props.timeline.events);
const utc = computed(
  () =>
    props.forceUtc ||
    events.value.some(
      (e) =>
        e.kind === "windows" ||
        e.refs[0]?.timezone !== events.value[0]?.refs[0]?.timezone,
    ),
);
const selected = ref(0);
const current = computed(() => events.value[selected.value]);
const emit = defineEmits<{ select: [id: number]; page: [page: number] }>();
const track = ref<HTMLElement>();
function focusSelected() {
  const button =
    track.value?.querySelector<HTMLButtonElement>("button.selected");
  button?.focus({ preventScroll: true });
  button?.scrollIntoView({ block: "center" });
}
defineExpose({ focusSelected });
watch(
  [events, () => props.focusId],
  ([items, focus]) => {
    const index = items.findIndex((item) => item.id === focus);
    if (index >= 0) selected.value = index;
    else if (selected.value >= items.length) selected.value = 0;
  },
  { immediate: true },
);
watch(
  current,
  (e) => {
    if (e) emit("select", e.id);
  },
  { immediate: true },
);
</script>
<template>
  <div class="evidence" v-if="current">
    <div>
      <h3>
        证据时间线 · {{ timeline.event_total }} 条{{ utc ? " · UTC" : "" }}
      </h3>
      <div
        v-if="timeline.event_total > timeline.event_size"
        class="timeline-pages"
      >
        <small
          >第 {{ timeline.event_page }} /
          {{ Math.ceil(timeline.event_total / timeline.event_size) }} 页</small
        >
        <ElPagination
          size="small"
          :disabled="busy"
          layout="prev,next,jumper"
          :page-size="timeline.event_size"
          :total="timeline.event_total"
          :current-page="timeline.event_page"
          @current-change="emit('page', $event)"
        />
      </div>
      <div ref="track" class="track">
        <button
          v-for="(e, i) in events"
          :key="e.id"
          :class="{ selected: selected === i }"
          @click="selected = i"
        >
          <span
            >{{ (utc ? e.occurred_at_utc : e.observed_local).slice(11, 19) }} ·
            {{ e.kind !== "audit" ? e.host : "#" + e.source_event_id }}</span
          >
          <strong :class="{ warn: e.outcome === 'FAIL' }"
            >{{ e.event_code || e.action }} {{ e.outcome }}</strong
          >
          <small
            >{{ e.role }} · {{ e.actor_id || "未知账号" }} {{ e.object_id }}
            <b v-if="e.gateway.length"
              >·
              {{ associationNames[e.gateway[e.gateway.length - 1].state] }}</b
            ></small
          >
        </button>
      </div>
    </div>
    <div>
      <h3>原始事件 #{{ current.source_event_id }}</h3>
      <dl>
        <template v-if="current.kind !== 'windows'"
          ><dt>当地时间</dt>
          <dd>
            {{ current.observed_local }} · {{ current.refs[0]?.timezone }}
          </dd></template
        >
        <dt>UTC</dt>
        <dd>{{ current.occurred_at_utc }}</dd>
        <template v-if="current.kind === 'windows'">
          <dt>目标计算机</dt>
          <dd>{{ current.host }}</dd>
          <dt>事件 / 记录号</dt>
          <dd>{{ current.event_code }} / {{ current.record_id }}</dd>
          <dt>登录类型</dt>
          <dd>{{ current.logon_type }}</dd>
          <dt>域 / 目标账号</dt>
          <dd>
            {{ current.account_domain || "未知" }} /
            {{ current.actor_id || "未知" }}
          </dd>
          <dt>认证包 / 来源端口</dt>
          <dd>
            {{ current.auth_method || "未知" }} /
            {{ current.remote_port ?? "未知" }}
          </dd>
          <template v-if="current.failure_status"
            ><dt>失败状态</dt>
            <dd>{{ current.failure_status }}</dd></template
          >
        </template>
        <template v-else-if="current.kind === 'linux'"
          ><dt>目标主机</dt>
          <dd>{{ current.host }}</dd>
          <dt>认证方式 / 来源端口</dt>
          <dd>{{ current.auth_method }} / {{ current.remote_port }}</dd>
          <dt>尝试账号</dt>
          <dd>
            {{ current.actor_id }}
            {{ current.invalid_user ? "（无效用户）" : "" }}
          </dd></template
        ><template v-else
          ><dt>账号 / 对象</dt>
          <dd>
            {{ current.actor_id || "未知" }} / {{ current.object_id || "未知" }}
          </dd>
        </template>
        <dt>观察地址</dt>
        <dd>{{ current.observed_ip || "未知" }}</dd>
        <dt>告警引用</dt>
        <dd>{{ current.alert_ids }}</dd>
      </dl>
      <p v-if="current.has_login">同账号有成功登录记录，无法确认同一会话。</p>
      <div
        class="sub"
        v-for="r in current.refs"
        :key="r.import_id + '-' + r.row_no"
      >
        批次 #{{ r.import_id }} ·
        {{ current.kind === "windows" ? "事件序号" : "行" }} {{ r.row_no
        }}<code>SHA-256 · {{ r.sha256 }}</code>
      </div>
      <p>相同 IP 仅为线索。等时事件按 ID 排列。</p>
      <p v-if="current.kind === 'linux'">
        认证成功只作上下文。请核对主机、账号授权与会话记录。
      </p>
      <p v-else-if="current.kind === 'windows'">
        4624 仅作上下文，请核实目标计算机和登录会话。
      </p>
      <GatewayEvidence v-else :event="current" />
      <PeerEvidence :event="current" />
    </div>
  </div>
</template>
