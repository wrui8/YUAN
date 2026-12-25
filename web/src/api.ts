export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new Error("无法连接服务，请确认服务已启动后重试");
  }
  if (!res.ok) {
    const raw = await res.text().catch(() => "");
    let detail = "";
    try {
      const data = JSON.parse(raw);
      const d = data?.detail;
      if (typeof d === "string") detail = d;
      else if (Array.isArray(d)) detail = d.map((x: any) => x?.msg || JSON.stringify(x)).join("；");
      else if (d != null) detail = JSON.stringify(d);
    } catch {
      detail = raw;
    }
    if (!detail) detail = `请求失败（HTTP ${res.status}）`;
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const put = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "PUT", body: body === undefined ? undefined : JSON.stringify(body) });

export function stageTagType(status: string): string {
  if (status === "DONE" || status === "TEXT_DONE") return "green";
  if (status === "FAILED_MANUAL" || status === "FAILED" || status === "PARTIAL_FAILED") return "red";
  if (status === "RETRYING" || status === "PAUSED") return "orange";
  if (status.includes("RUNNING") || status === "COMPOSITING") return "blue";
  return "gray";
}

export function engineLabel(engine: string | null | undefined): string {
  if (engine === "local") return "本地";
  if (engine === "external") return "外部";
  if (engine === "fake") return "测试";
  return "未知";
}

export function sourceText(a: any): string {
  const label = a.engine_label || engineLabel(a.engine);
  return `${label}·${a.model || a.provider || "-"}`;
}

export function sourceTagType(a: any): string {
  if (a.engine === "local") return "green";
  if (a.engine === "external") return "blue";
  if (a.engine === "fake") return "gray";
  return "orange";
}

export function assetOf(row: any, kind: string): any {
  return (row.assets || []).find((a: any) => a.kind === kind && a.variant === "main");
}

export function mediaUrl(filePath: string): string {
  return "/media/" + filePath;
}

/* ---------------------------------------------------------------- 提示 / 弹窗 */

export type ToastType = "ok" | "err" | "warn" | "info";

/** 把 Error / HTTP 错误体 / 字符串归一成一句能看懂的中文提示。 */
export function errText(e: unknown): string {
  if (e == null) return "操作失败，请重试";
  let s = typeof e === "string" ? e : e instanceof Error ? e.message : String(e);
  s = s.replace(/^Error:\s*/i, "").trim();
  try {
    const d = JSON.parse(s);
    if (d && typeof d === "object" && "detail" in d) s = String((d as any).detail ?? "");
  } catch {
    /* 非 JSON */
  }
  s = s.replace(/^\d{3}\s+/, "").trim();
  return s || "操作失败，请重试";
}

let toastStack: HTMLElement | null = null;

function ensureToastStack(): HTMLElement {
  if (toastStack && document.body.contains(toastStack)) return toastStack;
  const el = document.createElement("div");
  el.className = "toast-stack";
  el.setAttribute("aria-live", "polite");
  el.setAttribute("role", "status");
  document.body.appendChild(el);
  toastStack = el;
  return el;
}

const TOAST_ICONS: Record<ToastType, string> = { ok: "✓", err: "✕", warn: "!", info: "i" };

/** 统一提示：堆叠不重叠、带图标、可点 × 关闭，错误自动友好化。 */
export function toast(message: unknown, type: ToastType = "ok", duration?: number) {
  const msg = type === "err" ? errText(message) : typeof message === "string" ? message : String(message ?? "");
  if (!msg) return;
  const stack = ensureToastStack();
  // 同一文案重复触发时先移除旧条，避免刷屏
  Array.from(stack.querySelectorAll<HTMLElement>(".toast-item"))
    .filter((n) => n.dataset.msg === msg)
    .forEach((n) => n.remove());
  const el = document.createElement("div");
  el.className = `toast-item ${type}`;
  el.dataset.msg = msg;
  const icon = document.createElement("span");
  icon.className = "toast-ico";
  icon.textContent = TOAST_ICONS[type] || "✓";
  const text = document.createElement("span");
  text.className = "toast-text";
  text.textContent = msg;
  const close = document.createElement("button");
  close.className = "toast-close";
  close.type = "button";
  close.textContent = "×";
  close.setAttribute("aria-label", "关闭提示");
  el.append(icon, text, close);
  const ttl = duration ?? (type === "err" ? 6500 : type === "warn" ? 4500 : 3200);
  let timer = window.setTimeout(dismiss, ttl);
  function dismiss() {
    window.clearTimeout(timer);
    el.classList.remove("show");
    window.setTimeout(() => el.remove(), 220);
  }
  close.onclick = dismiss;
  el.onmouseenter = () => window.clearTimeout(timer);
  el.onmouseleave = () => {
    timer = window.setTimeout(dismiss, ttl);
  };
  stack.appendChild(el);
  while (stack.children.length > 4) stack.firstElementChild?.remove();
  requestAnimationFrame(() => el.classList.add("show"));
}

