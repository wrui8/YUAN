<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { api, put, toast } from "../api";

const groupBy = ref("stage");
const rows = ref<any[]>([]);
const total = ref(0);
const budget = ref<any>(null);
const saving = ref(false);
const form = reactive({
  budget_per_episode: 0,
  budget_per_project: 0,
  budget_warn_ratio: 0.8,
  budget_reserve_ratio: 1.2,
  budget_pause_on_exceed: true,
});

async function load() {
  try {
    const data = await api(`/api/costs?group_by=${groupBy.value}`);
    rows.value = data.rows || [];
    total.value = data.total || 0;
  } catch (e: any) {
    toast(e, "err");
  }
}

async function loadBudget() {
  try {
    const b = await api("/api/budget");
    budget.value = b;
    form.budget_per_episode = b.budget_per_episode;
    form.budget_per_project = b.budget_per_project;
    form.budget_warn_ratio = b.budget_warn_ratio;
    form.budget_reserve_ratio = b.budget_reserve_ratio;
    form.budget_pause_on_exceed = b.budget_pause_on_exceed;
  } catch (e: any) {
    toast(e, "err");
  }
}

async function saveBudget() {
  saving.value = true;
  try {
    budget.value = await put("/api/budget", { ...form });
    toast("防超支参数已保存（立即生效）");
  } catch (e: any) {
    toast(e, "err");
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  load();
  loadBudget();
});
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">费用与防超支</h2>
    <span class="page-sub">COST &amp; BUDGET GUARD</span>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 12px">
      <strong>防超支参数</strong><span class="muted">保存即生效，全部可调</span>
    </div>
    <div class="row">
      <span class="field">单集预算(元) <input class="input" type="number" style="width: 84px" v-model.number="form.budget_per_episode" /></span>
      <span class="field">项目预算(元) <input class="input" type="number" style="width: 84px" v-model.number="form.budget_per_project" /></span>
      <span class="field">告警比例 <input class="input" type="number" step="0.05" style="width: 70px" v-model.number="form.budget_warn_ratio" /></span>
      <span class="field">冗余倍数 <input class="input" type="number" step="0.1" style="width: 70px" v-model.number="form.budget_reserve_ratio" /></span>
      <span class="switch" :class="{ on: form.budget_pause_on_exceed }" @click="form.budget_pause_on_exceed = !form.budget_pause_on_exceed">
        <i></i>超限自动暂停（关=仅告警）
      </span>
      <button class="btn primary small" :disabled="saving" @click="saveBudget">{{ saving ? "保存中…" : "保存" }}</button>
    </div>
    <div v-if="budget" class="muted" style="margin-top: 10px">
      项目 {{ budget.project_name }} 已花 {{ Number(budget.project_spent).toFixed(3) }} /
      {{ budget.budget_per_project }} 元，剩余 {{ Number(budget.project_remaining).toFixed(3) }} 元
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 6px">
      <span class="muted">维度</span>
      <span class="pick">
        <select class="pick-select" v-model="groupBy" @change="load">
          <option value="stage">阶段</option>
          <option value="provider">供应商</option>
          <option value="model">模型</option>
          <option value="task_id">单集</option>
        </select>
        <span class="caret">▼</span>
      </span>
      <span class="muted">合计：{{ Number(total).toFixed(4) }} 元（本地估算）</span>
    </div>
    <table>
      <thead><tr><th>维度值</th><th>费用 (元)</th><th>调用次数</th></tr></thead>
      <tbody>
        <tr v-for="r in rows" :key="r.key">
          <td>{{ r.key || "-" }}</td>
          <td>{{ Number(r.cost || 0).toFixed(4) }}</td>
          <td>{{ r.calls }}</td>
        </tr>
        <tr v-if="!rows.length"><td colspan="3" class="muted">暂无调用记录</td></tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.pick-select {
  background: transparent; border: 0; outline: none; color: inherit;
  font-size: 13px; font-family: inherit; font-weight: 600; cursor: pointer; padding: 0;
}
.pick-select option { background: #0d1224; color: #e8eefc; }
</style>
