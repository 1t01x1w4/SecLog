<script setup lang="ts">
import { watch, ref } from "vue";
import { api, selected, failure } from "./api";
import CasePicker from "./CasePicker.vue";
import { Download } from "@lucide/vue";
const report = ref("");
watch(
  selected,
  async (id) => {
    report.value = "";
    if (!id) return;
    try {
      const result = await api<string>(
        "cases/" + id + "/report.md?preview=true",
      );
      if (id === selected.value) report.value = result;
    } catch (e) {
      failure(e);
    }
  },
  { immediate: true },
);
function download(ext: "html" | "md") {
  const a = document.createElement("a");
  a.href = "/api/cases/" + selected.value + "/report." + ext;
  a.download = "IR-" + String(selected.value).padStart(3, "0") + "." + ext;
  a.click();
}
</script>
<template>
  <CasePicker
    ><button class="push" :disabled="!report" @click="download('md')">
      <Download />导出 Markdown</button
    ><button class="primary" :disabled="!report" @click="download('html')">
      <Download />导出 HTML
    </button></CasePicker
  >
  <section v-if="report">
    <h2>脱敏预览</h2>
    <p>
      下方为 Markdown 预览。HTML
      按当前案件生成，可离线查看和打印。分享前请核对自由文本、人员名称和事件编号。
    </p>
    <pre>{{ report }}</pre>
  </section>
</template>
