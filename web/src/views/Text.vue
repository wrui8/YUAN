<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, confirmDialog, post, put, toast } from "../api";
import { bumpRefresh, setEpisode } from "../store";

const router = useRouter();
const chapters = ref<any[]>([]);
const current = ref<any>(null);
const showCreate = ref(false);
const busy = ref(false);
const creating = ref(false);
const saving = ref(false);
const continuing = ref(false);
const sbBusy = ref(false);
const localElapsed = ref(0);
let localTimer: number | null = null;
const bibleChapters = ref<any[]>([]);
const createForm = reactive({ chapter_id: "", title: "", summary: "", text: "", generate: false });
const sbForm = reactive({ episode_id: "", summary: "", part_no: "1", range_start: "", range_end: "" });
const textRef = ref<HTMLTextAreaElement | null>(null);

// ---- AI 微调润色 ----
const polishPresets = [
  "更贴合角色口癖与说话风格",
  "精简凝练，节奏更快",
  "强化章末钩子",
  "加强对话张力与画面感",
  "修正与原大纲/前文不一致的细节",
];
const polishInstruction = ref("");
const polishBusy = ref(false);
const polishPreview = ref<any>(null);

// 顶部「生成中」统一提示条（分镜/润色/续写/建章任一进行中时显示 + 计时）
const localBusyText = computed(() => {
  if (sbBusy.value) return "生成分镜中（分块生成 + 设定锁校验 + Critic 审校）";
  if (polishBusy.value) return "AI 润色中（设定锁 + 大纲约束）";
  if (continuing.value) return "续写正文中（生成 + Critic 审校 + 记忆抽取）";
  if (creating.value) return "创建章节中（生成正文 + Critic 审校 + 记忆抽取）";
  return "";
});
watch(localBusyText, (v) => {
  if (v) {
    localElapsed.value = 0;
    if (localTimer) window.clearInterval(localTimer);
    localTimer = window.setInterval(() => {
      localElapsed.value += 1;
    }, 1000);
  } else if (localTimer) {
    window.clearInterval(localTimer);
    localTimer = null;
  }
});

// ---- 按框架大纲批量生成 ----
const batchPlan = ref<any[]>([]);
const outlineAutoParsed = ref(false);
const selectedEps = ref<number[]>([]);
const batchJob = ref<any>(null);
const batchStarting = ref(false);
let batchTimer: number | null = null;

const batchRunning = computed(() => batchJob.value?.status === "running");
const jobItems = computed(() => {
  const m: Record<number, any> = {};
  for (const it of batchJob.value?.items || []) m[it.chapter_no] = it;
  return m;
});
const failedItems = computed(() => (batchJob.value?.items || []).filter((i: any) => i.status === "failed"));
const batchPercent = computed(() => {
  const j = batchJob.value;
  if (!j || !j.total) return 0;
  return Math.min(100, Math.round(((j.done + j.failed + j.skipped) / j.total) * 100));
});
const allSelected = computed(
  () => batchPlan.value.length > 0 && selectedEps.value.length === batchPlan.value.length,
);

function pickOutline(chapterNo: string) {
  const ch = bibleChapters.value.find((c: any) => String(c.chapter_no) === chapterNo);
  if (!ch) return;
  if (ch.title) createForm.title = ch.title;
  if (ch.summary) createForm.summary = ch.summary;
}

async function loadList() {
  try {
    chapters.value = await api("/api/chapters");
    if (current.value && !chapters.value.some((c: any) => c.id === current.value.id)) current.value = null;
    if (!current.value && chapters.value.length) await openChapter(chapters.value[0].id);
  } catch (e: any) {
    toast(e, "err");
  }
}

async function openChapter(id: string) {
  if (!id) return;
  try {
    current.value = await api(`/api/chapters/${id}`);
    sbForm.summary = current.value.summary || "";
    polishPreview.value = null;
  } catch (e: any) {
    toast(e, "err");
  }
}

