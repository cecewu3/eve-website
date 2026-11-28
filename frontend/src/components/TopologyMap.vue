<script setup>
import { computed } from "vue";

const props = defineProps({
  nodes: { type: Array, default: () => [] },
  links: { type: Array, default: () => [] },
});
const emit = defineEmits(["select"]);

const frame = computed(() => {
  if (!props.nodes.length) {
    return { x: 0, y: 0, w: 800, h: 420 };
  }
  const xs = props.nodes.map((node) => node.left);
  const ys = props.nodes.map((node) => node.top);
  const x = Math.min(...xs) - 96;
  const y = Math.min(...ys) - 72;
  return {
    x,
    y,
    w: Math.max(Math.max(...xs) + 96 - x, 360),
    h: Math.max(Math.max(...ys) + 96 - y, 240),
  };
});

function portLabel(x1, y1, x2, y2, text) {
  if (!text) {
    return null;
  }
  const dx = x2 - x1;
  const dy = y2 - y1;
  const length = Math.hypot(dx, dy) || 1;
  const along = Math.min(78, length * 0.22);
  const side = 12;
  return {
    x: x1 + (dx / length) * along + (-dy / length) * side,
    y: y1 + (dy / length) * along + (dx / length) * side,
    text,
  };
}

const placedLinks = computed(() => {
  const byId = new Map(props.nodes.map((node) => [node.id, node]));
  return props.links.flatMap((link) => {
    const source = byId.get(link.source);
    const target = byId.get(link.target);
    if (!source || !target) {
      return [];
    }
    return [
      {
        key: `${link.source}-${link.target}-${link.source_label}-${link.target_label}`,
        x1: source.left,
        y1: source.top,
        x2: target.left,
        y2: target.top,
        sourcePort: portLabel(source.left, source.top, target.left, target.top, link.source_label),
        targetPort: portLabel(target.left, target.top, source.left, source.top, link.target_label),
      },
    ];
  });
});

function subtitle(node) {
  return node.role || node.template || "";
}
</script>

<template>
  <svg
    class="topology"
    :viewBox="`${frame.x} ${frame.y} ${frame.w} ${frame.h}`"
    role="img"
    aria-label="实验拓扑"
  >
    <defs>
      <pattern id="dot-grid" width="22" height="22" patternUnits="userSpaceOnUse">
        <circle cx="1" cy="1" r="1" class="grid-dot" />
      </pattern>
    </defs>
    <rect :x="frame.x" :y="frame.y" :width="frame.w" :height="frame.h" fill="url(#dot-grid)" />
    <g v-for="link in placedLinks" :key="link.key" class="link">
      <line :x1="link.x1" :y1="link.y1" :x2="link.x2" :y2="link.y2" />
      <text v-if="link.sourcePort" :x="link.sourcePort.x" :y="link.sourcePort.y">{{ link.sourcePort.text }}</text>
      <text v-if="link.targetPort" :x="link.targetPort.x" :y="link.targetPort.y">{{ link.targetPort.text }}</text>
    </g>
    <g
      v-for="node in nodes"
      :key="node.id"
      class="node"
      :class="node.running ? 'running' : 'stopped'"
      tabindex="0"
      role="button"
      :aria-label="`${node.name} ${node.running ? '运行中' : '未启动'}`"
      @click="emit('select', node)"
      @keydown.enter="emit('select', node)"
    >
      <template v-if="node.icon">
        <image :href="node.icon" :x="node.left - 24" :y="node.top - 28" width="48" height="48" />
        <circle :cx="node.left + 18" :cy="node.top - 22" r="4" class="status-dot" />
        <text :x="node.left" :y="node.top + 34" class="node-name">{{ node.name }}</text>
        <text v-if="subtitle(node)" :x="node.left" :y="node.top + 48" class="node-role">{{ subtitle(node) }}</text>
      </template>
      <template v-else>
        <rect :x="node.left - 54" :y="node.top - 28" width="108" height="56" rx="8" />
        <circle :cx="node.left - 38" :cy="node.top - 12" r="4" class="status-dot" />
        <text :x="node.left" :y="node.top - 2" class="node-name">{{ node.name }}</text>
        <text v-if="subtitle(node)" :x="node.left" :y="node.top + 16" class="node-role">{{ subtitle(node) }}</text>
      </template>
    </g>
  </svg>
</template>
