<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { api, confirmDialog, post, promptDialog, put, toast } from "../api";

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

// 角色卡字段别名（中英文）→ 内部字段名，用于「一键粘贴填充」：支持 JSON 或每行「字段：内容」
const FIELD_ALIASES: Record<string, string> = {
  角色名: "name", 名字: "name", 姓名: "name", 名称: "name", name: "name",
  定位: "role", 角色: "role", 角色定位: "role", 身份: "role", role: "role",
  年龄: "age", age: "age",
  性别: "gender", gender: "gender",
  外貌: "appearance", 外观: "appearance", 长相: "appearance", 形象: "appearance", appearance: "appearance",
  性格: "personality", personality: "personality",
  说话风格: "speech_style", 说话风格口癖: "speech_style", 口癖: "speech_style", speech_style: "speech_style",
  常服: "default_costume", 默认服饰: "default_costume", 服饰: "default_costume", 服装: "default_costume",
  costume: "default_costume", default_costume: "default_costume",
  音色: "voice_type", 音色类型: "voice_type", voice_type: "voice_type",
  背景: "background", 人物背景: "background", 背景故事: "background", background: "background",
};

function normalizeVoiceType(raw: string): string {
  const s = String(raw || "").trim();
  if (!s) return "default";
  const hit = VOICE_TYPES.find((t) => t.value === s || t.label === s);
  return hit ? hit.value : s;
}

function newCharacter(src: Record<string, string> = {}) {
  return {
    name: "", role: "配角", age: "", gender: "", appearance: "", personality: "",
    speech_style: "", default_costume: "", voice_type: "default", background: "",
    ...src,
  };
}

function mapCharFields(obj: any): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(obj || {})) {
    const rawKey = String(k).trim();
    const key = FIELD_ALIASES[rawKey] || FIELD_ALIASES[rawKey.toLowerCase()];
    if (!key) continue;
    const val = (Array.isArray(v) ? v.join(" / ") : v == null ? "" : String(v)).trim();
    if (key === "voice_type") out.voice_type = normalizeVoiceType(val);
    else if (val) out[key] = val;
  }
  return out;
}

// 解析剪贴板角色文本：支持 JSON（对象/数组/含 characters 的对象）或「字段：内容」多行文本（空行或再次出现角色名分隔多个角色）
function parseCharacters(text: string): Record<string, string>[] | null {
  let t = String(text || "").trim();
  if (!t) return null;
  t = t.replace(/^```[a-zA-Z]*\s*\n?/, "").replace(/\n?```\s*$/, "").trim();
  if (t.startsWith("{") || t.startsWith("[")) {
    try {
      const data = JSON.parse(t);
      const raw = Array.isArray(data) ? data
        : Array.isArray(data?.characters) ? data.characters
        : data?.character ? [data.character] : [data];
      const chars = raw
        .filter((x: any) => x && typeof x === "object")
        .map(mapCharFields)
        .filter((c: Record<string, string>) => Object.keys(c).length > 0);
      if (chars.length) return chars;
    } catch { /* 非合法 JSON，继续按文本解析 */ }
  }
  const blocks: Record<string, string>[] = [];
  let cur: Record<string, string> | null = null;
  let lastKey = "";
  const flush = () => {
    if (cur && Object.keys(cur).length) blocks.push(cur);
    cur = null;
    lastKey = "";
  };
  for (const rawLine of t.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) { flush(); continue; }
    const clean = line.replace(/^[-*•·]\s*/, "");
    const m = clean.match(/^([^:：]{1,20})[:：]\s*(.*)$/);
    const key = m ? FIELD_ALIASES[m[1].trim()] || FIELD_ALIASES[m[1].trim().toLowerCase()] : "";
    if (m && key) {
      if (key === "name" && cur?.name) flush();
      if (!cur) cur = {};
      const val = m[2].trim();
      if (key === "voice_type") cur.voice_type = normalizeVoiceType(val);
      else if (val) cur[key] = val;
      lastKey = key;
    } else if (cur && lastKey) {
      cur[lastKey] = `${cur[lastKey] ? cur[lastKey] + "\n" : ""}${clean}`;
    } else if (clean.length <= 12 && !/[。！？.!?，,；;]/.test(clean)) {
      flush();
      cur = { name: clean };
      lastKey = "name";
    }
  }
  flush();
  return blocks.length ? blocks : null;
}

async function readClipboard(): Promise<string | null> {
  try {
    return await navigator.clipboard.readText();
  } catch {
    return await promptDialog(
      "浏览器不允许直接读取剪贴板",
      "请把角色卡文本粘贴到下面文本框（支持 JSON，或每行「字段：内容」；Ctrl+Enter 提交）",
      "例：\n角色名：良一深\n定位：主角\n外貌：白净阴冷，五官分明\n常服：筑李服\n音色：青年男声",
    );
  }
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch { return false; }
  }
}

