<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { api, toast } from "../api";
import { setEpisode, store } from "../store";

const episodes = ref<any[]>([]);

async function load() {
  try {
    episodes.value = await api("/api/episodes");
    const ids = episodes.value.map((e: any) => e.id);
    if (episodes.value.length && !ids.includes(store.currentEpisodeId)) setEpisode(ids[0]);
  } catch (e: any) {
    toast(e, "err");
  }
}

watch(() => store.refreshToken, load);
onMounted(load);

function approved(): boolean {
  const e = episodes.value.find((x: any) => x.id === store.currentEpisodeId);
  return !!(e && e.approved_at);
}
</script>

<template>
  <div class="selector">
    <span class="muted">当前分集</span>
    <span class="pick">
      <select
        class="pick-select"
        :value="store.currentEpisodeId"
        @change="(e: any) => setEpisode(e.target.value)"
      >
        <option v-if="!episodes.length" value="">（暂无分集）</option>
        <option v-for="e in episodes" :key="e.id" :value="e.id">{{ e.id }}</option>
      </select>
      <span class="caret">▼</span>
    </span>
    <span v-if="store.currentEpisodeId" class="tag" :class="approved() ? 'green' : 'orange'">
      {{ approved() ? "已审核" : "待审核" }}
    </span>
    <button class="btn small" @click="load">刷新</button>
    <span v-if="!episodes.length" class="muted">还没有分集：到「文」用章节生成分镜</span>
  </div>

  <div v-if="!episodes.length" class="panel empty-card">
    <div class="empty-ico">
      <svg viewBox="0 0 24 24"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z" /><path d="M8 7.5h8M8 11h6" /></svg>
    </div>
    <div class="empty-text">
      <strong>还没有分集</strong>
      <span class="muted">先到「文」新建章节并由本章生成分镜，生成后即可在这里查看镜头、配音、生图与成片。</span>
    </div>
    <RouterLink to="/text" class="btn primary small">前往「文」模块</RouterLink>
  </div>
</template>

<style scoped>
.pick-select {
  background: transparent;
  border: 0;
  outline: none;
  color: inherit;
  font-size: 13px;
  font-family: inherit;
  font-weight: 600;
  cursor: pointer;
  padding: 0;
}
.pick-select option { background: #0d1222; color: #eef2fb; }
</style>
