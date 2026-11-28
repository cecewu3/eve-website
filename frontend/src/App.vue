<script setup>
import { onMounted, ref } from "vue";
import { getMe, logout } from "./api.js";
import LabList from "./components/LabList.vue";
import LabView from "./components/LabView.vue";
import LoginView from "./components/LoginView.vue";

const view = ref("loading");
const me = ref(null);
const labId = ref("");
const bootError = ref("");

async function boot() {
  try {
    me.value = await getMe();
    view.value = "list";
  } catch (error) {
    bootError.value = error.status === 401 ? "" : error.message;
    view.value = "login";
  }
}

function onLogin(session) {
  me.value = session;
  bootError.value = "";
  view.value = "list";
}

function openLab(id) {
  labId.value = id;
  view.value = "lab";
}

function backToList() {
  labId.value = "";
  view.value = "list";
}

async function onLogout() {
  try {
    await logout();
  } catch {
    // 会话已经失效时，直接回到登录页。
  }
  me.value = null;
  labId.value = "";
  view.value = "login";
}

onMounted(boot);
</script>

<template>
  <LoginView v-if="view === 'login'" :initial-error="bootError" @success="onLogin" />
  <LabList v-else-if="view === 'list'" :me="me" @open="openLab" @logout="onLogout" />
  <LabView
    v-else-if="view === 'lab'"
    :key="labId"
    :lab-id="labId"
    :me="me"
    @back="backToList"
    @logout="onLogout"
    @expired="onLogout"
  />
  <main v-else class="boot">正在确认登录状态</main>
</template>
