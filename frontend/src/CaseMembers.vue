<script setup lang="ts">
import { ref } from "vue";
import { api, busy, roles, perform, type Role } from "./api";
const props = defineProps<{ cid: number }>();
type Permission = "read" | "edit" | "remove";
type Member = {
  name: string;
  role: Role;
  enabled: number;
  permission: Permission;
};
const members = ref<Member[]>(),
  drafts = ref<Record<string, Permission>>({});
const saved = ref("");
const path = "cases/" + props.cid + "/members";
function load(username?: string) {
  perform(async () => {
    const body = username
      ? { username, permission: drafts.value[username] }
      : undefined;
    const result = await api<Member[]>(path, body);
    const pending = new Map(
      members.value
        ?.filter(
          (m) => m.name !== username && drafts.value[m.name] !== m.permission,
        )
        .map((m) => [m.name, drafts.value[m.name]]),
    );
    members.value = result;
    drafts.value = Object.fromEntries(
      result.map((m) => [m.name, pending.get(m.name) ?? m.permission]),
    );
    if (username) saved.value = username;
  });
}
</script>
<template>
  <details
    class="members"
    @toggle="($event.target as HTMLDetailsElement).open && load()"
  >
    <summary>案件权限</summary>
    <p>
      管理员可访问所有案件。授权适用于本案、关联告警和报告，负责人名称不授予访问权。
    </p>
    <p v-if="members && !members.length">
      请先在「用户权限」创建分析员或只读账号。
    </p>
    <p v-if="saved" role="status">已更新 {{ saved }} 的案件权限</p>
    <div class="row member" v-for="m in members" :key="m.name">
      <strong>{{ m.name }}</strong><small
        >{{ roles[m.role] }}{{ m.enabled ? "" : " · 已停用" }}</small
      >
      <select
        class="push"
        :disabled="busy"
        @change="saved = ''"
        v-model="drafts[m.name]"
        :aria-label="m.name + ' 的案件权限'"
      >
        <option value="remove">无权限</option>
        <option value="read" :disabled="!m.enabled">仅查阅与导出</option>
        <option v-if="m.role === 'analyst'" value="edit" :disabled="!m.enabled">
          可编辑
        </option>
      </select>
      <button
        :disabled="busy || drafts[m.name] === m.permission"
        @click="load(m.name)"
      >
        保存权限
      </button>
    </div>
  </details>
</template>
<style scoped>
.members {
  background: var(--soft);
  padding: 10px 14px;
  margin: 12px 0;
  border-radius: 8px;
}
summary {
  cursor: pointer;
  color: var(--brand);
  font-weight: 600;
}
.member {
  padding: 6px 0;
  overflow-wrap: anywhere;
}
.member select {
  max-width: 165px;
}
</style>
