<script setup lang="ts">
import Icon from './Icon.vue'
import type { ThinkingItem } from './timeline'

defineProps<{ item: ThinkingItem }>()
</script>

<template>
  <div class="thinking-strip">
    <details v-if="item.text" class="thinking-details">
      <summary class="thinking-heading"><Icon name="right" />思考</summary>
      <div class="thinking-body">
        <p class="thinking-label">模型提供的推理内容</p>
        <div class="thinking-text">{{ item.text }}</div>
      </div>
    </details>
    <span v-if="item.status" class="thinking-status" role="status">{{ item.status }}</span>
  </div>
</template>

<style scoped>
.thinking-strip {
  display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0 12px;
  min-width: 0; margin-bottom: 12px; color: #969ca5; font-size: 12px; line-height: 1.6;
}
.thinking-details { min-width: 0; max-width: 100%; }
.thinking-details[open] { flex-basis: 100%; }
.thinking-heading, .thinking-status { display: flex; align-items: center; min-height: 28px; }
.thinking-heading { gap: 6px; width: fit-content; list-style: none; cursor: pointer; }
.thinking-heading::-webkit-details-marker { display: none; }
.thinking-heading:hover { color: #bdc2cb; }
.thinking-heading svg { width: 13px; height: 13px; }
.thinking-details[open] .thinking-heading svg { transform: rotate(90deg); }
.thinking-body {
  margin: 2px 0 9px 7px; padding: 3px 0 5px 15px;
  border-left: 1px solid #8993a333; color: #a8afb9; overflow-wrap: anywhere;
}
.thinking-label { margin: 0 0 4px; }
.thinking-text { white-space: pre-wrap; }
</style>
