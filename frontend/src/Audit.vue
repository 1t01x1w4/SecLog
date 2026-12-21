<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElPagination } from "element-plus";
import { api, stamp, failure, type Page } from "./api";
type RecordRow = {
  id: number;
  actor: string;
  action: string;
  target: string;
  recorded: string;
  status: number;
};
const data = ref<Page<RecordRow>>({ items: [], total: 0 }),
  page = ref(1),
  actor = ref("");
const labels: Record<string, string> = {
  submit: "提交分析",
  recalculate: "同步分析",
  create: "创建案件",
  attach: "关联告警",
  append: "追加调查记录",
  transition: "变更案件状态",
  review: "告警研判",
  new_user: "新建账号",
  change_user: "更新账号",
  update_rule: "更新规则",
};
let request = 0;
async function load(n: number) {
  const ticket = ++request;
  const result = await api<Page<RecordRow>>(
    "audit?page=" + n + "&actor=" + encodeURIComponent(actor.value),
  );
  if (ticket === request) {
    data.value = result;
    page.value = n;
  }
}
onMounted(() => load(1).catch(failure));
</script>
<template>
  <section>
    <form class="row" @submit.prevent="load(1).catch(failure)">
      <input
        v-model.trim="actor"
        aria-label="审计账号"
        placeholder="按完整账号查询，留空显示全部"
      /><button class="primary">查询记录</button>
    </form>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <th>编号</th>
            <th>时间（UTC）</th>
            <th>账号</th>
            <th>操作</th>
            <th>对象</th>
            <th>结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.items" :key="r.id">
            <td>#{{ r.id }}</td>
            <td>{{ stamp(r.recorded) }}</td>
            <td>{{ r.actor }}</td>
            <td>{{ labels[r.action] || r.action }}</td>
            <td>{{ r.target || "—" }}</td>
            <td>
              <span class="chip" :class="{ bad: r.status >= 400 }">{{
                r.status
              }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <ElPagination
      layout="total,prev,pager,next"
      :total="data.total"
      :current-page="page"
      :page-size="20"
      @current-change="load($event).catch(failure)"
    />
  </section>
</template>
