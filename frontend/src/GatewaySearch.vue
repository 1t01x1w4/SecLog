<script setup lang="ts">
import { reactive, ref, watch } from "vue";
import { ElPagination } from "element-plus";
import {
  api,
  query,
  failure,
  type Page,
  type GatewayRow,
  type Log,
} from "./api";
const props = defineProps<{ source: string; batch: number }>();
const filters = reactive({
  source: props.source,
  request_id: "",
  status: "",
  ip: "",
  start: "",
  end: "",
});
const page = ref(1);
const logs = ref<Page<GatewayRow & { source: string; refs: Log["refs"] }>>({
  items: [],
  total: 0,
});
async function search(n: number) {
  const result = await api<typeof logs.value>("gateway?" + query(filters, n));
  logs.value = result;
  page.value = n;
}
watch(
  () => props.batch,
  () => {
    filters.source = props.source;
    search(1).catch(failure);
  },
  { immediate: true },
);
</script>
<template>
  <form class="row" @submit.prevent="search(1).catch(failure)">
    <input
      v-model.trim="filters.source"
      aria-label="网关来源"
      placeholder="来源实例"
    />
    <input
      v-model.trim="filters.request_id"
      aria-label="网关请求 ID"
      placeholder="请求 ID"
    />
    <input v-model.trim="filters.ip" aria-label="网关地址" placeholder="地址" />
    <input
      v-model="filters.status"
      aria-label="HTTP 状态码"
      placeholder="HTTP 状态码"
      type="number"
      min="100"
      max="599"
    />
    <label
      >起始 UTC<input type="datetime-local" v-model="filters.start"
    /></label>
    <label>截止 UTC<input type="datetime-local" v-model="filters.end" /></label>
    <button>查询</button>
  </form>
  <div class="scroll">
    <table>
      <thead>
        <tr>
          <th>时间 UTC</th>
          <th>来源实例</th>
          <th>请求 ID</th>
          <th>地址</th>
          <th>动作 / 对象</th>
          <th>HTTP</th>
          <th>响应体字节</th>
          <th>批次 / 行</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in logs.items" :key="r.id">
          <td>{{ r.occurred_at_utc.replace("+00:00", "") }}</td>
          <td>{{ r.source }}</td>
          <td>{{ r.request_id || "缺失" }}</td>
          <td>{{ r.observed_ip }}</td>
          <td>{{ r.method }} · {{ r.action }} {{ r.object_id }}</td>
          <td :class="{ warn: r.status >= 400 }">{{ r.status }}</td>
          <td>{{ r.body_bytes_sent }}</td>
          <td>
            <details
              v-for="ref in r.refs"
              :key="ref.import_id + '-' + ref.row_no"
            >
              <summary>#{{ ref.import_id }} / {{ ref.row_no }}</summary>
              <code>{{ ref.sha256 }}</code>
            </details>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-if="!logs.total">暂无网关记录。请先按相同来源实例导入 Nginx 日志。</p>
  <ElPagination
    v-else
    layout="total,prev,pager,next"
    :page-size="15"
    :total="logs.total"
    :current-page="page"
    @current-change="search($event).catch(failure)"
  />
</template>
