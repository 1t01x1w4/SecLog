<script setup lang="ts">
import { onMounted, ref } from "vue";
import {
  ShieldCheck,
  Database,
  RadioTower,
  FolderOpen,
  FileText,
  Activity,
  ListChecks,
  SlidersHorizontal,
  Users,
  ScrollText,
  LogOut,
  FlaskConical,
} from "@lucide/vue";
import {
  api,
  view,
  user,
  roles,
  isAdmin,
  refresh,
  perform,
  busy,
  type User,
  type View,
} from "./api";
import Imports from "./Imports.vue";
import Alerts from "./Alerts.vue";
import Cases from "./Cases.vue";
import Reports from "./Reports.vue";
import Overview from "./Overview.vue";
import Rules from "./Rules.vue";
import Accounts from "./Accounts.vue";
import Audit from "./Audit.vue";
import Jobs from "./Jobs.vue";
import PasswordDialog from "./PasswordDialog.vue";
const pages = {
  overview: { name: "安全态势", icon: Activity, page: Overview },
  imports: { name: "日志导入", icon: Database, page: Imports },
  alerts: { name: "告警队列", icon: RadioTower, page: Alerts },
  cases: { name: "案件工作台", icon: FolderOpen, page: Cases },
  reports: { name: "调查报告", icon: FileText, page: Reports },
  jobs: { name: "分析任务", icon: ListChecks, page: Jobs },
  rules: { name: "规则管理", icon: SlidersHorizontal, page: Rules },
  users: { name: "用户权限", icon: Users, page: Accounts },
  audit: { name: "操作审计", icon: ScrollText, page: Audit },
};
const routes = Object.keys(pages) as View[];
const publicRoutes = routes.filter((key) => key !== "users" && key !== "audit");
const initial = ref(false),
  ready = ref(false),
  name = ref(""),
  password = ref(""),
  setup = ref("");
async function enter(account: User) {
  await refresh();
  user.value = account;
}
onMounted(() =>
  perform(async () => {
    try {
      const status = await api<{ initial: boolean; user: User | null }>(
        "session",
      );
      initial.value = status.initial;
      if (status.user) await enter(status.user);
    } finally {
      ready.value = true;
    }
  }),
);
function login() {
  perform(async () => {
    const result = await api<User>("login", {
      name: name.value,
      password: password.value,
      setup: setup.value || null,
    });
    password.value = setup.value = "";
    initial.value = false;
    await enter(result);
  });
}
function logout() {
  perform(async () => {
    await api("logout", {});
    location.reload();
  });
}
</script>
<template>
  <main class="signin" v-if="!user">
    <section v-if="ready">
      <h1><ShieldCheck /> SecLog</h1>
      <p>多源日志分析与应急响应工作台</p>
      <h2>{{ initial ? "初始化管理员" : "登录工作台" }}</h2>
      <form @submit.prevent="login">
        <label v-if="initial"
          >初始化码<input
            required
            type="password"
            autocomplete="off"
            v-model="setup"
            placeholder="查看启动终端中的 setup code"
        /></label>
        <label
          >账号<input
            required
            maxlength="40"
            v-model.trim="name"
            autocomplete="username"
        /></label>
        <label
          >口令<input
            required
            minlength="12"
            maxlength="128"
            type="password"
            placeholder="12 至 128 个字符"
            :autocomplete="initial ? 'new-password' : 'current-password'"
            v-model="password"
        /></label>
        <button :disabled="busy" class="primary wide">
          {{ initial ? "创建管理员并登录" : "登录" }}
        </button>
      </form>
    </section>
  </main>
  <template v-else>
    <header>
      <div class="shell">
        <strong><ShieldCheck />SecLog</strong>
        <nav>
          <button
            v-for="i in isAdmin ? routes : publicRoutes"
            :key="i"
            :class="{ active: view === i }"
            @click="view = i"
          >
            <component :is="pages[i].icon" />{{ pages[i].name }}
          </button>
        </nav>
        <div class="operator">
          <PasswordDialog :name="user.name" :role="roles[user.role]" />
          <button aria-label="退出登录" title="退出登录" @click="logout">
            <LogOut />
          </button>
        </div>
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
</template>
