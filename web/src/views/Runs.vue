<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, stageTagType, toast } from "../api";

const runs = ref<any[]>([]);
const selected = ref<any>(null);
const steps = ref<any[]>([]);

async function load() {
  try {
    runs.value = await api("/api/runs");
  } catch (e: any) {
    toast(e, "err");
  }
}

async function open(run: any) {
  selected.value = run;
  try {
    const data = await api(`/api/runs/${run.id}`);
    steps.value = data.steps || [];
  } catch (e: any) {
    toast(e, "err");
  }
}

onMounted(load);
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">运行轨迹</h2>
    <span class="page-sub">AGENT RUNS · STEP TRACE</span>
  </div>
  <div class="panel">
    <table>
      <thead>
        <tr><th>Run</th><th>集</th><th>Agent</th><th>阶段</th><th>状态</th><th>步数</th><th>Tokens</th><th>开始时间</th></tr>
      </thead>
      <tbody>
        <tr v-for="r in runs" :key="r.id" class="clickable" :class="{ selected: selected && selected.id === r.id }" @click="open(r)">
          <td>{{ r.id }}</td>
          <td>{{ r.task_id }}</td>
          <td>{{ r.agent }}</td>
          <td>{{ r.stage }}</td>
          <td><span class="tag" :class="stageTagType(r.status)">{{ r.status }}</span></td>
          <td>{{ r.step_count }}</td>
          <td>{{ r.tokens_in }} / {{ r.tokens_out }}</td>
          <td>{{ r.started_at }}</td>
        </tr>
        <tr v-if="!runs.length"><td colspan="8" class="muted">暂无运行记录</td></tr>
      </tbody>
    </table>
  </div>
  <div v-if="selected" class="panel">
    <div class="row"><strong>{{ selected.agent }}</strong><span class="muted">{{ selected.id }}</span></div>
    <div v-if="selected.error" style="margin-top: 6px; color: #fda4af; font-size: 12px">错误：{{ selected.error }}</div>
    <div v-for="s in steps" :key="s.step_no" class="step" style="margin-top: 10px">
      <div class="k">#{{ s.step_no }} · {{ s.kind }}{{ s.tool_name ? " · " + s.tool_name : "" }}</div>
      <div style="white-space: pre-wrap; word-break: break-all">{{ s.content }}</div>
    </div>
  </div>
</template>

<style scoped>
.clickable { cursor: pointer; }
.clickable.selected, .clickable.selected:hover { background: rgba(124, 140, 255, 0.12); }
</style>
