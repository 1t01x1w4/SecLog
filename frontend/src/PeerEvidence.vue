<script setup lang="ts">
import { logTypes, type Log } from "./api";
defineProps<{ event: Log }>();
</script>
<template>
  <section class="peers" v-if="event.peers.length">
    <h3>跨源候选 · {{ event.observed_ip }}</h3>
    <p>
      同一来源实例、同一地址、前后 120 秒内，每类最多展示最近 3
      条。共享出口和时钟偏差可能造成误关联，不能据此认定同一身份或会话。
    </p>
    <div
      v-for="group in event.peers"
      :key="group.kind + '-' + group.alert_id"
      class="sub"
    >
      <strong
        >{{ logTypes[group.kind] }} · 显示 {{ group.events.length }} /
        {{ group.total }} 条</strong
      >
      <span v-if="group.alert_id"> · 告警 #{{ group.alert_id }}</span>
      <details v-for="p in group.events" :key="p.id">
        <summary>
          {{ p.occurred_at_utc.slice(0, 19).replace("T", " ") }} UTC（{{
            p.delta_seconds > 0 ? "+" : ""
          }}{{ p.delta_seconds }} 秒） · {{ p.event_code || p.action }}
          {{ p.outcome }} · {{ p.host || p.source_event_id }}
        </summary>
        <div>
          {{ p.account_domain ? p.account_domain + " / " : ""
          }}{{ p.actor_id || "未知账号" }}
          <span v-if="p.record_id"
            >· 记录 {{ p.record_id }} · 登录类型 {{ p.logon_type }}</span
          >
        </div>
        批次 #{{ p.import_id }} · {{ p.kind === "windows" ? "事件序号" : "行" }}
        {{ p.row_no }}
        <code>SHA-256 · {{ p.sha256 }}</code>
      </details>
    </div>
  </section>
</template>
<style scoped>
.peers {
  padding: 0;
  border: 0;
  box-shadow: none;
  overflow-wrap: anywhere;
}
summary {
  cursor: pointer;
  padding: 0.4rem 0;
  line-height: 1.5;
}
</style>
