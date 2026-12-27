<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, perform, type Case } from "./api";
import HistoryPager from "./HistoryPager.vue";

const props = defineProps<{ item: Case }>();
// Keep only the exclusive boundaries, never previously rendered records.
const boundaries = ref<number[]>([]);
const alerts = ref(props.item.alerts);
const page = computed(() => boundaries.value.length + 1);

function reset() {
  alerts.value = props.item.alerts;
  boundaries.value = [];
}
watch(() => props.item.alerts, reset);

function move(target: number) {
  if (target === 1) return reset();
  const item = props.item;
  const older = target > page.value;
  const cursor = older ? alerts.value[0].id : boundaries.value.at(-2);
  perform(async () => {
    const result = await api<{ items: Case["alerts"] }>(
      `cases/${item.id}/history/alerts?before=${cursor}&size=${item.alerts.length}`,
    );
    if (item !== props.item) return;
    if (older && cursor) boundaries.value.push(cursor);
    else boundaries.value.pop();
    alerts.value = result.items;
  });
}
</script>
<template>
  <HistoryPager
    title="关联告警"
    :page="page"
    :pages="Math.ceil(item.alert_count / item.alerts.length)"
    :total="item.alert_count"
    @move="move"
  />
  <div class="row">
    <span
      v-for="a in alerts.slice().reverse()"
      :key="a.id"
      :class="{ warn: !a.current }"
    >
      {{ a.rule }} #{{ a.id }} {{ a.current ? "" : "重算前快照，请核对" }}
    </span>
  </div>
</template>
