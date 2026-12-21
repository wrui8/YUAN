<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const sseStatus = ref("connecting");
let es: EventSource | null = null;
let rafId = 0;
let dots: any[] = [];

const dock = ref<HTMLElement | null>(null);
const indicator = ref<HTMLElement | null>(null);
const spot = ref<HTMLElement | null>(null);
const stars = ref<HTMLCanvasElement | null>(null);

const icon = (d: string) =>
  `<svg viewBox="0 0 24 24"><path d="${d}"/></svg>`;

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
    window.scrollTo({ top: 0, behavior: "smooth" });
  },
);

// ---------- 星点粒子网络 ----------
function resizeStars() {
  const canvas = stars.value;
  if (!canvas) return;
  canvas.width = window.innerWidth;
  canvas.height = window.innerHeight;
}
function tickStars() {
  const canvas = stars.value;
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  for (const d of dots) {
    d.x += d.vx;
    d.y += d.vy;
    if (d.x < 0 || d.x > canvas.width) d.vx *= -1;
    if (d.y < 0 || d.y > canvas.height) d.vy *= -1;
    ctx.beginPath();
    ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(${d.hue},.55)`;
    ctx.fill();
  }
  for (let i = 0; i < dots.length; i++) {
    for (let j = i + 1; j < dots.length; j++) {
      const dx = dots[i].x - dots[j].x;
      const dy = dots[i].y - dots[j].y;
      const dist = Math.hypot(dx, dy);
      if (dist < 130) {
        ctx.beginPath();
        ctx.moveTo(dots[i].x, dots[i].y);
        ctx.lineTo(dots[j].x, dots[j].y);
        ctx.strokeStyle = `rgba(129,140,248,${(1 - dist / 130) * 0.16})`;
        ctx.lineWidth = 0.6;
        ctx.stroke();
      }
    }
  }
  rafId = requestAnimationFrame(tickStars);
}
function onMouseMove(e: MouseEvent) {
  if (!spot.value) return;
  spot.value.style.setProperty("--spot-x", e.clientX + "px");
  spot.value.style.setProperty("--spot-y", e.clientY + "px");
}

onMounted(async () => {
  es = new EventSource("/api/events");
  es.onopen = () => (sseStatus.value = "connected");
  es.onerror = () => (sseStatus.value = "reconnecting");

  resizeStars();
  const count = Math.min(80, Math.floor((window.innerWidth * window.innerHeight) / 22000));
  dots = Array.from({ length: count }, () => ({
    x: Math.random() * window.innerWidth,
    y: Math.random() * window.innerHeight,
    vx: (Math.random() - 0.5) * 0.22,
    vy: (Math.random() - 0.5) * 0.22,
    r: Math.random() * 1.4 + 0.5,
    hue: Math.random() > 0.5 ? "103,232,249" : "167,139,250",
  }));
  tickStars();
  window.addEventListener("resize", resizeStars);
  window.addEventListener("resize", moveIndicator);
  document.addEventListener("mousemove", onMouseMove);
  await nextTick();
  moveIndicator();
});

onUnmounted(() => {
  es?.close();
  cancelAnimationFrame(rafId);
  window.removeEventListener("resize", resizeStars);
  window.removeEventListener("resize", moveIndicator);
  document.removeEventListener("mousemove", onMouseMove);
});
</script>

<template>
  <div class="aurora"></div>
  <div class="grid-bg"></div>
  <canvas id="stars" ref="stars"></canvas>
  <div class="beams"><i></i><i></i><i></i><i></i></div>
  <div class="spot" ref="spot"></div>
  <div class="scanlines"></div>

  <header class="topbar">
    <div class="logo">
      <div class="logo-mark">元</div>
      <div class="logo-text">YUAN<b>作</b></div>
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
      <div class="sse-badge"><i></i>SSE</div>
    </div>
  </header>

  <div class="hud-strip">
    <span class="hud-item"><i></i> SYS ONLINE</span>
    <span class="hud-item">CORE <b>YUAN作 v2.0</b></span>
    <span class="hud-item">AGENTS <b>8</b></span>
    <span class="hud-item">DUAL ENGINE <b>LOCAL + CLOUD</b></span>
    <span class="hud-item">BUDGET GUARD <b>ACTIVE</b></span>
    <span class="hud-item ticker">// TEXT → TTS → IMAGE → VIDEO → COMPOSE // 章≠集 解耦架构 // SSE {{ sseStatus }}</span>
  </div>

  <main class="main">
    <RouterView v-slot="{ Component }">
      <div class="page-wrap" :key="route.fullPath">
        <component :is="Component" />
      </div>
    </RouterView>
    <div class="footer-note">
      YUAN作 · 本地运行 · <a href="/docs" target="_blank">API Docs</a>
    </div>
  </main>
</template>
