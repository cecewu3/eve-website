<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue";
import { getTopology } from "../api.js";
import TerminalPane from "./TerminalPane.vue";
import TopologyMap from "./TopologyMap.vue";

const props = defineProps({
  labId: { type: String, required: true },
  me: { type: Object, required: true },
});
const emit = defineEmits(["back", "logout", "expired"]);

const topology = ref(null);
const topoError = ref("");
const actionError = ref("");
const terms = ref(null);
let timer = 0;

const nodes = computed(() => topology.value?.nodes || []);
const links = computed(() => topology.value?.links || []);
const fetchedAt = computed(() => {
  if (!topology.value?.fetched_at) {
    return "—";
  }
  const date = new Date(topology.value.fetched_at);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleString("zh-CN", { hour12: false });
});

async function tick() {
  try {
    topology.value = await getTopology(props.labId);
    topoError.value = "";
  } catch (error) {
    topoError.value = error.message || "拓扑暂时不可用";
    if (error.status === 401) {
      emit("expired");
    }
  }
}

function selectNode(node) {
  actionError.value = "";
  if (topoError.value) {
    actionError.value = "拓扑暂时不可用，已停止打开控制台";
    return;
  }
  if (!node.running) {
    actionError.value = "设备未启动，请联系管理员";
    return;
  }
  terms.value?.openNode(node);
}

onMounted(async () => {
  await tick();
  const seconds = Number(props.me.topology_poll_seconds) || 4;
  timer = window.setInterval(tick, seconds * 1000);
});

onUnmounted(() => {
  window.clearInterval(timer);
  terms.value?.closeAll();
});
</script>

<template>
  <main class="page lab-page">
    <header class="topbar">
      <div>
        <p class="eyebrow">当前实验</p>
        <h1>{{ topology?.title || "实验" }}</h1>
      </div>
      <div class="topbar-actions">
        <span class="who">刷新于 {{ fetchedAt }}</span>
        <span v-if="me.mock" class="pill">演示数据</span>
        <span class="who">{{ me.username }}</span>
        <button type="button" @click="tick">刷新</button>
        <button type="button" @click="emit('back')">返回列表</button>
        <button type="button" @click="emit('logout')">退出</button>
      </div>
    </header>
    <p v-if="topoError" class="banner">{{ topoError }}</p>
    <p v-else-if="actionError" class="banner">{{ actionError }}</p>
    <div class="workspace">
      <section class="map-pane">
        <div class="pane-head">
          <h2>拓扑</h2>
          <div class="legend">
            <span><i class="dot run"></i>运行中</span>
            <span><i class="dot stop"></i>未启动</span>
          </div>
        </div>
        <TopologyMap :nodes="nodes" :links="links" @select="selectNode" />
      </section>
      <TerminalPane ref="terms" :lab-id="labId" @notify="actionError = $event" />
    </div>
  </main>
</template>
