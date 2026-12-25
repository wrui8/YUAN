<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, assetOf, mediaUrl, post, sourceTagType, sourceText, stageTagType, toast } from "../api";
import { store } from "../store";
import EpisodeSelector from "../components/EpisodeSelector.vue";

const detail = ref<any>(null);
const busy = ref(false);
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

async function runTts() {
  if (!store.currentEpisodeId) return;
  busy.value = true;
  try {
    const r = await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages: ["TTS"] });
    toast(`声阶段结束：${r.status}`);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    await load();
  }
}

async function rerunScene(id: string) {
  busy.value = true;
  try {
    await post(`/api/scenes/${id}/rerun`, { stages: ["TTS"] });
    await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages: ["TTS"] });
    toast("已重跑该镜头配音");
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    await load();
  }
}

function dlgText(scene: any): string {
  return (scene.dialogues || [])
    .map((d: any) => `[${d.type}${d.speaker ? "·" + d.speaker : ""}] ${d.text}`)
    .join(" / ");
}
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">声 · 配音与时间轴</h2>
    <span class="page-sub">AUDIO MODULE · audio-first 时间轴</span>
  </div>
  <EpisodeSelector />
  <template v-if="detail">
    <div class="panel">
      <div class="row">
        <span class="tag" :class="stageTagType(detail.task.status)">{{ detail.task.status }}</span>
        <button class="btn primary small" :disabled="busy" @click="runTts">{{ busy ? "处理中…" : "合成整集配音（TTS）" }}</button>
        <span class="muted">先出配音 → 得到每条台词实际时长 → 供 图 / 大结果 使用</span>
      </div>
    </div>
    <div class="panel">
      <table>
        <thead>
          <tr><th>#</th><th>镜头</th><th>台词</th><th>时长</th><th>TTS 阶段</th><th>来源（大类·模型）</th><th>试听</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in scenes" :key="row.scene_id">
            <td>{{ row.scene_index }}</td>
            <td>{{ row.scene_id }}</td>
            <td>
              <template v-for="(d, i) in row.scene.dialogues || []" :key="i">
                <span style="font-size: 11px; color: var(--muted)">[{{ d.type }}{{ d.speaker ? "·" + d.speaker : "" }}]</span>
                {{ d.text }}
                <span v-if="i < (row.scene.dialogues || []).length - 1"> / </span>
              </template>
              <span v-if="!(row.scene.dialogues || []).length" class="muted">（无台词）</span>
            </td>
            <td>{{ row.final_duration_sec ? Number(row.final_duration_sec).toFixed(1) + "s" : "—" }}</td>
            <td><span class="tag" :class="stageTagType(row.stages?.TTS?.status || 'PENDING')">{{ row.stages?.TTS?.status || "PENDING" }}</span></td>
            <td>
              <span v-if="assetOf(row, 'tts')" class="tag" :class="sourceTagType(assetOf(row, 'tts'))">
                {{ sourceText(assetOf(row, "tts")) }}
              </span>
            </td>
            <td>
              <span v-if="assetOf(row, 'tts')" class="audio-pill">
                <audio :src="mediaUrl(assetOf(row, 'tts').file_path)" controls preload="none"></audio>
              </span>
            </td>
            <td><button class="btn ghost" :disabled="busy" @click="rerunScene(row.scene_id)">重跑</button></td>
          </tr>
          <tr v-if="!scenes.length"><td colspan="8">该分集还没有镜头</td></tr>
        </tbody>
      </table>
    </div>
  </template>
</template>
