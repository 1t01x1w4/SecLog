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
    暂无案件。<button class="link" @click="view = 'alerts'">前往告警队列</button
    >，勾选相关告警并填写关联依据。
  </section>
</template>
