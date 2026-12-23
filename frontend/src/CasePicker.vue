<script setup lang="ts">
import { cases, selected, view } from "./api";
</script>
<template>
  <div class="row picker" v-if="cases.length">
    <label
      >当前案件<select v-model="selected">
        <option v-for="c in cases" :key="c.id" :value="c.id">
          IR-{{ String(c.id).padStart(3, "0") }} · {{ c.title }} /
          {{ c.owner }} / {{ c.status }}
        </option>
      </select></label
    ><slot />
  </div>
  <section class="empty" v-else>
    暂无可访问案件，请联系管理员分配权限。<button
      class="link"
      @click="view = 'alerts'"
    >
      前往告警队列
    </button>
  </section>
</template>
