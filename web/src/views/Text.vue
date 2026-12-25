<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { api, post, put, toast } from "../api";
import { bumpRefresh, setEpisode } from "../store";

const router = useRouter();
const chapters = ref<any[]>([]);
const current = ref<any>(null);
const showCreate = ref(false);
const busy = ref(false);
const sbBusy = ref(false);
const sbElapsed = ref(0);
let sbTimer: number | null = null;
const bibleEpisodes = ref<any[]>([]);
const createForm = reactive({ chapter_id: "", title: "", summary: "", text: "", generate: false });
const sbForm = reactive({ episode_id: "", summary: "", part_no: "1", range_start: "", range_end: "" });

function pickOutline(epNo: string) {
  const ep = bibleEpisodes.value.find((e: any) => String(e.ep_no) === epNo);
  if (!ep) return;
  if (ep.title) createForm.title = ep.title;
  if (ep.summary) createForm.summary = ep.summary;
}

async function loadList() {
  chapters.value = await api("/api/chapters");
  if (!current.value && chapters.value.length) await openChapter(chapters.value[0].id);
}

async function openChapter(id: string) {
  if (!id) return;
  current.value = await api(`/api/chapters/${id}`);
  sbForm.summary = current.value.summary || "";
}

async function createChapter() {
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
    toast(String(e), "err");
  } finally {
    busy.value = false;
  }
}

async function saveChapter() {
  if (!current.value) return;
  try {
    current.value = await put(`/api/chapters/${current.value.id}`, {
      title: current.value.title,
      summary: current.value.summary,
      text: current.value.text,
      status: current.value.status,
    });
    toast("章节已保存");
    await loadList();
  } catch (e: any) {
    toast(String(e), "err");
  }
}

async function continueWrite() {
  if (!current.value) return;
  busy.value = true;
  try {
    current.value = await post(`/api/chapters/${current.value.id}/continue`);
    toast("已续写 / 更新正文");
    await loadList();
  } catch (e: any) {
    toast(String(e), "err");
  } finally {
    busy.value = false;
  }
}

async function deleteChapter() {
  if (!current.value) return;
  const title = current.value.title || current.value.id;
  if (!window.confirm(`确定删除章节「${title}」？\n正文与章↔集关联会被移除；已生成的分镜/集不会删除。`)) return;
  try {
    await api(`/api/chapters/${current.value.id}`, { method: "DELETE" });
    toast(`已删除章节 ${current.value.id}`);
    current.value = null;
    await loadList();
  } catch (e: any) {
    toast(String(e), "err");
  }
}

async function storyboard() {
  if (!current.value || sbBusy.value) return;
  busy.value = true;
  sbBusy.value = true;
  sbElapsed.value = 0;
  if (sbTimer) window.clearInterval(sbTimer);
  sbTimer = window.setInterval(() => {
    sbElapsed.value += 1;
  }, 1000);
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
    router.push("/audio");
  } catch (e: any) {
    toast(String(e), "err");
  } finally {
    busy.value = false;
    sbBusy.value = false;
    if (sbTimer) {
      window.clearInterval(sbTimer);
      sbTimer = null;
    }
  }
}

onMounted(() => {
  loadList();
  api("/api/bible")
    .then((b) => {
      bibleEpisodes.value = b.outline?.episodes || [];
    })
    .catch(() => {});
});

onUnmounted(() => {
  if (sbTimer) window.clearInterval(sbTimer);
});
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">文 · 章节</h2>
    <span class="page-sub">TEXT MODULE · 以章为单位 · 一章可对应多集</span>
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
      <span v-if="!chapters.length" class="muted">暂无章节，点击「新建章」开始</span>
    </div>
    <div class="muted" style="margin-top: 8px">
      提示：世界观 / 角色 / 分集大纲请先在「框架」Tab 搭好，会自动作为上下文注入章节与分镜生成。
    </div>

    <div v-if="showCreate" style="margin-top: 14px">
      <div class="row">
        <select
          v-if="bibleEpisodes.length"
          class="input"
          style="width: 220px"
          @change="(e: any) => pickOutline(e.target.value)"
        >
          <option value="">从分集大纲预填…</option>
          <option v-for="ep in bibleEpisodes" :key="ep.ep_no" :value="ep.ep_no">
            第{{ ep.ep_no }}集 {{ ep.title }}
          </option>
        </select>
        <input class="input" style="width: 170px" v-model="createForm.chapter_id" placeholder="章ID（可空，自动 chNN）" />
        <input class="input" style="width: 220px" v-model="createForm.title" placeholder="标题，如 第一章 雨夜重逢" />
        <input class="input" style="width: 260px" v-model="createForm.summary" placeholder="本章概要" />
        <span class="switch" :class="{ on: createForm.generate }" @click="createForm.generate = !createForm.generate">
          <i></i>由 LLM 按概要生成正文
        </span>
        <button class="btn primary small" :disabled="busy" @click="createChapter">创建</button>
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
        <button class="btn primary small" @click="saveChapter">保存</button>
        <button class="btn small" :disabled="busy" @click="continueWrite">续写 / 完善正文</button>
        <button class="btn ghost" @click="deleteChapter">删除本章</button>
        <a class="btn small" :href="`/api/chapters/${current.id}/export`">导出 TXT</a>
        <span class="muted">已用于：</span>
        <span v-for="u in current.used_in || []" :key="u.episode_id" class="tag blue">{{ u.episode_id }}</span>
        <span v-if="!(current.used_in || []).length" class="muted">未入集</span>
      </div>
      <textarea class="textarea" rows="12" v-model="current.text" placeholder="章节正文"></textarea>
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
      <div v-if="sbBusy" class="muted" style="margin-top: 8px">
        分镜生成中：分块生成 + 设定锁校验 + Critic 审校，长章节可能需要 1–3 分钟，请勿关闭或刷新页面…（已等待 {{ sbElapsed }} 秒）
      </div>
      <div class="muted" style="margin-top: 8px">
        一章可不等于一集：拆多集用不同段号 / 片段范围；多章合一集在接口用 chapter_ids 传入多个章节。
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
