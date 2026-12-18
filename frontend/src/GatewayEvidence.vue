<script setup lang="ts">
import { associationNames as labels, type Log } from "./api";
defineProps<{ event: Log }>();
</script>
<template>
  <div class="gateway">
    <h3>Nginx 对照 · 应用 #{{ event.source_event_id }}</h3>
    <small>应用请求 ID · {{ event.request_id || "缺失" }}</small>
    <p v-if="!event.gateway.length">
      当前快照无网关关联。请核对来源、请求 ID 与分析时间。
    </p>
    <div v-for="link in event.gateway" :key="link.alert_id ?? 0" class="sub">
      <b
        :class="
          link.state === 'matched'
            ? 'link-ok'
            : link.state === 'candidate'
              ? 'amber'
              : 'warn'
        "
        >{{ labels[link.state] }}</b
      >
      <small v-if="link.alert_id"> · 告警 #{{ link.alert_id }}</small>
      <p>{{ link.reason }}</p>
      <p v-if="link.total > link.requests.length">
        共 {{ link.total }} 条，仅展示前 {{ link.requests.length }} 条。
      </p>
      <div v-for="r in link.requests" :key="r.id" class="gateway-row">
        <b :class="{ warn: r.status >= 400 }"
          >HTTP {{ r.status }} · {{ r.body_bytes_sent }} B</b
        >
        <div>{{ r.note }}</div>
        <div>
          {{ r.method }} · {{ r.action }} {{ r.object_id }} ·
          {{ r.observed_ip }}
        </div>
        <div>请求 ID · {{ r.request_id || "缺失" }}</div>
        <div>
          {{ r.occurred_at_utc }}（{{ r.delta_seconds > 0 ? "+" : ""
          }}{{ r.delta_seconds }} 秒）
        </div>
        <div>网关批次 #{{ r.import_id }} · 第 {{ r.row_no }} 行</div>
        <code>SHA-256 · {{ r.sha256 }}</code>
      </div>
    </div>
    <p v-if="event.gateway.length">
      响应体字节不能证明完整接收、接收人身份或用途。候选与冲突不计作已匹配。
    </p>
  </div>
</template>
<style scoped>
.gateway {
  overflow-wrap: anywhere;
  min-width: 0;
}
.gateway-row {
  padding: 10px 12px;
  background: #f2f6f7;
  border-radius: 6px;
  margin: 8px 0;
  font-size: 13px;
}
.link-ok {
  color: var(--brand);
}
</style>
