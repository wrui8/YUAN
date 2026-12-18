import { reactive } from "vue";

export const store = reactive({
  currentEpisodeId: localStorage.getItem("av_ep") || "",
  refreshToken: 0,
});

export function setEpisode(id: string) {
  store.currentEpisodeId = id;
  localStorage.setItem("av_ep", id);
}

export function bumpRefresh() {
  store.refreshToken += 1;
}
