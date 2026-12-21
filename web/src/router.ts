import { createRouter, createWebHashHistory } from "vue-router";
import Overview from "./views/Overview.vue";
import BibleView from "./views/Bible.vue";
import TextView from "./views/Text.vue";
import AudioView from "./views/Audio.vue";
import ImageView from "./views/Image.vue";
import ResultView from "./views/Result.vue";
import PipelineView from "./views/Pipeline.vue";
import Runs from "./views/Runs.vue";
import Costs from "./views/Costs.vue";

export default createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", component: Overview },
    { path: "/bible", component: BibleView },
    { path: "/text", component: TextView },
    { path: "/audio", component: AudioView },
    { path: "/image", component: ImageView },
    { path: "/result", component: ResultView },
    { path: "/pipeline", component: PipelineView },
    { path: "/runs", component: Runs },
    { path: "/costs", component: Costs },
  ],
});
