<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { api, post, put, toast } from "../api";

const saving = ref(false);
const drafting = ref(false);
const premise = ref("");

// 音色类型（value 为内部标识，与 voice_profiles.json 的 key 对应；界面显示中文）
const VOICE_TYPES = [
  { value: "default", label: "默认音色" },
  { value: "male_child", label: "男童" },
  { value: "female_child", label: "女童" },
  { value: "male_teen", label: "少年男声" },
  { value: "female_teen", label: "少女声" },
  { value: "male_young", label: "青年男声" },
  { value: "female_young", label: "青年女声" },
  { value: "male_middle", label: "中年男声" },
  { value: "female_middle", label: "中年女声" },
  { value: "male_old", label: "老年男声" },
  { value: "female_old", label: "老年女声" },
  { value: "narrator", label: "旁白" },
];

function blank() {
  return {
    title: "", genre: "", logline: "", tone: "", style_guide: "",
    worldview: "", background: "", rulesText: "",
    outline: { overall: "", volumes: [], episodes: [] as any[] },
    characters: [] as any[],
  };
}
const bible = reactive<any>(blank());

function applyBible(data: any) {
  Object.assign(bible, blank(), {
    title: data.title || "", genre: data.genre || "", logline: data.logline || "",
    tone: data.tone || "", style_guide: data.style_guide || "",
    worldview: data.worldview || "", background: data.background || "",
    rulesText: Array.isArray(data.rules) ? data.rules.join("\n") : "",
    outline: {
      overall: data.outline?.overall || "",
      volumes: data.outline?.volumes || [],
      episodes: Array.isArray(data.outline?.episodes) ? data.outline.episodes : [],
    },
    characters: Array.isArray(data.characters) ? data.characters : [],
  });
}

async function load() {
  try { applyBible(await api("/api/bible")); }
  catch (e: any) { toast(String(e), "err"); }
}

async function save() {
  saving.value = true;
  try {
    const payload = {
      title: bible.title, genre: bible.genre, logline: bible.logline, tone: bible.tone,
      style_guide: bible.style_guide, worldview: bible.worldview, background: bible.background,
      rules: String(bible.rulesText || "").split("\n").map((s) => s.trim()).filter(Boolean),
      outline: bible.outline, characters: bible.characters,
    };
    applyBible(await put("/api/bible", payload));
    toast("框架已保存（角色已同步为角色卡）");
  } catch (e: any) { toast(String(e), "err"); }
  finally { saving.value = false; }
}

async function draft() {
  if (!premise.value.trim()) { toast("先输入一句话灵感或题材", "err"); return; }
  drafting.value = true;
  try {
    applyBible(await post("/api/bible/draft", { premise: premise.value.trim() }));
    toast("已生成框架草案，请检查修改后保存");
  } catch (e: any) { toast(String(e), "err"); }
  finally { drafting.value = false; }
}

function addCharacter() {
  bible.characters.push({
    name: "", role: "配角", age: "", gender: "", appearance: "", personality: "",
    speech_style: "", default_costume: "", voice_type: "default", background: "",
  });
}
function removeCharacter(i: number) { bible.characters.splice(i, 1); }
function addEpisode() {
  const nums = bible.outline.episodes.map((e: any) => Number(e.ep_no) || 0);
  const next = nums.length ? Math.max(...nums) + 1 : 1;
  bible.outline.episodes.push({ ep_no: next, title: "", summary: "" });
}
function removeEpisode(i: number) { bible.outline.episodes.splice(i, 1); }