function charForCopy(c: any) {
  return {
    name: c.name || "", role: c.role || "", age: c.age ?? "", gender: c.gender || "",
    appearance: c.appearance || "", personality: c.personality || "",
    speech_style: c.speech_style || "", default_costume: c.default_costume || "",
    voice_type: c.voice_type || "default", background: c.background || "",
  };
}

async function copyCharacter(c: any, i: number) {
  const ok = await writeClipboard(JSON.stringify(charForCopy(c), null, 2));
  if (ok) toast(`已复制角色「${c.name || "第 " + (i + 1) + " 个"}」，可粘贴添加或粘贴填充`);
  else toast("复制失败：浏览器不允许写入剪贴板", "err");
}

async function copyAllCharacters() {
  const list = bible.characters.filter((c: any) => c.name || c.appearance || c.personality);
  if (!list.length) { toast("还没有可复制的角色", "err"); return; }
  const ok = await writeClipboard(JSON.stringify(list.map(charForCopy), null, 2));
  if (ok) toast(`已复制全部 ${list.length} 个角色卡，可在别处一键粘贴添加`);
  else toast("复制失败：浏览器不允许写入剪贴板", "err");
}

async function pasteAdd() {
  const text = await readClipboard();
  if (text == null) return;
  const chars = parseCharacters(text);
  if (!chars || !chars.length) {
    toast("未识别到角色信息：支持 JSON 角色卡，或每行「字段：内容」（角色名/定位/外貌/性格/说话风格/常服/音色/背景）", "err");
    return;
  }
  for (const ch of chars) bible.characters.push(newCharacter(ch));
  toast(`已粘贴添加 ${chars.length} 个角色${chars.some((c) => !c.name) ? "（部分缺少角色名，请补全）" : ""}，记得保存框架`);
}

async function pasteFill(c: any, i: number) {
  const text = await readClipboard();
  if (text == null) return;
  const chars = parseCharacters(text);
  if (!chars || !chars.length) {
    toast("未识别到角色信息：支持 JSON 角色卡，或每行「字段：内容」", "err");
    return;
  }
  Object.assign(c, chars[0]);
  toast(`已用剪贴板内容填充「${c.name || "第 " + (i + 1) + " 个"}」，记得保存框架`);
}

function blank() {
  return {
    title: "", genre: "", logline: "", tone: "", style_guide: "",
    worldview: "", background: "", rulesText: "",
    outline: { overall: "", volumes: [], chapters: [] as any[] },
    characters: [] as any[],
  };
}
const bible = reactive<any>(blank());

// ---- 面板收起 / 展开（记住上次状态） ----
const SECTIONS_KEY = "av_bible_collapsed";
const collapsed = reactive<Record<string, boolean>>({ basic: false, characters: false, chapters: false });
try {
  const saved = JSON.parse(localStorage.getItem(SECTIONS_KEY) || "{}");
  for (const k of Object.keys(collapsed)) if (typeof saved?.[k] === "boolean") collapsed[k] = saved[k];
} catch {
  /* ignore */
}
function toggleSection(key: string) {
  collapsed[key] = !collapsed[key];
  try {
    localStorage.setItem(SECTIONS_KEY, JSON.stringify(collapsed));
  } catch {
    /* ignore */
  }
}
function setAllSections(val: boolean) {
  for (const k of Object.keys(collapsed)) collapsed[k] = val;
  try {
    localStorage.setItem(SECTIONS_KEY, JSON.stringify(collapsed));
  } catch {
    /* ignore */
  }
}
const allCollapsed = computed(() => Object.values(collapsed).every(Boolean));
const basicSummary = computed(() => {
  const parts: string[] = [bible.title || "未命名"];
  if (bible.genre) parts.push(bible.genre);
  parts.push(`世界观 ${(bible.worldview || "").length} 字`);
  const rules = String(bible.rulesText || "")
    .split("\n")
    .filter((s) => s.trim()).length;
  parts.push(`铁律 ${rules} 条`);
  return parts.join(" · ");
});
const charSummary = computed(() => {
  const names = (bible.characters || []).map((c: any) => String(c.name || "").trim()).filter(Boolean);
  const shown = names.slice(0, 6).join("、") + (names.length > 6 ? "…" : "");
  return `${(bible.characters || []).length} 个角色${shown ? "：" + shown : ""}`;
});
const outlineSummary = computed(() => {
  const chs = (bible.outline.chapters || []).filter(
    (c: any) => String(c.title || "").trim() || String(c.summary || "").trim(),
  );
  return `${chs.length} 章 · 总大纲 ${(bible.outline.overall || "").length} 字`;
});
const splitting = ref(false);