function openModal(
  build: (card: HTMLElement, close: (v: any) => void) => void,
  onClose: (v: any) => void,
) {
  const overlay = document.createElement("div");
  overlay.className = "modal-mask";
  const card = document.createElement("div");
  card.className = "modal-card";
  card.setAttribute("role", "dialog");
  card.setAttribute("aria-modal", "true");
  overlay.appendChild(card);
  document.body.appendChild(overlay);
  let done = false;
  const close = (v: any) => {
    if (done) return;
    done = true;
    document.removeEventListener("keydown", onKey);
    overlay.classList.remove("show");
    window.setTimeout(() => overlay.remove(), 180);
    onClose(v);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") close(null);
  };
  document.addEventListener("keydown", onKey);
  overlay.addEventListener("mousedown", (e) => {
    if (e.target === overlay) close(null);
  });
  build(card, close);
  requestAnimationFrame(() => overlay.classList.add("show"));
}

/** 自定义确认弹窗（替代浏览器 window.confirm）。 */
export function confirmDialog(opts: {
  title: string;
  message?: string;
  okText?: string;
  cancelText?: string;
  danger?: boolean;
}): Promise<boolean> {
  return new Promise((resolve) => {
    openModal(
      (card, close) => {
        card.innerHTML = `<div class="modal-title"></div><div class="modal-body"></div><div class="modal-actions"></div>`;
        card.querySelector(".modal-title")!.textContent = opts.title;
        const body = card.querySelector(".modal-body") as HTMLElement;
        if (opts.message) body.textContent = opts.message;
        else body.style.display = "none";
        const actions = card.querySelector(".modal-actions") as HTMLElement;
        const cancel = document.createElement("button");
        cancel.className = "btn small";
        cancel.textContent = opts.cancelText || "取消";
        const ok = document.createElement("button");
        ok.className = `btn small ${opts.danger ? "danger" : "primary"}`;
        ok.textContent = opts.okText || "确定";
        cancel.onclick = () => close(false);
        ok.onclick = () => close(true);
        actions.append(cancel, ok);
        window.setTimeout(() => ok.focus(), 40);
      },
      (v) => resolve(v === true),
    );
  });
}

/** 自定义输入弹窗（替代浏览器 window.prompt）。 */
export function promptDialog(title: string, message = "", placeholder = ""): Promise<string | null> {
  return new Promise((resolve) => {
    openModal(
      (card, close) => {
        card.innerHTML = `<div class="modal-title"></div><div class="modal-body"></div><textarea class="textarea modal-input"></textarea><div class="modal-actions"></div>`;
        card.querySelector(".modal-title")!.textContent = title;
        const body = card.querySelector(".modal-body") as HTMLElement;
        if (message) body.textContent = message;
        else body.style.display = "none";
        const ta = card.querySelector(".modal-input") as HTMLTextAreaElement;
        ta.rows = 6;
        ta.placeholder = placeholder;
        const actions = card.querySelector(".modal-actions") as HTMLElement;
        const cancel = document.createElement("button");
        cancel.className = "btn small";
        cancel.textContent = "取消";
        const ok = document.createElement("button");
        ok.className = "btn small primary";
        ok.textContent = "确定";
        const submit = () => {
          const v = ta.value;
          if (!v.trim()) {
            ta.focus();
            return;
          }
          close(v);
        };
        cancel.onclick = () => close(null);
        ok.onclick = submit;
        ta.addEventListener("keydown", (e) => {
          if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            submit();
          }
        });
        actions.append(cancel, ok);
        window.setTimeout(() => ta.focus(), 40);
      },
      (v) => resolve(typeof v === "string" ? v : null),
    );
  });
}
