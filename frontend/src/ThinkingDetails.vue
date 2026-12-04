<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { ThinkingItem } from './timeline'

const props = defineProps<{ item: ThinkingItem }>()
const elapsed = ref<number>()

watch([() => props.item.elapsedMs, () => props.item.clockRunning], ([elapsedMs, running], _, onCleanup) => {
  if (elapsedMs == null || !running) {
    elapsed.value = elapsedMs
    return
  }
  const sampledElapsed = Math.max(elapsedMs, elapsed.value ?? 0)
  const sampledAt = performance.now()
  elapsed.value = sampledElapsed
  const interval = window.setInterval(() => {
    elapsed.value = Math.floor(sampledElapsed + performance.now() - sampledAt)
  }, 100)
  onCleanup(() => window.clearInterval(interval))
}, { immediate: true })

const duration = computed(() => {
  const seconds = Math.floor((elapsed.value ?? 0) / 100) / 10
  const minutes = Math.floor(seconds / 60)
  return `${minutes ? minutes + ' 分 ' : ''}${(seconds % 60).toFixed(1)} 秒`
})
</script>

<template>
  <div class="thinking-strip">
    <details v-if="item.text" class="thinking-details">
      <summary class="thinking-heading"><Icon name="right" />处理过程</summary>
      <div class="thinking-body">
        <p class="thinking-label">模型提供的推理内容</p>
        <div class="thinking-text">{{ item.text }}</div>
      </div>
    </details>
    <div v-if="item.status || elapsed != null" class="thinking-progress">
      <span v-if="item.status" class="thinking-status" role="status">{{ item.status }}</span>
      <time v-if="elapsed != null" class="round-timer" data-round-clock :data-elapsed-ms="elapsed"
            :datetime="`PT${elapsed / 1000}S`">
        <span v-if="!item.clockRunning">响应耗时</span>{{ duration }}
      </time>
    </div>
  </div>
</template>

<style scoped>
.thinking-strip {
  display: flex; flex-wrap: wrap; align-items: flex-start; gap: 0 12px;
  min-width: 0; margin-bottom: 12px; color: #969ca5; font-size: 12px; line-height: 1.6;
}
.thinking-strip:has(.thinking-details) {
  display: grid; grid-template-columns: minmax(0, max-content) minmax(0, max-content);
  align-items: start; justify-content: start;
}
.thinking-details { min-width: 0; max-width: 100%; }
.thinking-heading, .thinking-status { display: flex; align-items: center; min-height: 28px; }
.thinking-progress, .round-timer { display: flex; align-items: center; gap: 7px; min-height: 28px; }
.thinking-progress { flex-wrap: wrap; gap: 0 9px; }
.round-timer { color: #a1aab7; font-variant-numeric: tabular-nums; white-space: nowrap; }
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