async function splitOutline() {
  splitting.value = true;
  try {
    const r = await post("/api/bible/parse-outline", { text: bible.outline.overall || "" });
    if (!r.count) {
      toast("没有在总大纲里识别到「第N章《标题》概要」格式的分章，可把分章大纲文字贴到「总大纲」后再试", "warn");
      return;
    }
    const existing = (bible.outline.chapters || []).filter(
      (c: any) => String(c.title || "").trim() || String(c.summary || "").trim(),
    );
    if (existing.length) {
      const ok = await confirmDialog({
        title: "覆盖现有分章大纲？",
        message: `识别到 ${r.count} 章，将替换现有的 ${existing.length} 条分章大纲（点「保存框架」后才写入）。`,
        okText: "替换",
      });
      if (!ok) return;
    }
    bible.outline.chapters = r.chapters;
    toast(`已解析 ${r.count} 章，请检查后点「保存框架」`);
  } catch (e: any) {
    toast(e, "err");
  } finally {
    splitting.value = false;
  }
}

function applyBible(data: any) {
  Object.assign(bible, blank(), {
    title: data.title || "", genre: data.genre || "", logline: data.logline || "",
    tone: data.tone || "", style_guide: data.style_guide || "",
    worldview: data.worldview || "", background: data.background || "",
    rulesText: Array.isArray(data.rules) ? data.rules.join("\n") : "",
    outline: {
      overall: data.outline?.overall || "",
      volumes: data.outline?.volumes || [],
      chapters: Array.isArray(data.outline?.chapters)
        ? data.outline.chapters
        : Array.isArray(data.outline?.episodes)
          ? data.outline.episodes.map((e: any) => ({ chapter_no: e.chapter_no ?? e.ep_no ?? 1, title: e.title || "", summary: e.summary || "" }))
          : [],
    },
    characters: Array.isArray(data.characters) ? data.characters : [],
  });
}

async function load() {
  try { applyBible(await api("/api/bible")); }
  catch (e: any) { toast(e, "err"); }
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
  } catch (e: any) { toast(e, "err"); }
  finally { saving.value = false; }
}

async function draft() {
  if (!premise.value.trim()) { toast("先输入一句话灵感或题材", "err"); return; }
  drafting.value = true;
  try {
    applyBible(await post("/api/bible/draft", { premise: premise.value.trim() }));
    toast("已生成框架草案，请检查修改后保存");
  } catch (e: any) { toast(e, "err"); }
  finally { drafting.value = false; }
}

function addCharacter() {
  bible.characters.push(newCharacter());
}
function removeCharacter(i: number) { bible.characters.splice(i, 1); }
function addChapter() {
  const nums = (bible.outline.chapters || []).map((c: any) => Number(c.chapter_no) || 0);
  const next = nums.length ? Math.max(...nums) + 1 : 1;
  bible.outline.chapters.push({ chapter_no: next, title: "", summary: "" });
}
function removeChapter(i: number) { bible.outline.chapters.splice(i, 1); }

onMounted(load);
</script>