async function createChapter() {
  if (creating.value) return;
  creating.value = true;
  busy.value = true;
  try {
    const body: any = {
      chapter_id: createForm.chapter_id || undefined,
      title: createForm.title,
      summary: createForm.summary,
      generate: createForm.generate,
      text: createForm.generate ? null : createForm.text,
    };
    const ch = await post("/api/chapters", body);
    toast(`已创建章节 ${ch.id}`);
    showCreate.value = false;
    Object.assign(createForm, { chapter_id: "", title: "", summary: "", text: "", generate: false });
    await loadList();
    await openChapter(ch.id);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    creating.value = false;
    busy.value = false;
  }
}

async function saveChapter(silent = false) {
  if (!current.value || saving.value) return;
  saving.value = true;
  try {
    current.value = await put(`/api/chapters/${current.value.id}`, {
      title: current.value.title,
      summary: current.value.summary,
      text: current.value.text,
      status: current.value.status,
    });
    if (!silent) toast("章节已保存");
    await loadList();
  } catch (e: any) {
    toast(e, "err");
  } finally {
    saving.value = false;
  }
}

async function continueWrite() {
  if (!current.value || continuing.value) return;
  continuing.value = true;
  busy.value = true;
  try {
    current.value = await post(`/api/chapters/${current.value.id}/continue`);
    toast("续写完成，正文已更新");
    await loadList();
  } catch (e: any) {
    toast(e, "err");
  } finally {
    continuing.value = false;
    busy.value = false;
  }
}

