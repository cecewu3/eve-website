<script setup>
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import Guacamole from "guacamole-common-js";
import { nextTick, onUnmounted, ref, watch } from "vue";

const props = defineProps({
  labId: { type: String, required: true },
});
const emit = defineEmits(["notify"]);

const tabs = ref([]);
const active = ref("");
const hosts = new Map();

function setHost(id, element) {
  if (element) {
    hosts.set(id, element);
  } else {
    hosts.delete(id);
  }
}

function latin1Decode(buffer) {
  const bytes = new Uint8Array(buffer);
  let text = "";
  const size = 0x8000;
  for (let index = 0; index < bytes.length; index += size) {
    text += String.fromCharCode(...bytes.subarray(index, index + size));
  }
  return text;
}

function latin1Encode(text) {
  const bytes = new Uint8Array(text.length);
  for (let index = 0; index < text.length; index += 1) {
    bytes[index] = text.charCodeAt(index) & 0xff;
  }
  return bytes;
}

function sendResize(tab) {
  if (!tab?.term || !tab.ws || tab.ws.readyState !== WebSocket.OPEN) {
    return;
  }
  tab.ws.send(JSON.stringify({ type: "resize", cols: tab.term.cols, rows: tab.term.rows }));
}

function closeTab(id) {
  const tab = tabs.value.find((item) => item.id === id);
  if (!tab) {
    return;
  }
  tab.closing = true;
  tab.ro?.disconnect();
  tab.client?.disconnect();
  if (tab.ws && tab.ws.readyState <= WebSocket.OPEN) {
    tab.ws.close();
  }
  tab.term?.dispose();
  tabs.value = tabs.value.filter((item) => item.id !== id);
  if (active.value === id) {
    active.value = tabs.value.at(-1)?.id || "";
  }
}

function closeAll() {
  for (const tab of [...tabs.value]) {
    closeTab(tab.id);
  }
}

async function openRemote(node) {
  const existing = tabs.value.find((tab) => tab.nodeId === node.id);
  if (existing && !existing.closing) {
    active.value = existing.id;
    return;
  }
  if (existing) {
    closeTab(existing.id);
  }
  const tab = {
    id: `${node.id}-${Date.now()}`,
    nodeId: node.id,
    name: node.name,
    remote: true,
    client: null,
    ro: null,
    closing: false,
  };
  tabs.value.push(tab);
  active.value = tab.id;
  await nextTick();
  const host = hosts.get(tab.id);
  if (!host) {
    return;
  }
  const tunnel = new Guacamole.WebSocketTunnel(
    `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/rdp/${props.labId}/${node.id}`,
  );
  const client = new Guacamole.Client(tunnel);
  tab.client = client;
  const display = client.getDisplay().getElement();
  display.tabIndex = 0;
  host.appendChild(display);
  const mouse = new Guacamole.Mouse(display);
  mouse.onEach(["mousedown", "mousemove", "mouseup"], (event) => {
    client.sendMouseState(event.state, true);
  });
  const keyboard = new Guacamole.Keyboard(display);
  keyboard.onkeydown = (keysym) => {
    client.sendKeyEvent(1, keysym);
    return false;
  };
  keyboard.onkeyup = (keysym) => {
    client.sendKeyEvent(0, keysym);
  };
  client.onerror = (status) => {
    emit("notify", status?.message || "远程桌面连接失败");
  };
  tunnel.onerror = () => {
    if (!tab.closing) {
      emit("notify", "远程桌面连接失败");
    }
  };
  const remoteDisplay = client.getDisplay();
  const fitRemote = () => {
    if (active.value !== tab.id || tab.closing) {
      return;
    }
    const width = remoteDisplay.getWidth();
    const height = remoteDisplay.getHeight();
    if (!width || !height) {
      return;
    }
    const scale = Math.min(host.clientWidth / width, host.clientHeight / height);
    remoteDisplay.scale(Math.max(scale, 0.1));
  };
  remoteDisplay.onresize = fitRemote;
  client.connect("");
  client.onstatechange = (state) => {
    if (state === 3) {
      display.focus();
      fitRemote();
    }
  };
  const observer = new ResizeObserver(fitRemote);
  observer.observe(host);
  tab.ro = observer;
}