<template>
  <div class="page-head">
    <h2 class="page-title">框架 · 小说设定</h2>
    <span class="page-sub">BIBLE · 世界观 / 背景 / 角色 / 分章大纲</span>
    <button class="btn ghost small" style="margin-left: auto" @click="setAllSections(!allCollapsed)">
      {{ allCollapsed ? "展开全部" : "收起全部" }}
    </button>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <strong>AI 一键搭框架</strong>
      <span class="muted">输入一句话灵感/题材，自动生成世界观、角色与分章大纲草案（可修改后再保存）</span>
    </div>
    <div class="row">
      <input class="input" style="flex: 1; min-width: 260px" v-model="premise"
        placeholder="例：雨夜重逢的都市悬疑，男主在霓虹街头遇见失踪三年的前女友" />
      <button class="btn primary" :disabled="drafting" @click="draft">{{ drafting ? "生成中…" : "生成框架草案" }}</button>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <button class="section-toggle" :aria-expanded="!collapsed.basic" :title="collapsed.basic ? '展开基本信息' : '收起基本信息'" @click="toggleSection('basic')">
        <span class="chev" :class="{ rotated: collapsed.basic }">▾</span>
        <strong>基本信息</strong>
      </button>
      <span v-if="collapsed.basic" class="collapsed-summary">{{ basicSummary }}</span>
      <button class="btn primary small" :disabled="saving" style="margin-left: auto" @click="save">保存框架</button>
    </div>
    <div v-show="!collapsed.basic">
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
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <button class="section-toggle" :aria-expanded="!collapsed.characters" :title="collapsed.characters ? '展开角色设定' : '收起角色设定'" @click="toggleSection('characters')">
        <span class="chev" :class="{ rotated: collapsed.characters }">▾</span>
        <strong>角色设定（{{ bible.characters.length }}）</strong>
      </button>
      <span v-if="collapsed.characters" class="collapsed-summary">{{ charSummary }}</span>
      <button class="btn small" @click="addCharacter">＋ 添加角色</button>
      <button class="btn small" title="从剪贴板粘贴角色卡并新增：支持 JSON（单个/数组），或每行「字段：内容」（角色名/定位/年龄/性别/外貌/性格/说话风格/常服/音色/背景），空行分隔多个角色" @click="pasteAdd">粘贴添加</button>
      <button v-if="bible.characters.length" class="btn ghost small" title="复制全部角色卡（JSON 数组），可在另一项目一键粘贴添加" @click="copyAllCharacters">复制全部</button>
      <span class="muted">角色卡可一键复制/粘贴填充；保存后自动同步为 characters/&lt;name&gt;/char_card.json</span>
    </div>
    <div v-show="!collapsed.characters">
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
        <button class="btn ghost small" title="复制本角色卡（JSON），可粘贴到其他角色卡或直接粘贴添加" @click="copyCharacter(c, i)">复制</button>
        <button class="btn ghost small" title="用剪贴板内容填充本角色卡（未提供的字段保持不变）" @click="pasteFill(c, i)">粘贴填充</button>
        <button class="btn ghost small" @click="removeCharacter(i)">删除</button>
      </div>
      <div class="row" style="margin-top: 8px; align-items: flex-start">
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.appearance" placeholder="外貌（生图细节）"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.personality" placeholder="性格"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.speech_style" placeholder="说话风格/口癖"></textarea>
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 180px; width: auto" v-model="c.background" placeholder="人物背景"></textarea>
      </div>
    </div>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="margin-bottom: 10px">
      <button class="section-toggle" :aria-expanded="!collapsed.chapters" :title="collapsed.chapters ? '展开分章大纲' : '收起分章大纲'" @click="toggleSection('chapters')">
        <span class="chev" :class="{ rotated: collapsed.chapters }">▾</span>
        <strong>分章大纲（{{ bible.outline.chapters.length }}）</strong>
      </button>
      <span v-if="collapsed.chapters" class="collapsed-summary">{{ outlineSummary }}</span>
      <button class="btn small" @click="addChapter">＋ 添加分章</button>
      <button class="btn small" :disabled="splitting" title="把「总大纲」里的「第N章《标题》概要…」文字自动拆成多章分章大纲" @click="splitOutline">
        {{ splitting ? "解析中…" : "从总大纲拆成多章" }}
      </button>
      <span class="muted">生文维度按「章」组织：「文」Tab 新建章节时可预填本章概要，批量生成正文按此列表逐章生成</span>
    </div>
    <div v-show="!collapsed.chapters">
      <textarea class="textarea" rows="3" v-model="bible.outline.overall" placeholder="总大纲（主线 / 冲突 / 结局走向；也可按「第1章《标题》概要…」逐章粘贴，点上方按钮自动拆分）"></textarea>
      <div v-for="(ch, i) in bible.outline.chapters" :key="i" class="row" style="margin-top: 10px; align-items: flex-start">
        <input class="input" type="number" style="width: 70px" v-model.number="ch.chapter_no" title="章号" />
        <input class="input" style="width: 200px" v-model="ch.title" placeholder="章标题" />
        <textarea class="textarea" rows="2" style="flex: 1; min-width: 260px; width: auto" v-model="ch.summary" placeholder="本章剧情概要（冲突 + 钩子）"></textarea>
        <button class="btn ghost" @click="removeChapter(i)">删除</button>
      </div>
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
.section-toggle {
  display: inline-flex; align-items: center; gap: 7px; cursor: pointer; user-select: none;
  background: transparent; border: 0; padding: 0; font: inherit; color: inherit;
}
.section-toggle .chev {
  display: inline-grid; place-items: center; width: 20px; height: 20px; border-radius: 6px;
  font-size: 11px; color: var(--muted);
  background: rgba(148, 163, 204, 0.1); border: 1px solid var(--line-2);
  transition: transform 0.2s ease, background 0.2s, color 0.2s;
}
.section-toggle .chev.rotated { transform: rotate(-90deg); }
.section-toggle:hover .chev { background: rgba(124, 140, 255, 0.16); color: var(--ink); }
.section-toggle:hover strong { color: var(--indigo); }
.collapsed-summary { font-size: 12px; color: var(--faint); }
</style>