onMounted(load);
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">框架 · 小说设定</h2>
    <span class="page-sub">BIBLE · 世界观 / 背景 / 角色 / 分集大纲</span>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>AI 一键搭框架</strong>
      <span class="muted">输入一句话灵感/题材，自动生成世界观、角色与分集大纲草案（可修改后再保存）</span>
    </div>
    <div class="row">
      <input class="input" style="flex: 1; min-width: 260px" v-model="premise"
        placeholder="例：雨夜重逢的都市悬疑，男主在霓虹街头遇见失踪三年的前女友" />
      <button class="btn primary" :disabled="drafting" @click="draft">{{ drafting ? "生成中…" : "生成框架草案" }}</button>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>基本信息</strong>
      <button class="btn primary small" :disabled="saving" style="margin-left: auto" @click="save">保存框架</button>
    </div>
    <div class="row">
      <input class="input" style="width: 220px" v-model="bible.title" placeholder="作品名" />
      <input class="input" style="width: 180px" v-model="bible.genre" placeholder="题材（都市/玄幻/悬疑…）" />
      <input class="input" style="width: 260px" v-model="bible.tone" placeholder="整体基调" />
    </div>
    <div class="row" style="margin-top: 10px">
      <input class="input" style="flex: 1; min-width: 300px" v-model="bible.logline" placeholder="一句话简介 / logline" />
    </div>
    <div class="row" style="margin-top: 10px">
      <input class="input" style="flex: 1; min-width: 300px" v-model="bible.style_guide"
        placeholder="画风 / 文风指南（会用于生图风格与写作约束）" />
    </div>
    <div class="row" style="margin-top: 10px; align-items: flex-start">
      <div style="flex: 1; min-width: 300px">
        <div class="muted" style="margin-bottom: 4px">世界观</div>
        <textarea class="textarea" rows="5" v-model="bible.worldview" placeholder="世界观设定（300-600 字）"></textarea>
      </div>
      <div style="flex: 1; min-width: 300px">
        <div class="muted" style="margin-bottom: 4px">故事背景 / 前史</div>
        <textarea class="textarea" rows="5" v-model="bible.background" placeholder="故事发生前的背景与前史"></textarea>
      </div>
    </div>
    <div style="margin-top: 10px">
      <div class="muted" style="margin-bottom: 4px">写作铁律（每行一条，会注入章节与分镜生成）</div>
      <textarea class="textarea" rows="3" v-model="bible.rulesText"
        placeholder="例：男主说话简短克制 / 每章结尾留钩子"></textarea>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>角色设定（{{ bible.characters.length }}）</strong>
      <button class="btn small" @click="addCharacter">＋ 添加角色</button>
      <span class="muted">保存后自动同步为 characters/&lt;name&gt;/char_card.json</span>
    </div>
    <div v-if="!bible.characters.length" class="muted">还没有角色，可点「生成框架草案」或手动添加</div>
    <div v-for="(c, i) in bible.characters" :key="i" class="char-card">
      <div class="row">
        <input class="input" style="width: 140px" v-model="c.name" placeholder="角色名" />
        <input class="input" style="width: 120px" v-model="c.role" placeholder="定位（主角/女主/反派）" />
        <select class="input" style="width: 130px" v-model="c.voice_type" title="配音音色类型（在项目 voice_profiles.json 中配置具体音色）">
          <option v-if="!VOICE_TYPES.some((v) => v.value === c.voice_type)" :value="c.voice_type">{{ c.voice_type }}</option>
          <option v-for="v in VOICE_TYPES" :key="v.value" :value="v.value">{{ v.label }}</option>
        </select>
        <input class="input" style="width: 80px" v-model="c.age" placeholder="年龄" />
        <input class="input" style="width: 80px" v-model="c.gender" placeholder="性别" />
        <input class="input" style="flex: 1; min-width: 160px" v-model="c.default_costume" placeholder="常服" />
        <button class="btn ghost" @click="removeCharacter(i)">删除</button>
      </div>
      <div class="row" style="margin-top: 8px; align-items: flex-start">
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.appearance" placeholder="外貌（生图细节）"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.personality" placeholder="性格"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.speech_style" placeholder="说话风格/口癖"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.background" placeholder="人物背景"></textarea>
      </div>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>分集大纲</strong>
      <button class="btn small" @click="addEpisode">＋ 添加分集</button>
      <span class="muted">「文」Tab 新建章节时可从分集大纲一键预填概要</span>
    </div>
    <textarea class="textarea" rows="3" v-model="bible.outline.overall" placeholder="总大纲（主线 / 冲突 / 结局走向）"></textarea>
    <div v-for="(ep, i) in bible.outline.episodes" :key="i" class="row" style="margin-top: 10px; align-items: flex-start">
      <input class="input" type="number" style="width: 70px" v-model.number="ep.ep_no" />
      <input class="input" style="width: 200px" v-model="ep.title" placeholder="分集标题" />
      <textarea class="textarea" rows="2" style="flex: 1; min-width: 260px; width: auto" v-model="ep.summary" placeholder="本集剧情概要（冲突 + 钩子）"></textarea>
      <button class="btn ghost" @click="removeEpisode(i)">删除</button>
    </div>
  </div>

  <div class="panel" style="display: flex; justify-content: flex-end">
    <button class="btn primary" :disabled="saving" @click="save">{{ saving ? "保存中…" : "保存框架" }}</button>
  </div>
</template>

<style scoped>
.char-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px;
  margin-bottom: 10px;
  background: rgba(148, 163, 204, 0.035);
  transition: border-color 0.2s, background 0.2s;
}
.char-card:hover { border-color: var(--line-2); background: rgba(148, 163, 204, 0.055); }
</style>
