export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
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

export function toast(message: string, type: "ok" | "err" = "ok") {
  const el = document.createElement("div");
  el.className = "toast" + (type === "err" ? " err" : "");
  el.textContent = message;
  document.body.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 300);
  }, 2600);
}
