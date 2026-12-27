<script setup lang="ts">
import { busy } from "./api";
defineProps<{ title: string; total: number; page: number; pages: number }>();
defineEmits<{ move: [page: number] }>();
</script>

<template>
  <div class="history-header row">
    <h3>{{ title }} · {{ total }} 条</h3>
    <div role="group" v-if="pages > 1" :aria-label="title" class="row">
      <button
        type="button"
        :disabled="busy || page === 1"
        @click="$emit('move', page - 1)"
      >
        较新
      </button>
      <small aria-live="polite">第 {{ page }} / {{ pages }} 页</small>
      <button
        type="button"
        :disabled="busy || page === pages"
        @click="$emit('move', page + 1)"
      >
        更早
      </button>
      <button
        v-if="page > 2"
        type="button"
        :disabled="busy"
        @click="$emit('move', 1)"
      >
        返回首页
      </button>
    </div>
  </div>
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
