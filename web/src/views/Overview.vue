<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { api, stageTagType, toast } from "../api";
import { setEpisode } from "../store";

const router = useRouter();
const data = ref<any>(null);
const shown = reactive({ tasks_total: 0, active: 0, pending_approvals: 0, total_cost: 0, api_calls: 0 });

function countUp(key: keyof typeof shown, target: number, decimals = 0) {
  const start = performance.now();
  const dur = 900;
  function frame(now: number) {
    const p = Math.min(1, (now - start) / dur);
    const eased = 1 - Math.pow(1 - p, 3);
    shown[key] = Number((target * eased).toFixed(decimals));
    if (p < 1) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

async function load() {
  try {
    data.value = await api("/api/overview");
    countUp("tasks_total", data.value.tasks_total);
    countUp("active", data.value.active);
    countUp("pending_approvals", data.value.pending_approvals);
    countUp("total_cost", Number(data.value.total_cost), 3);
    countUp("api_calls", data.value.api_calls);
  } catch (e: any) {
    toast(String(e), "err");
  }
}

function open(id: string) {
  setEpisode(id);
  router.push("/pipeline");
}

onMounted(load);
</script>

<template>
  <div class="page-head"><h2 class="page-title">总览</h2><span class="page-sub">OVERVIEW</span></div>
  <div class="cards">
    <div class="kpi"><div class="label">任务总数</div><div class="value">{{ shown.tasks_total }}</div></div>
    <div class="kpi"><div class="label">进行中</div><div class="value">{{ shown.active }}</div></div>
    <div class="kpi"><div class="label">待审批</div><div class="value">{{ shown.pending_approvals }}</div></div>
    <div class="kpi"><div class="label">累计费用 (元)</div><div class="value">{{ shown.total_cost.toFixed(3) }}</div></div>
    <div class="kpi"><div class="label">API 调用</div><div class="value">{{ shown.api_calls }}</div></div>
  </div>
  <div class="panel">
    <div class="row" style="margin-bottom: 6px">
      <strong>最近任务</strong>
      <button class="btn small" @click="load">刷新</button>
    </div>
    <table v-if="data">
      <thead><tr><th>集</th><th>状态</th><th>阶段</th><th>费用</th><th>更新时间</th></tr></thead>
      <tbody>
        <tr v-for="t in data.tasks" :key="t.id">
          <td><span class="link" @click="open(t.id)">{{ t.id }}</span></td>
          <td><span class="tag" :class="stageTagType(t.status)">{{ t.status }}</span></td>
          <td>{{ t.stage || "-" }}</td>
          <td>{{ Number(t.cost_actual || 0).toFixed(3) }}</td>
          <td>{{ t.updated_at }}</td>
        </tr>
        <tr v-if="!data.tasks.length">
          <td colspan="5">还没有任务 · 到「文」新建章节并生成分镜，或用「一条龙」一键跑全流程</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
