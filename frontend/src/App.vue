<script setup lang="ts">
import { onMounted } from "vue";
import {
  ShieldCheck,
  Database,
  RadioTower,
  FolderOpen,
  FileText,
  UserRound,
  FlaskConical,
} from "@lucide/vue";
import { view, author, refresh, perform, busy } from "./api";
import Imports from "./Imports.vue";
import Alerts from "./Alerts.vue";
import Cases from "./Cases.vue";
import Reports from "./Reports.vue";
const pages = [
  { name: "日志导入", icon: Database, page: Imports },
  { name: "告警队列", icon: RadioTower, page: Alerts },
  { name: "案件工作台", icon: FolderOpen, page: Cases },
  { name: "调查报告", icon: FileText, page: Reports },
];
onMounted(() => perform(refresh));
</script>
<template>
  <header>
    <div class="shell">
      <strong><ShieldCheck />SecLog</strong>
      <nav>
        <button
          v-for="(p, i) in pages"
          :key="i"
          :class="{ active: view === i }"
          @click="view = i"
        >
          <component :is="p.icon" />{{ p.name }}
        </button>
      </nav>
      <label class="operator"
        ><UserRound /><input
          aria-label="当前操作人"
          v-model.trim="author"
          maxlength="100"
          placeholder="操作人"
      /></label>
    </div>
  </header>
  <main class="shell">
    <div class="row heading">
      <h1>{{ pages[view].name }}</h1>
      <span class="badge"><FlaskConical />模拟演练</span
      ><small class="push">{{
        busy ? "正在处理…" : "单机离线 · 仅记录模拟处置"
      }}</small>
    </div>
    <component :is="pages[view].page" />
  </main>
</template>
