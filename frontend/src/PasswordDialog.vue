<script setup lang="ts">
import { ref } from "vue";
import { api, busy, perform } from "./api";
defineProps<{ name: string; role: string }>();
const dialog = ref<HTMLDialogElement>();
const current = ref(""),
  replacement = ref(""),
  confirm = ref(""),
  error = ref("");
function clear() {
  current.value = replacement.value = confirm.value = error.value = "";
}
function change() {
  if (replacement.value !== confirm.value) {
    error.value = "两次输入的新口令不一致";
    return;
  }
  perform(async () => {
    try {
      await api("password", {
        current: current.value,
        replacement: replacement.value,
      });
      location.reload();
    } catch (e) {
      error.value = e instanceof Error ? e.message : "无法更新口令";
    }
  });
}
</script>
<template>
  <button
    class="profile"
    title="修改口令"
    aria-label="修改口令"
    @click="dialog?.showModal()"
  >
    <span
      >{{ name }}<small>{{ role }}</small></span
    >
  </button>
  <dialog ref="dialog" aria-labelledby="password-title" @close="clear">
    <h2 id="password-title">修改口令</h2>
    <p>{{ name }} 的所有会话将结束，请使用新口令重新登录。</p>
    <form @submit.prevent="change">
      <label
        >当前口令<input
          required
          type="password"
          autocomplete="current-password"
          v-model="current"
          minlength="12"
          maxlength="128"
      /></label>
      <label
        >新口令<input
          required
          type="password"
          autocomplete="new-password"
          v-model="replacement"
          placeholder="12 至 128 个字符"
          minlength="12"
          maxlength="128"
      /></label>
      <label
        >确认新口令<input
          required
          type="password"
          autocomplete="new-password"
          v-model="confirm"
          minlength="12"
          maxlength="128"
      /></label>
      <p v-if="error" role="alert" class="warn">{{ error }}</p>
      <div class="row">
        <button class="primary" :disabled="busy">保存并退出</button>
        <button type="button" @click="dialog?.close()">取消</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(420px, 94vw);
  border: 0;
  padding: 28px;
  border-radius: 12px;
  color: var(--ink);
}
dialog::backdrop {
  background: #0c253cb0;
}
.profile {
  text-align: left;
}
</style>
