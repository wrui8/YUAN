<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const sseStatus = ref<"connecting" | "connected" | "reconnecting">("connecting");
let es: EventSource | null = null;

const dock = ref<HTMLElement | null>(null);
const indicator = ref<HTMLElement | null>(null);

const mainTabs = [
  { path: "/bible", label: "框架", svg: "<svg viewBox='0 0 24 24'><path d='M12 3l9 5-9 5-9-5z'/><path d='M3 13l9 5 9-5'/></svg>" },
  { path: "/text", label: "文", svg: "<svg viewBox='0 0 24 24'><path d='M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z'/><path d='M8 7.5h8M8 11h6'/></svg>" },
  { path: "/audio", label: "声", svg: "<svg viewBox='0 0 24 24'><path d='M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2'/></svg>" },
  { path: "/image", label: "图", svg: "<svg viewBox='0 0 24 24'><rect x='3' y='4' width='18' height='16' rx='3'/><circle cx='9' cy='10' r='1.6'/><path d='M21 16l-5-5-8 8'/></svg>" },
  { path: "/result", label: "大结果", svg: "<svg viewBox='0 0 24 24'><rect x='3' y='5' width='18' height='14' rx='3'/><path d='M10 9.5v5l4.5-2.5z' fill='currentColor' stroke='none'/></svg>" },
  { path: "/pipeline", label: "一条龙", svg: "<svg viewBox='0 0 24 24'><path d='M13 3L5 13h6l-1 8 8-10h-6z'/></svg>" },
];
const utilTabs = [
  { path: "/runs", label: "轨迹", svg: "<svg viewBox='0 0 24 24'><path d='M3 12h4l2-6 4 12 2-6h6'/></svg>" },
  { path: "/costs", label: "费用", svg: "<svg viewBox='0 0 24 24'><circle cx='12' cy='12' r='8.5'/><path d='M12 7v10M9.5 9.6c.6-.9 1.5-1.3 2.5-1.3 1.6 0 2.6.9 2.6 2.1 0 2.8-5.2 1.3-5.2 4 0 1.2 1 2.1 2.6 2.1 1 0 1.9-.4 2.5-1.3'/></svg>" },
  { path: "/", label: "总览", svg: "<svg viewBox='0 0 24 24'><rect x='4' y='4' width='7' height='7' rx='1.5'/><rect x='13' y='4' width='7' height='7' rx='1.5'/><rect x='4' y='13' width='7' height='7' rx='1.5'/><rect x='13' y='13' width='7' height='7' rx='1.5'/></svg>" },
];

function moveIndicator() {
  const el = dock.value?.querySelector<HTMLElement>(".dock-btn.active");
  if (!el || !indicator.value) {
    if (indicator.value) indicator.value.style.opacity = "0";
    return;
  }
  indicator.value.style.opacity = "1";
  indicator.value.style.width = el.offsetWidth + "px";
  indicator.value.style.transform = `translateX(${el.offsetLeft}px)`;
}

watch(
  () => route.path,
  async () => {
    await nextTick();
    moveIndicator();
    window.scrollTo({ top: 0 });
  },
);

onMounted(async () => {
  es = new EventSource("/api/events");
  es.onopen = () => (sseStatus.value = "connected");
  es.onerror = () => (sseStatus.value = "reconnecting");
  window.addEventListener("resize", moveIndicator);
  await nextTick();
  moveIndicator();
});

onUnmounted(() => {
  es?.close();
  window.removeEventListener("resize", moveIndicator);
});
</script>

<template>
  <div class="aurora"></div>
  <div class="grid-bg"></div>

  <header class="topbar">
    <div class="logo">
      <div class="logo-mark">元</div>
      <div class="logo-text">YUAN<b>作</b></div>
      <span class="logo-ver">v2.0</span>
    </div>

    <div class="dock-wrap">
      <nav class="dock" ref="dock">
        <div class="dock-indicator" ref="indicator"></div>
        <RouterLink
          v-for="t in mainTabs"
          :key="t.path"
          :to="t.path"
          class="dock-btn"
          active-class="active"
        >
          <span class="ico" v-html="t.svg"></span>{{ t.label }}
        </RouterLink>
      </nav>
    </div>

    <div class="util-nav">
      <RouterLink
        v-for="t in utilTabs"
        :key="t.path"
        :to="t.path"
        class="util-btn"
        active-class="active"
        exact-active-class="active"
      >
        <span class="ico" v-html="t.svg"></span>{{ t.label }}
      </RouterLink>
      <div class="sse-badge" :class="{ off: sseStatus !== 'connected' }">
        <i></i>{{ sseStatus === "connected" ? "实时连接" : sseStatus === "reconnecting" ? "重连中" : "连接中" }}
      </div>
    </div>
  </header>

  <main class="main">
    <RouterView v-slot="{ Component }">
      <div class="page-wrap" :key="route.fullPath">
        <component :is="Component" />
      </div>
    </RouterView>
    <div class="footer-note">
      YUAN作 · AI 漫剧自动化生产流水线 ·
      <a href="/docs" target="_blank">API Docs</a>
    </div>
  </main>
</template>
