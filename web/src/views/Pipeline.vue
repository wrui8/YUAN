<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, assetOf, post, sourceTagType, sourceText, stageTagType, toast } from "../api";
import { store } from "../store";
import EpisodeSelector from "../components/EpisodeSelector.vue";

const detail = ref<any>(null);
const busy = ref(false);
const scenes = computed(() => detail.value?.scenes || []);
const pendingApprovals = computed(() =>
  (detail.value?.approvals || []).filter((a: any) => a.status === "PENDING"),
);
const isDone = computed(() => detail.value?.task?.status === "DONE");
const ep = computed(() => store.currentEpisodeId);

function stageDone(status: string | undefined): boolean {
  return status === "DONE";
}
const allScenes = computed(() => (detail.value?.task ? scenes.value : []));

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

async function approve() {
  try {
    await post(`/api/episodes/${store.currentEpisodeId}/approve`);
    toast("审核已通过，可以一键运行全流程了");
    await load();
  } catch (e: any) {
    toast(e, "err");
  }
}

async function runAll() {
  busy.value = true;
  try {
    const r = await post(`/api/episodes/${store.currentEpisodeId}/run`);
    toast(`一条龙运行结束：${r.status}`);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    await load();
  }
}

async function decide(approval: any, decision: string) {
  try {
    await post(`/api/approvals/${approval.id}/decide`, { decision, note: "" });
    toast(decision === "APPROVED" ? "已同意该审批" : "已拒绝该审批");
    await load();
  } catch (e: any) {
    toast(e, "err");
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
    <h2 class="page-title">一条龙 · 全流程编排</h2>
    <span class="page-sub">ORCHESTRATOR · 文 → 声 → 图 → 大结果</span>
  </div>
  <EpisodeSelector />
  <template v-if="detail">
    <div class="panel">
      <div class="flow" style="margin-bottom: 12px">
        <div class="flow-node"><i></i>文 · 分镜</div><div class="flow-edge"></div>
        <div class="flow-node" :class="{ pending: !scenes.some((s: any) => stageDone(s.stages?.TTS?.status)) }"><i></i>声 · 配音</div><div class="flow-edge"></div>
        <div class="flow-node" :class="{ pending: !scenes.some((s: any) => stageDone(s.stages?.IMAGE?.status)) }"><i></i>图 · 生图</div><div class="flow-edge"></div>
        <div class="flow-node" :class="{ pending: !isDone }"><i></i>大结果 · 合成</div>
      </div>
      <div class="row">
        <span class="tag" :class="stageTagType(detail.task.status)">{{ detail.task.status }}</span>
        <span class="tag" :class="detail.task.approved_at ? 'green' : 'orange'">
          {{ detail.task.approved_at ? "已审核" : "待审核" }}
        </span>
        <span class="muted">
          费用 {{ Number(detail.task.cost_actual || 0).toFixed(3) }} / 预算 {{ detail.task.budget_limit }} 元
        </span>
        <button class="btn small" @click="load">刷新</button>
        <button class="btn success small" :disabled="!!detail.task.approved_at" @click="approve">审核通过</button>
        <button class="btn primary small" :disabled="busy" @click="runAll">{{ busy ? "运行中…" : "一键运行全流程" }}</button>
      </div>

      <div class="muted" style="margin-top: 10px">
        来源章：
        <span v-for="c in detail.chapters || []" :key="c.chapter_id" class="tag blue">{{ c.chapter_id }}·{{ c.title }}</span>
        <span v-if="!(detail.chapters || []).length">无</span>
      </div>

      <div v-for="a in pendingApprovals" :key="a.id" class="approval">
        <span class="tag violet">{{ a.gate }}</span>
        <span>{{ a.reason }}</span>
        <button class="btn success small" @click="decide(a, 'APPROVED')">同意</button>
        <button class="btn small" @click="decide(a, 'REJECTED')">拒绝</button>
      </div>
    </div>

    <div class="panel">
      <table>
        <thead>
          <tr><th>#</th><th>镜头</th><th>景别 / 运镜</th><th>台词</th><th>时长</th><th>阶段</th><th>来源（大类·模型）</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in allScenes" :key="row.scene_id">
            <td>{{ row.scene_index }}</td>
            <td>{{ row.scene_id }}</td>
            <td>{{ row.scene.shot_type }} / {{ row.scene.camera_move }}</td>
            <td>{{ dlgText(row.scene) }}</td>
            <td>{{ row.final_duration_sec ? Number(row.final_duration_sec).toFixed(1) + "s" : "—" }}</td>
            <td>
              <span v-for="(v, k) in row.stages" :key="k" class="tag" :class="stageTagType(v.status)">
                {{ k }}:{{ v.status }}
              </span>
            </td>
            <td>
              <template v-for="kind in ['tts', 'image', 'video']" :key="kind">
                <span v-if="assetOf(row, kind)" class="tag" :class="sourceTagType(assetOf(row, kind))">
                  {{ kind }}:{{ sourceText(assetOf(row, kind)) }}
                </span>
              </template>
            </td>
          </tr>
          <tr v-if="!allScenes.length"><td colspan="7">该分集还没有镜头</td></tr>
        </tbody>
      </table>
    </div>

    <div v-if="isDone" class="panel">
      <div class="row" style="margin-bottom: 8px"><strong>成片预览</strong><span class="tag green">1080p</span></div>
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
  </template>
</template>
