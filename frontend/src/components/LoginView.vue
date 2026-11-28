<script setup>
import { ref } from "vue";
import { login } from "../api.js";

defineProps({
  initialError: { type: String, default: "" },
});
const emit = defineEmits(["success"]);

const username = ref("");
const password = ref("");
const error = ref("");
const pending = ref(false);

async function submit() {
  error.value = "";
  pending.value = true;
  try {
    const session = await login(username.value.trim(), password.value);
    emit("success", session);
  } catch (err) {
    error.value = err.message || "登录失败";
  } finally {
    pending.value = false;
  }
}
</script>

<template>
  <main class="login-screen">
    <section class="login-copy">
      <p class="eyebrow">EVE-NG</p>
      <h1>实验访客</h1>
      <p class="lead">查看已授权的实验拓扑，并在浏览器里打开设备控制台。不能进入 EVE-NG 管理界面，也不能改实验。</p>
      <ul>
        <li>只显示分配给你的实验</li>
        <li>拓扑位置和运行状态会自动刷新</li>
        <li>同一台设备同时只能有一个控制台</li>
      </ul>
    </section>
    <form class="login-card" @submit.prevent="submit">
      <h2>登录</h2>
      <label>
        用户名
        <input v-model="username" name="username" autocomplete="username" required />
      </label>
      <label>
        密码
        <input v-model="password" name="password" type="password" autocomplete="current-password" required />
      </label>
      <p v-if="error || initialError" class="form-error">{{ error || initialError }}</p>
      <button class="primary" type="submit" :disabled="pending">{{ pending ? "正在登录" : "进入" }}</button>
    </form>
  </main>
</template>