async function deleteChapter() {
  if (!current.value) return;
  const title = current.value.title || current.value.id;
  const ok = await confirmDialog({
    title: "删除章节",
    message: `确定删除章节「${title}」？\n正文与章↔集关联会被移除；已生成的分镜/集不会删除，此操作不可撤销。`,
    okText: "删除",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/chapters/${current.value.id}`, { method: "DELETE" });
    toast(`已删除章节 ${current.value.id}`);
    current.value = null;
    await loadList();
    await loadBatchPlan();
  } catch (e: any) {
    toast(e, "err");
  }
}

async function storyboard() {
  if (!current.value || sbBusy.value) return;
  busy.value = true;
  sbBusy.value = true;
  try {
    const body: any = { summary: sbForm.summary, part_no: Number(sbForm.part_no) || 1 };
    if (sbForm.episode_id.trim()) body.episode_id = sbForm.episode_id.trim();
    if (sbForm.range_start !== "") body.range_start = Number(sbForm.range_start);
    if (sbForm.range_end !== "") body.range_end = Number(sbForm.range_end);
    const r = await post(`/api/chapters/${current.value.id}/storyboard`, body);
    toast(`已生成 ${r.scenes} 个镜头 → ${r.task_id}`);
    setEpisode(r.task_id);
    bumpRefresh();
    await openChapter(current.value.id);
    await loadBatchPlan();
    router.push("/audio");
  } catch (e: any) {
    toast(e, "err");
  } finally {
    busy.value = false;
    sbBusy.value = false;
  }
}

// ---- AI 微调润色 ----
async function startPolish(mode: "selection" | "chapter") {
  if (!current.value || polishBusy.value) return;
  let selection = "";
  let range: { start: number; end: number } | null = null;
  if (mode === "selection") {
    const el = textRef.value;
    if (!el || el.selectionStart === el.selectionEnd) {
      toast("请先在正文里选中要润色的文字，再点「润色选中」", "warn");
      return;
    }
    selection = current.value.text.slice(el.selectionStart, el.selectionEnd);
    range = { start: el.selectionStart, end: el.selectionEnd };
  }
  if (!polishInstruction.value.trim()) {
    toast("请先填写修改要求，或点选上面的快捷指令", "warn");
    return;
  }
  polishBusy.value = true;
  try {
    const r = await post(`/api/chapters/${current.value.id}/polish`, {
      instruction: polishInstruction.value.trim(),
      ...(selection ? { selection } : {}),
    });
    polishPreview.value = { ...r, range };
    toast("润色完成，请在下方预览后选择「应用并保存」或「放弃」");
  } catch (e: any) {
    toast(e, "err");
  } finally {
    polishBusy.value = false;
  }
}

async function applyPolish() {
  if (!polishPreview.value || !current.value) return;
  const p = polishPreview.value;
  if (p.scope === "selection" && p.range) {
    const t = current.value.text;
    current.value.text = t.slice(0, p.range.start) + p.text + t.slice(p.range.end);
  } else {
    current.value.text = p.text;
  }
  polishPreview.value = null;
  await saveChapter(true);
  toast("润色已应用并保存");
}

function discardPolish() {
  polishPreview.value = null;
  toast("已放弃本次润色", "info");
}

// ---- 按分章大纲批量生成 ----
async function loadBatchPlan() {
  try {
    const r = await api("/api/batch/plan");
    batchPlan.value = r.chapters || [];
    outlineAutoParsed.value = !!r.outline_parsed_from_overall;
    const valid = new Set(batchPlan.value.map((p: any) => p.chapter_no));
    selectedEps.value = selectedEps.value.filter((n) => valid.has(n));
    if (!selectedEps.value.length) {
      selectedEps.value = batchPlan.value.filter((p: any) => !p.has_text).map((p: any) => p.chapter_no);
    }
    if (r.running_job) {
      batchJob.value = r.running_job;
      startBatchPolling(r.running_job.job_id);
    }
  } catch (e: any) {
    toast(e, "err");
  }
}

function toggleAll() {
  selectedEps.value = allSelected.value ? [] : batchPlan.value.map((p: any) => p.chapter_no);
}

async function startBatch(kind: "chapters" | "storyboard") {
  if (batchStarting.value) return;
  if (!selectedEps.value.length) {
    toast("请先勾选要处理的章", "warn");
    return;
  }
  batchStarting.value = true;
  try {
    const job = await post("/api/batch", { kind, chapter_nos: selectedEps.value });
    batchJob.value = job;
    if (job.status === "running") {
      const pending = (job.items || []).filter((i: any) => i.status === "pending").length;
      toast(
        kind === "chapters"
          ? `已开始批量生成正文（${pending} 章），在下方查看进度`
          : `已开始批量生成分镜（${pending} 集），在下方查看进度`,
        "info",
      );
      startBatchPolling(job.job_id);
    } else {
      toast(job.message || "所选范围均已处理过", "info");
    }
    await loadBatchPlan();
  } catch (e: any) {
    toast(e, "err");
  } finally {
    batchStarting.value = false;
  }
}

function startBatchPolling(jobId: string) {
  stopBatchPolling();
  batchTimer = window.setInterval(() => pollBatch(jobId), 1500);
}

function stopBatchPolling() {
  if (batchTimer) {
    window.clearInterval(batchTimer);
    batchTimer = null;
  }
}

async function pollBatch(jobId: string) {
  try {
    const job = await api(`/api/batch/${jobId}`);
    batchJob.value = job;
    if (job.status !== "running") {
      stopBatchPolling();
      if (job.status === "failed") toast(job.message || "批量任务失败", "err");
      else if (job.failed) toast(job.message || "批量任务完成（有失败项）", "warn");
      else toast(job.message || "批量任务已完成", job.status === "stopped" ? "info" : "ok");
      await loadBatchPlan();
      await loadList();
    }
  } catch (e: any) {
    stopBatchPolling();
    toast(e, "err");
  }
}

async function stopBatch() {
  if (!batchJob.value || batchJob.value.status !== "running") return;
  try {
    batchJob.value = await post(`/api/batch/${batchJob.value.job_id}/stop`);
    toast(batchJob.value.message || "已请求停止：当前项完成后停止，其余保持待处理", "warn");
  } catch (e: any) {
    toast(e, "err");
  }
}

function jobItem(chapterNo: number): any {
  return jobItems.value[chapterNo];
}

function jobProgressTitle(job: any): string {
  if (!job) return "";
  if (job.status !== "running") return job.message || "";
  if (!job.current_no) return "准备中…";
  return job.kind === "chapters"
    ? `第 ${job.current_no} 章处理中…`
    : `第 ${job.current_no} 集分镜处理中…`;
}

function jobStatusText(item: any): { text: string; cls: string } {
  const j = batchJob.value;
  if (!j || !item) return { text: "", cls: "gray" };
  if (item.status === "running") return { text: "生成中…", cls: "orange" };
  if (item.status === "done") return { text: "已完成", cls: "green" };
  if (item.status === "failed") return { text: "失败", cls: "red" };
  if (item.status === "skipped") return { text: "跳过", cls: "gray" };
  if (j.status === "stopped" || j.status === "failed") return { text: "未处理", cls: "gray" };
  return { text: "等待", cls: "gray" };
}

function jobStatusLabel(status: string): string {
  const m: Record<string, string> = { running: "进行中", done: "已完成", failed: "失败", stopped: "已停止" };
  return m[status] || status;
}

function jobStatusClass(status: string): string {
  const m: Record<string, string> = { running: "orange", done: "green", failed: "red", stopped: "gray" };
  return m[status] || "gray";
}

onMounted(() => {
  loadList();
  loadBatchPlan();
  api("/api/bible")
    .then((b) => {
      bibleChapters.value = b.outline?.chapters || [];
    })
    .catch(() => {});
});

onUnmounted(() => {
  if (localTimer) window.clearInterval(localTimer);
  stopBatchPolling();
});
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">文 · 章节</h2>
    <span class="page-sub">TEXT MODULE · 以章为单位 · 一章可对应多集</span>
  </div>

  <div v-if="localBusyText" class="panel running-panel">
    <div class="row">
      <strong>{{ localBusyText }}</strong>
      <span class="muted">已等待 {{ localElapsed }} 秒 · 请勿关闭或刷新页面，完成后会自动提示</span>
    </div>
    <div class="progress indeterminate"><i></i></div>
  </div>

  <div class="panel">
    <div class="row">
      <span class="muted">当前章节</span>
      <span class="pick">
        <select class="pick-select" :value="current?.id || ''" @change="(e: any) => openChapter(e.target.value)">
          <option v-if="!chapters.length" value="">（暂无章节）</option>
          <option v-for="c in chapters" :key="c.id" :value="c.id">
            {{ c.id }} · {{ c.title }}（{{ c.text_length }}字）
          </option>
        </select>
        <span class="caret">▼</span>
      </span>
      <button class="btn primary small" @click="showCreate = !showCreate">
        {{ showCreate ? "收起" : "＋ 新建章" }}
      </button>
      <span v-if="!chapters.length" class="muted">暂无章节，点击「新建章」或下方「批量生成正文」开始</span>
    </div>
    <div class="muted" style="margin-top: 8px">
      提示：世界观 / 角色 / 分章大纲请先在「框架」Tab 搭好，会自动作为上下文注入章节与分镜生成。
    </div>

    <div v-if="showCreate" style="margin-top: 14px">
      <div class="row">
        <select
          v-if="bibleChapters.length"
          class="input"
          style="width: 220px"
          @change="(e: any) => pickOutline(e.target.value)"
        >
          <option value="">从分章大纲预填…</option>
          <option v-for="ch in bibleChapters" :key="ch.chapter_no" :value="ch.chapter_no">
            第{{ ch.chapter_no }}章 {{ ch.title }}
          </option>
        </select>
        <input class="input" style="width: 170px" v-model="createForm.chapter_id" placeholder="章ID（可空，自动 chNN）" />
        <input class="input" style="width: 220px" v-model="createForm.title" placeholder="标题，如 第一章 雨夜重逢" />
        <input class="input" style="width: 260px" v-model="createForm.summary" placeholder="本章概要" />
        <span class="switch" :class="{ on: createForm.generate }" @click="createForm.generate = !createForm.generate">
          <i></i>由 LLM 按概要生成正文
        </span>
        <button class="btn primary small" :disabled="creating" @click="createChapter">{{ creating ? "创建中…" : "创建" }}</button>
      </div>
      <textarea
        v-if="!createForm.generate"
        class="textarea"
        rows="4"
        style="margin-top: 10px"
        v-model="createForm.text"
        placeholder="直接粘贴本章正文"
      ></textarea>
    </div>
  </div>

  <template v-if="current">
    <div class="panel">
      <div class="row" style="margin-bottom: 10px">
        <input class="input" style="width: 240px" v-model="current.title" />
        <select class="input" v-model="current.status" style="width: 100px">
          <option value="DRAFT">草稿</option>
          <option value="FINAL">定稿</option>
        </select>
        <button class="btn primary small" :disabled="saving" @click="saveChapter()">{{ saving ? "保存中…" : "保存" }}</button>
        <button class="btn small" :disabled="busy" @click="continueWrite">{{ continuing ? "续写中…" : "续写 / 完善正文" }}</button>
        <button class="btn ghost" @click="deleteChapter">删除本章</button>
        <a class="btn small" :href="`/api/chapters/${current.id}/export`">导出 TXT</a>
        <span class="muted">已用于：</span>
        <span v-for="u in current.used_in || []" :key="u.episode_id" class="tag blue">{{ u.episode_id }}</span>
        <span v-if="!(current.used_in || []).length" class="muted">未入集</span>
      </div>
      <textarea ref="textRef" class="textarea" rows="12" v-model="current.text" placeholder="章节正文"></textarea>
    </div>

    <div class="panel">
      <div class="row" style="margin-bottom: 8px">
        <strong>AI 微调润色</strong>
        <span class="muted">在正文里选中一段文字可只润色选中部分；不选则润色整章。结果先预览，点「应用并保存」才会写回章节</span>
      </div>
      <div class="row" style="gap: 6px; margin-bottom: 8px">
        <span v-for="p in polishPresets" :key="p" class="chip" @click="polishInstruction = p">{{ p }}</span>
      </div>
      <div class="row">
        <input
          class="input"
          style="flex: 1; min-width: 240px"
          v-model="polishInstruction"
          placeholder="输入修改要求，例如：把这段改写得更符合于明嚣张的口吻，保留原意"
        />
        <button class="btn primary small" :disabled="polishBusy" @click="startPolish('selection')">{{ polishBusy ? "润色中…" : "润色选中" }}</button>
        <button class="btn small" :disabled="polishBusy" @click="startPolish('chapter')">{{ polishBusy ? "润色中…" : "润色整章" }}</button>
      </div>
      <div v-if="polishBusy" class="muted" style="margin-top: 8px">模型正在按要求润色（通常 20–60 秒），请稍候…</div>
      <div v-if="polishPreview" class="polish-preview">
        <div class="row" style="margin-bottom: 6px; align-items: center">
          <strong>润色预览（{{ polishPreview.scope === "selection" ? "选中片段" : "整章" }}）</strong>
          <span style="margin-left: auto"></span>
          <button class="btn success small" @click="applyPolish">应用并保存</button>
          <button class="btn ghost small" @click="discardPolish">放弃</button>
        </div>
        <div v-if="polishPreview.notes" class="muted" style="margin-bottom: 4px">修改说明：{{ polishPreview.notes }}</div>
        <div class="polish-compare">
          <div>
            <div class="muted" style="margin-bottom: 4px">原文</div>
            <textarea class="textarea" rows="8" readonly :value="polishPreview.original"></textarea>
          </div>
          <div>
            <div class="muted" style="margin-bottom: 4px">润色后</div>
            <textarea class="textarea" rows="8" readonly :value="polishPreview.text"></textarea>
          </div>
        </div>
      </div>
    </div>

    <div class="panel">
      <div class="row" style="margin-bottom: 10px"><strong>由本章生成分镜 → 归属分集</strong></div>
      <div class="row">
        <input class="input" style="width: 200px" v-model="sbForm.episode_id" placeholder="归属集（留空自动 epNN）" />
        <input class="input" style="width: 220px" v-model="sbForm.summary" placeholder="分集概要（可空）" />
        <input class="input" style="width: 96px" type="number" v-model="sbForm.part_no" placeholder="段号" />
        <input class="input" style="width: 110px" type="number" v-model="sbForm.range_start" placeholder="正文起(字)" />
        <input class="input" style="width: 110px" type="number" v-model="sbForm.range_end" placeholder="正文止(字)" />
        <button class="btn primary" :disabled="busy" @click="storyboard">{{ sbBusy ? "生成中…" : "生成分镜" }}</button>
      </div>
      <div class="muted" style="margin-top: 8px">
        分镜生成约 30 秒–3 分钟（长章节按块生成 + 设定锁校验 + Critic 审校），进度见页面顶部提示与右下角进度卡。
      </div>
      <div class="muted" style="margin-top: 8px">
        一章可不等于一集：拆多集用不同段号 / 片段范围；多章合一集在接口用 chapter_ids 传入多个章节。
      </div>
    </div>
  </template>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>按分章大纲批量生成</strong>
      <button class="btn small" :disabled="batchRunning" @click="loadBatchPlan">刷新列表</button>
      <span class="muted">按「框架 → 分章大纲」逐章处理；已有正文/分镜的自动跳过，再点一次只补缺的（断点续跑）</span>
    </div>
    <div v-if="!batchPlan.length" class="muted">
      框架里还没有分章大纲：先到「框架」Tab 填写分章大纲（或在「总大纲」里按「第1章《标题》概要…」逐章粘贴），再回来这里批量生成。
    </div>
    <template v-else>
      <div v-if="outlineAutoParsed" class="muted" style="margin-bottom: 8px; color: var(--amber)">
        分章大纲列表为空，已自动从「总大纲」识别出 {{ batchPlan.length }} 章（首次点批量生成时会自动写入分章大纲）。也可先到「框架」Tab 点「从总大纲拆成多章」检查后保存。
      </div>
      <table>
        <thead>
          <tr>
            <th style="width: 34px">
              <input type="checkbox" :checked="allSelected" :disabled="batchRunning" @change="toggleAll" />
            </th>
            <th>章</th>
            <th>章标题</th>
            <th>正文</th>
            <th>分镜（对应集）</th>
            <th v-if="batchJob">任务状态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="p in batchPlan" :key="p.chapter_no">
            <td>
              <input type="checkbox" :value="p.chapter_no" v-model="selectedEps" :disabled="batchRunning" />
            </td>
            <td>第 {{ p.chapter_no }} 章</td>
            <td>{{ p.title || "（未命名）" }}</td>
            <td>
              <span class="tag" :class="p.has_text ? 'green' : 'gray'">
                {{ p.has_text ? p.text_length + " 字" : p.chapter_id ? "有章无正文" : "未建章" }}
              </span>
            </td>
            <td>
              <span class="muted" style="font-size: 12px; margin-right: 4px">{{ p.episode_id }}</span>
              <span class="tag" :class="p.has_scenes ? 'blue' : 'gray'">{{ p.has_scenes ? "已有分镜" : "无" }}</span>
            </td>
            <td v-if="batchJob">
              <span v-if="jobItem(p.chapter_no)" class="tag" :class="jobStatusText(jobItem(p.chapter_no)).cls">
                {{ jobStatusText(jobItem(p.chapter_no)).text }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
      <div class="row" style="margin-top: 10px; align-items: center">
        <button
          class="btn primary small"
          :disabled="batchRunning || batchStarting || !selectedEps.length"
          @click="startBatch('chapters')"
        >
          {{ batchStarting ? "提交中…" : `批量生成正文（${selectedEps.length} 章）` }}
        </button>
        <button
          class="btn small"
          :disabled="batchRunning || batchStarting || !selectedEps.length"
          @click="startBatch('storyboard')"
        >
          批量生成分镜（{{ selectedEps.length }} 集）
        </button>
        <button v-if="batchRunning" class="btn ghost small" @click="stopBatch">停止</button>
        <span class="muted">正文与分镜分开跑：建议先出正文、审一遍/润色，再批量出分镜</span>
      </div>
      <div v-if="batchJob" style="margin-top: 12px">
        <div class="row">
          <strong>
            {{ batchJob.kind === "chapters" ? "批量正文" : "批量分镜" }}：{{ jobProgressTitle(batchJob) }}
          </strong>
          <span class="tag" :class="jobStatusClass(batchJob.status)">{{ jobStatusLabel(batchJob.status) }}</span>
          <span class="muted">
            完成 {{ batchJob.done }} · 失败 {{ batchJob.failed }} · 跳过 {{ batchJob.skipped }} · 共 {{ batchJob.total }}
          </span>
        </div>
        <div class="progress"><i :style="{ width: batchPercent + '%' }"></i></div>
        <div
          v-for="it in failedItems"
          :key="it.chapter_no"
          class="muted"
          style="color: #fda4af; font-size: 12px; margin-top: 4px"
        >
          <template v-if="batchJob.kind === 'chapters'">第 {{ it.chapter_no }} 章失败：{{ it.error }}</template>
          <template v-else>第 {{ it.chapter_no }} 集（{{ it.episode_id }}）失败：{{ it.error }}</template>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.pick-select {
  background: transparent; border: 0; outline: none; color: inherit;
  font-size: 13px; font-family: inherit; font-weight: 600; cursor: pointer; padding: 0;
}
.pick-select option { background: #0d1224; color: #e8eefc; }
</style>
