<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import {
  api,
  isAdmin,
  busy,
  perform,
  failure,
  refresh,
  view,
  batches,
} from "./api";
type Rule = {
  rule: string;
  title: string;
  hint: string;
  version: string;
  minutes: number;
  threshold: number;
  enabled: boolean;
};
const rules = ref<Rule[]>([]);
const draft = ref<Rule>();
async function load() {
  rules.value = await api<Rule[]>("rules");
}
onMounted(() => load().catch(failure));
function save() {
  const r = draft.value;
  if (!r) return;
  perform(async () => {
    const { version, enabled, minutes, threshold } = r;
    await api("rules/" + r.rule, { version, enabled, minutes, threshold });
    draft.value = undefined;
    await Promise.all([refresh(), load()]);
    ElMessage.success("规则已保存，请按来源提交分析");
  });
}
</script>
<template>
  <section>
    <div class="row">
      <h2>检测规则</h2>
      <span class="chip"
        >{{ rules.filter((r) => r.enabled).length }} /
        {{ rules.length }} 启用</span
      >
      <button
        class="push"
        v-if="!batches.every((b) => b.analyzed)"
        @click="view = 'jobs'"
      >
        前往分析待更新来源
      </button>
    </div>
    <p>
      修改全局规则后，各来源下次分析会自动全量重算。旧案件保留原告警版本。{{
        isAdmin ? "" : "仅管理员可修改规则。"
      }}
    </p>
    <div class="rule-line" v-for="r in rules" :key="r.rule">
      <div>
        <strong>{{ r.rule }} · {{ r.title }}</strong>
        <small>v{{ r.version }}</small>
        <p>{{ r.hint }}</p>
      </div>
      <span class="chip" :class="{ off: !r.enabled }">{{
        r.enabled ? "已启用" : "已停用"
      }}</span>
      <button
        v-if="isAdmin"
        @click="draft = { ...r, enabled: !!r.enabled }"
        :aria-label="'配置 ' + r.rule"
      >
        配置
      </button>
      <form
        v-if="draft && draft.rule === r.rule"
        class="row edit-rule"
        @submit.prevent="save"
      >
        <label class="row"
          ><input type="checkbox" v-model="draft.enabled" />启用规则</label
        >
        <template v-if="r.rule !== 'R03'"
          ><label
            >时间窗口（分钟）<input
              type="number"
              required
              min="1"
              max="1440"
              v-model.number="draft.minutes"
          /></label>
          <label
            >{{ r.rule === "R02" ? "不同对象数" : "失败次数"
            }}<input
              type="number"
              required
              min="1"
              max="10000"
              v-model.number="draft.threshold" /></label
        ></template>
        <button class="primary" :disabled="busy">保存版本</button
        ><button type="button" @click="draft = undefined">取消</button>
      </form>
    </div>
  </section>
</template>
