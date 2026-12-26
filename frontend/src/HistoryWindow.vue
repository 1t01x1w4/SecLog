<script setup lang="ts" generic="T extends { id: number }">
import { computed, ref, shallowRef, watch } from "vue";
import { api, busy, perform } from "./api";

const props = defineProps<{
  cid: number;
  section: "alerts" | "entries";
  title: string;
  initial: T[];
  total: number;
}>();

type WindowPage = { items: T[]; next_before: number | null };
const current = shallowRef<WindowPage>();
// Keep only the exclusive boundaries, never previously rendered records.
const boundaries = ref<number[]>([]);
const rows = computed(() =>
  (current.value?.items ?? props.initial).slice().reverse(),
);
const older = computed(() =>
  current.value
    ? current.value.next_before
    : props.total > props.initial.length
      ? props.initial[0]?.id
      : null,
);
watch(
  () => props.initial,
  () => {
    current.value = undefined;
    boundaries.value = [];
  },
);
function move(back: boolean) {
  const cursor = back ? older.value : boundaries.value.at(-2);
  const initial = props.initial;
  perform(async () => {
    const page = cursor
      ? await api<WindowPage>(
          `cases/${props.cid}/history/${props.section}?before=${cursor}&size=${initial.length}`,
        )
      : undefined;
    if (initial !== props.initial) return;
    if (back && cursor) boundaries.value.push(cursor);
    else boundaries.value.pop();
    current.value = page;
  });
}
</script>

<template>
  <div class="history-header row">
    <h3>{{ title }} · {{ total }} 条</h3>
    <div
      role="group"
      v-if="total > initial.length"
      :aria-label="title"
      class="row"
    >
      <button
        type="button"
        :disabled="busy || !boundaries.length"
        @click="move(false)"
      >
        较新
      </button>
      <small aria-live="polite"
        >第 {{ boundaries.length + 1 }} /
        {{ Math.ceil(total / initial.length) }} 页</small
      >
      <button type="button" :disabled="busy || !older" @click="move(true)">
        更早
      </button>
      <button
        v-if="boundaries.length > 1"
        type="button"
        :disabled="busy"
        @click="
          current = undefined;
          boundaries = [];
        "
      >
        返回首页
      </button>
    </div>
  </div>
  <slot :rows="rows" />
</template>

<style scoped>
.history-header {
  justify-content: space-between;
  margin-block: 1rem 0.5rem;
}
.history-header h3 {
  margin: 0;
}
.history-header [role="group"] {
  gap: 0.5rem;
}
</style>
