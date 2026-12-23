<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  api,
  author,
  busy,
  roles,
  stamp,
  perform,
  failure,
  type Role,
  type User,
} from "./api";
type Account = User & { created: string; enabled: number; selected: Role };
const rows = ref<Account[]>([]),
  name = ref(""),
  password = ref(""),
  role = ref<Role>("viewer");
async function load() {
  const accounts = await api<Omit<Account, "selected">[]>("users");
  rows.value = accounts.map((row) => ({ ...row, selected: row.role }));
}
onMounted(() => load().catch(failure));
function create() {
  perform(async () => {
    await api("users", {
      name: name.value,
      password: password.value,
      role: role.value,
    });
    name.value = password.value = "";
    await load();
  });
}
function change(row: Account, enabled: boolean) {
  perform(async () => {
    await api("users/" + encodeURIComponent(row.name), {
      role: enabled === !!row.enabled ? row.selected : row.role,
      enabled,
    });
    await load();
  });
}
</script>
<template>
  <div class="import-grid">
    <section>
      <h2>新建账号</h2>
      <form @submit.prevent="create">
        <label
          >账号<input
            required
            v-model.trim="name"
            maxlength="40"
            placeholder="字母、数字、汉字或 . _ -，不能以点开头"
        /></label>
        <label
          >初始口令<input
            type="password"
            autocomplete="new-password"
            required
            minlength="12"
            maxlength="128"
            v-model="password"
            placeholder="12 至 128 个字符"
        /></label>
        <label
          >角色<select v-model="role">
            <option v-for="(label, key) in roles" :key="key" :value="key">
              {{ label }}
            </option>
          </select></label
        >
        <button class="primary" :disabled="busy">创建账号</button>
      </form>
      <p>
        原始日志在本机共享。案件与报告需在「案件工作台」单独授权。分析员可以创建案件，管理员可查看所有案件并管理授权。
      </p>
    </section>
    <section>
      <h2>本机用户</h2>
      <p>保存角色或停用账号会结束该用户的已有会话。自己的管理权限不可更改。</p>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>账号 / 创建时间（UTC）</th>
              <th>角色</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in rows" :key="r.name">
              <td>
                {{ r.name }}<br /><small>{{ stamp(r.created) }}</small>
              </td>
              <td>
                <select
                  v-model="r.selected"
                  :disabled="author === r.name"
                  :aria-label="r.name + ' 的角色'"
                >
                  <option v-for="(label, key) in roles" :key="key" :value="key">
                    {{ label }}
                  </option>
                </select>
              </td>
              <td>{{ r.enabled ? "启用" : "停用" }}</td>
              <td>
                <div class="row" v-if="author !== r.name">
                  <button
                    :disabled="busy || r.selected === r.role"
                    @click="change(r, !!r.enabled)"
                  >
                    保存</button
                  ><button :disabled="busy" @click="change(r, !r.enabled)">
                    {{ r.enabled ? "停用" : "启用" }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>
