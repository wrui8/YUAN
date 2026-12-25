<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, assetOf, post, sourceTagType, sourceText, stageTagType, toast } from "../api";
import { store } from "../store";
import EpisodeSelector from "../components/EpisodeSelector.vue";

const detail = ref<any>(null);
const busy = ref(false);
const running = ref("");
const scenes = computed(() => detail.value?.scenes || []);
const isDone = computed(() => detail.value?.task?.status === "DONE");
const ep = computed(() => store.currentEpisodeId);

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

async function run(stages: string[]) {
  if (!store.currentEpisodeId) return;
  busy.value = true;
  running.value = stages.join("+");
  try {
    const r = await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages });
    toast(`结束：${r.status}`);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    running.value = "";
    await load();
  }
}

async function rerunScene(id: string) {
  busy.value = true;
  try {
    await post(`/api/scenes/${id}/rerun`, { stages: ["VIDEO", "COMPOSE"] });
    await post(`/api/episodes/${store.currentEpisodeId}/run`, { stages: ["VIDEO", "COMPOSE"] });
    toast("已重跑该镜头动态片段并重新合成");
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
    <h2 class="page-title">大结果 · 最终视频</h2>
    <span class="page-sub">VIDEO + COMPOSE · 动态镜头与成片</span>
  </div>
  <EpisodeSelector />
  <template v-if="detail">
    <div class="panel">
      <div class="row">
        <span class="tag" :class="stageTagType(detail.task.status)">{{ detail.task.status }}</span>
        <button class="btn small" :disabled="busy" @click="run(['VIDEO'])">{{ running === "VIDEO" ? "生成中…" : "生成动态片段（VIDEO）" }}</button>
        <button class="btn small" :disabled="busy" @click="run(['COMPOSE'])">{{ running === "COMPOSE" ? "合成中…" : "整集合成（COMPOSE）" }}</button>
        <button class="btn primary small" :disabled="busy" @click="run(['VIDEO', 'COMPOSE'])">{{ running === "VIDEO+COMPOSE" ? "处理中…" : "生成并合成" }}</button>
        <span class="muted">依赖：声 / 图 需先完成；视频不可用时自动降级 KenBurns</span>
      </div>
    </div>
    <div class="panel">
      <table>
        <thead>
          <tr><th>#</th><th>镜头</th><th>时长</th><th>视频阶段</th><th>来源（大类·模型）</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in scenes" :key="row.scene_id">
            <td>{{ row.scene_index }}</td>
            <td>{{ row.scene_id }}</td>
            <td>{{ row.final_duration_sec ? Number(row.final_duration_sec).toFixed(1) + "s" : "—" }}</td>
            <td>
              <span class="tag" :class="stageTagType(row.stages?.VIDEO?.status || 'PENDING')">
                VIDEO:{{ row.stages?.VIDEO?.status || "PENDING" }}
              </span>
              <span class="tag" :class="stageTagType(row.stages?.COMPOSE?.status || 'PENDING')">
                COMPOSE:{{ row.stages?.COMPOSE?.status || "PENDING" }}
              </span>
            </td>
            <td>
              <span v-if="assetOf(row, 'video')" class="tag" :class="sourceTagType(assetOf(row, 'video'))">
                {{ sourceText(assetOf(row, "video")) }}
              </span>
            </td>
            <td><button class="btn ghost" :disabled="busy" @click="rerunScene(row.scene_id)">重跑</button></td>
          </tr>
          <tr v-if="!scenes.length"><td colspan="6">该分集还没有镜头</td></tr>
        </tbody>
      </table>
    </div>
    <div v-if="isDone" class="panel">
      <div class="row" style="margin-bottom: 8px">
        <strong>成片预览</strong><span class="tag green">1080p</span>
      </div>
      <div class="video-box">
        <video :src="`/media/episodes/${ep}/output/${ep}_1080p.mp4`" controls preload="metadata"></video>
      </div>
      <div class="row muted" style="margin-top: 10px">
        1080p: <a class="link" :href="`/media/episodes/${ep}/output/${ep}_1080p.mp4`" download>下载</a> ·
        720p: <a class="link" :href="`/media/episodes/${ep}/output/${ep}_720p.mp4`" download>下载</a> ·
        字幕: <a class="link" :href="`/media/episodes/${ep}/subs/${ep}.srt`" download>SRT</a>
        <a class="btn small" :href="`/api/episodes/${ep}/export`">导出本集 ZIP</a>
      </div>
    </div>
    <div v-else class="panel muted">成片尚未生成：先完成 声 / 图，再点「生成并合成」。</div>
  </template>
</template>