async function openNode(node) {
  if (node.access === "rdp" || node.access === "vnc") {
    await openRemote(node);
    return;
  }
  const existing = tabs.value.find((tab) => tab.nodeId === node.id);
  if (existing && existing.ws?.readyState === WebSocket.OPEN) {
    active.value = existing.id;
    return;
  }
  if (existing) {
    closeTab(existing.id);
  }

  const tab = {
    id: `${node.id}-${Date.now()}`,
    nodeId: node.id,
    name: node.name,
    term: null,
    fit: null,
    ws: null,
    ro: null,
    closing: false,
  };
  tabs.value.push(tab);
  active.value = tab.id;
  await nextTick();

  const host = hosts.get(tab.id);
  const term = new Terminal({
    cursorBlink: true,
    fontFamily: 'ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace',
    fontSize: 14,
    scrollback: 3000,
    convertEol: true,
    theme: {
      background: "#0c1016",
      foreground: "#d7e0ea",
      cursor: "#e6a23c",
      selectionBackground: "#3d4d63",
    },
  });
  const fit = new FitAddon();
  term.loadAddon(fit);
  term.open(host);
  fit.fit();
  tab.term = term;
  tab.fit = fit;

  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${location.host}/api/console/${props.labId}/${node.id}`);
  socket.binaryType = "arraybuffer";
  tab.ws = socket;
  let reported = false;

  term.onData((data) => {
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(latin1Encode(data));
    }
  });
  socket.addEventListener("open", () => sendResize(tab));
  socket.addEventListener("message", (event) => {
    if (typeof event.data === "string") {
      try {
        const message = JSON.parse(event.data);
        if (message.type === "error") {
          reported = true;
          emit("notify", message.message || "控制台连接失败");
          closeTab(tab.id);
          return;
        }
      } catch {
        term.write(event.data);
      }
      return;
    }
    term.write(latin1Decode(event.data));
  });
  socket.addEventListener("error", () => {
    if (!reported) {
      reported = true;
      emit("notify", "控制台连接失败");
    }
  });
  socket.addEventListener("close", () => {
    if (!tab.closing && tabs.value.includes(tab)) {
      term.write("\r\n\r\n[连接已关闭]\r\n");
    }
  });

  const observer = new ResizeObserver(() => {
    if (active.value !== tab.id) {
      return;
    }
    fit.fit();
    sendResize(tab);
  });
  observer.observe(host);
  tab.ro = observer;
  sendResize(tab);
}

watch(active, async () => {
  await nextTick();
  const tab = tabs.value.find((item) => item.id === active.value);
  if (!tab?.fit) {
    return;
  }
  tab.fit.fit();
  sendResize(tab);
});

onUnmounted(closeAll);
defineExpose({ openNode, closeAll });
</script>

<template>
  <section class="terminal-pane">
    <div class="pane-head">
      <h2>控制台</h2>
      <div v-if="tabs.length" class="tabs">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          type="button"
          class="tab"
          :class="{ active: tab.id === active }"
          @click="active = tab.id"
        >
          {{ tab.name }}
          <span class="tab-x" @click.stop="closeTab(tab.id)">关闭</span>
        </button>
      </div>
    </div>
    <div class="term-stage">
      <p v-if="!tabs.length" class="term-empty">点击运行中的网络设备打开终端。Windows 节点会打开远程桌面，账号在桌面里输入。</p>
      <div
        v-for="tab in tabs"
        :key="tab.id"
        v-show="tab.id === active"
        :ref="(element) => setHost(tab.id, element)"
        class="term-host"
        :class="{ remote: tab.remote }"
      />
    </div>
  </section>
</template>
