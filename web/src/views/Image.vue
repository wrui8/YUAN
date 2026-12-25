<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, assetOf, mediaUrl, post, sourceTagType, sourceText, stageTagType, toast } from "../api";
import { store } from "../store";
import EpisodeSelector from "../components/EpisodeSelector.vue";

const detail = ref<any>(null);
const busy = ref(false);
const engine = ref("");
const scenes = computed(() => detail.value?.scenes || []);

async function load() {
  if (!store.currentEpisodeId) {
    detail.value = null;
    return;
  }
  try {
    detail.value = await api(`/api/episodes/${store.currentEpisodeId}`);
  } catch (e: any) {
    toast(e, "err");
  }
}
watch(() => [store.currentEpisodeId, store.refreshToken], load);
onMounted(load);

async function runAll() {
  if (!store.currentEpisodeId) return;
  busy.value = true;
  try {
    const r = await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages: ["IMAGE"] });
    toast(`图阶段结束：${r.status}`);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    await load();
  }
}

async function rerun(id: string) {
  if (!store.currentEpisodeId) return;
  busy.value = true;
  try {
    if (engine.value) {
      const r = await post(`/api/scenes/${id}/rerun`, { stages: ["IMAGE"], provider: engine.value });
      toast(`已用 ${engine.value} 重跑：${r.status}`);
    } else {
      await post(`/api/scenes/${id}/rerun`, { stages: ["IMAGE"] });
      await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages: ["IMAGE"] });
      toast("已重跑该镜头生图");
    }
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    await load();
  }
}
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">图 · 分镜生图</h2>
    <span class="page-sub">IMAGE MODULE · 本地 SDXL / 外部 API 双引擎</span>
  </div>
  <EpisodeSelector />
  <template v-if="detail">
    <div class="panel">
      <div class="row">
        <span class="tag" :class="stageTagType(detail.task.status)">{{ detail.task.status }}</span>
        <button class="btn primary small" :disabled="busy" @click="runAll">{{ busy ? "处理中…" : "生成整集图片（IMAGE）" }}</button>
        <span class="muted">换引擎：</span>
        <span class="pick">
          <select class="pick-select" v-model="engine">
            <option value="">默认 chain</option>
            <option value="comfyui">本地 comfyui</option>
            <option value="wanxiang">外部 wanxiang</option>
            <option value="fake">测试 fake</option>
          </select>
          <span class="caret">▼</span>
        </span>
        <span class="muted">选中后点卡片「重跑」即以该引擎出图（旧图归档 history/，规范路径不变）</span>
      </div>
    </div>
    <div v-if="!scenes.length" class="panel muted">该分集还没有镜头</div>
    <div class="grid">
      <div v-for="row in scenes" :key="row.scene_id" class="img-card">
        <div class="row" style="justify-content: space-between">
          <span class="muted">#{{ row.scene_index }} {{ row.scene_id }}</span>
          <span class="tag" :class="stageTagType(row.stages?.IMAGE?.status || 'PENDING')">
            {{ row.stages?.IMAGE?.status || "PENDING" }}
          </span>
        </div>
        <div class="thumb">
          <img v-if="assetOf(row, 'image')" :src="mediaUrl(assetOf(row, 'image').file_path)" alt="" />
          <span v-else>未生成</span>
        </div>
        <div class="muted" style="min-height: 32px">{{ (row.scene.image_prompt || "").slice(0, 64) }}…</div>
        <div class="row" style="margin-top: 8px">
          <span v-if="assetOf(row, 'image')" class="tag" :class="sourceTagType(assetOf(row, 'image'))">
            {{ sourceText(assetOf(row, "image")) }}
          </span>
          <button class="btn small spacer" :disabled="busy" @click="rerun(row.scene_id)">重跑</button>
        </div>
      </div>
    </div>
  </template>
</template>

<style scoped>
.pick-select {
  background: transparent; border: 0; outline: none; color: inherit;
  font-size: 13px; font-family: inherit; font-weight: 600; cursor: pointer; padding: 0;
}
.pick-select option { background: #0d1224; color: #e8eefc; }
</style>
