<script setup>
import { computed, onMounted, ref } from "vue";
import { getLabs } from "../api.js";

const props = defineProps({
  me: { type: Object, required: true },
});
const emit = defineEmits(["open", "logout"]);

const labs = ref([]);
const error = ref("");
const loading = ref(true);
const selectedDir = ref("");

function directoryOf(lab) {
  const folder = (lab.folder || "").split("/")[0];
  return folder || "未分类";
}

const directories = computed(() => {
  const groups = new Map();
  for (const lab of labs.value) {
    const name = directoryOf(lab);
    const current = groups.get(name) || { name, count: 0, running: 0 };
    current.count += 1;
    current.running += lab.running_count || 0;
    groups.set(name, current);
  }
  return [...groups.values()];
});

const projects = computed(() => labs.value.filter((lab) => directoryOf(lab) === selectedDir.value));

function chooseDirectory(name) {
  selectedDir.value = selectedDir.value === name ? "" : name;
}

onMounted(async () => {
  try {
    const data = await getLabs();
    labs.value = data.labs;
  } catch (err) {
    error.value = err.message || "无法读取实验列表";
  } finally {
    loading.value = false;
  }
});
</script>

<template>
  <main class="page">
    <header class="topbar">
      <div>
        <p class="eyebrow">实验列表</p>
        <h1>选择目录 / 项目</h1>
      </div>
      <div class="topbar-actions">
        <span v-if="props.me.mock" class="pill">演示数据</span>
        <span class="who">{{ props.me.username }}<template v-if="props.me.is_admin"> · 管理员</template></span>
        <button type="button" @click="emit('logout')">退出</button>
      </div>
    </header>

    <p v-if="loading" class="muted">正在读取实验</p>
    <p v-else-if="error" class="form-error">{{ error }}</p>
    <p v-else-if="!labs.length" class="muted">没有已授权的实验。</p>
    <template v-else>
      <section class="path-picker">
        <div class="path-row">
          <span class="path-label">目录</span>
          <button
            v-for="dir in directories"
            :key="dir.name"
            type="button"
            class="path-choice"
            :class="{ active: selectedDir === dir.name }"
            @click="chooseDirectory(dir.name)"
          >
            {{ dir.name }}
            <span>{{ dir.count }} 个项目</span>
          </button>
        </div>
        <div class="path-row">
          <span class="path-label">项目</span>
          <span v-if="!selectedDir" class="muted">先选择一个目录</span>
          <span v-else-if="!projects.length" class="muted">这个目录里没有项目</span>
          <span v-else class="muted">{{ selectedDir }} 下有 {{ projects.length }} 个项目，点击卡片进入</span>
        </div>
      </section>

      <section v-if="selectedDir" class="lab-grid">
        <button
          v-for="lab in projects"
          :key="lab.id"
          class="lab-card"
          type="button"
          :disabled="!lab.available"
          @click="emit('open', lab.id)"
        >
          <div class="card-head">
            <h2>{{ lab.title }}</h2>
            <span class="pill" :class="lab.available ? 'ok' : 'down'">{{ lab.available ? "可打开" : "不可用" }}</span>
          </div>
          <p class="path">{{ selectedDir }} / {{ lab.title }}</p>
          <p v-if="lab.description" class="desc">{{ lab.description }}</p>
          <p class="meta">
            <template v-if="lab.available">{{ lab.node_count }} 台设备 · {{ lab.running_count }} 台运行中</template>
            <template v-else>实验平台上没有这个实验，不能打开控制台</template>
          </p>
        </button>
      </section>
    </template>
  </main>
</template>
