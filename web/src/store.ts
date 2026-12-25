import { reactive } from "vue";

export interface BatchProgress {
  job_id: string;
  kind: string;
  status: string;
  total: number;
  done: number;
  failed: number;
  skipped: number;
  current_ep: number | null;
  message?: string;
}

export interface TaskProgress {
  task_id: string;
  status: string;
  stage: string;
  total: number;
  done: number;
  failed: number;
  percent: number | null;
}

export const store = reactive({
  currentEpisodeId: localStorage.getItem("av_ep") || "",
  refreshToken: 0,
  progress: {
    batch: null as BatchProgress | null,
    tasks: {} as Record<string, TaskProgress>,
  },
});

export function setEpisode(id: string) {
  store.currentEpisodeId = id;
  localStorage.setItem("av_ep", id);
}

export function bumpRefresh() {
  store.refreshToken += 1;
}

export function setBatchProgress(p: BatchProgress | null) {
  store.progress.batch = p;
}

export function setTaskProgress(taskId: string, p: TaskProgress | null) {
  if (p) store.progress.tasks[taskId] = p;
  else delete store.progress.tasks[taskId];
}
