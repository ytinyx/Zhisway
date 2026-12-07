<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Icon from './Icon.vue'
import ToolReceipt from './ToolReceipt.vue'
import type { ProcessItem } from './timeline'

const props = defineProps<{ item: ProcessItem; activeApprovalId?: string }>()
const emit = defineEmits<{ locate: []; review: [approvalId: string, event: MouseEvent] }>()
const panel = ref<HTMLElement>()
const elapsed = ref<number>()

watch([() => props.item.clock?.elapsedMs, () => props.item.clock?.clockRunning], ([elapsedMs, running], _, onCleanup) => {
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
const statusLabels = { streaming: '接收中', received: '已接收', interrupted: '已中断' } as const
const stepCount = computed(() => props.item.steps.reduce((count, step) =>
  count + (step.type === 'read-group' ? step.tools.length : 1), 0))
const activeApproval = computed(() => props.activeApprovalId && props.item.steps.some(
  step => step.type === 'tool' && step.approval?.id === props.activeApprovalId,
) ? props.activeApprovalId : undefined)

watch(activeApproval, approval => {
  if (approval && panel.value instanceof HTMLDetailsElement) panel.value.open = true
}, { flush: 'post' })

function preview(text: string) {
  return text.split(/\r?\n/).map(line => line.trim()).find(Boolean)
}
</script>

<template>
  <component :is="stepCount ? 'details' : 'div'" ref="panel" class="process-details"
             :open="stepCount ? true : undefined">
    <component :is="stepCount ? 'summary' : 'div'" class="process-heading">
      <template v-if="stepCount">
        <Icon class="process-chevron" name="right" />
        <span>处理过程</span><small class="process-meta">{{ stepCount }} 项</small>
      </template>
      <span v-if="item.clock?.status" class="process-meta" role="status">{{ item.clock.status }}</span>
      <time v-if="elapsed != null" class="round-timer" data-round-clock :data-elapsed-ms="elapsed"
            :datetime="`PT${elapsed / 1000}S`">
        <span v-if="!item.clock?.clockRunning">响应耗时</span>{{ duration }}
      </time>
    </component>
    <div v-if="stepCount" class="process-steps">
      <template v-for="step in item.steps" :key="step.key">
        <details v-if="step.type === 'reasoning'" class="thinking-details">
          <summary class="thinking-heading">
            <Icon name="bulb" />
            <span class="thinking-label">模型提供的推理内容</span>
            <span class="thinking-preview">{{ preview(step.text) }}</span>
            <small class="process-meta">{{ statusLabels[step.status] }}</small>
            <Icon class="process-chevron" name="right" />
          </summary>
          <div class="thinking-text">{{ step.text.trim() }}</div>
        </details>
        <details v-else-if="step.type === 'read-group'" class="read-group">
          <summary><Icon name="right" /><span>读取文件</span><small>{{ step.tools.length }} 次</small></summary>
          <ToolReceipt v-for="tool in step.tools" :key="tool.key" :item="tool" :can-locate="false" />
        </details>
        <ToolReceipt v-else :item="step" :can-locate="!!activeApproval && step.approval?.id === activeApproval"
                     @locate="emit('locate')" @review="step.approval && emit('review', step.approval.id, $event)" />
      </template>
    </div>
  </component>
</template>

<style scoped>
.process-details { min-width: 0; color: #a2a8b2; font-size: 12px; line-height: 1.6; }
.process-details summary { list-style: none; cursor: pointer; }
.process-details summary::-webkit-details-marker { display: none; }
.process-details summary:focus-visible { border-radius: 3px; outline-offset: 2px; }
.process-heading, .thinking-heading { display: flex; align-items: center; gap: 6px; min-width: 0; }
.process-heading { min-height: 28px; width: fit-content; max-width: 100%; flex-wrap: wrap; }
.process-heading svg, .thinking-heading svg { width: 14px; height: 14px; flex: 0 0 14px; }
.process-details[open] > .process-heading > .process-chevron,
.thinking-details[open] > .thinking-heading > .process-chevron { transform: rotate(90deg); }
.process-meta { color: #959da9; font-size: 11px; flex: none; white-space: nowrap; }
.round-timer { display: flex; gap: 6px; margin-left: 3px; color: #a1aab7; font-variant-numeric: tabular-nums; white-space: nowrap; }
.process-steps { min-width: 0; padding-left: 3px; }
.thinking-details { min-width: 0; }
.thinking-heading { min-height: 29px; }
.thinking-heading:hover, summary.process-heading:hover { color: #d2d6dc; }
.thinking-label { flex: none; }
.thinking-preview { flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #939dab; }
.thinking-preview:not(:empty)::before { content: '· '; }
.thinking-text { margin: 2px 0 7px 7px; padding: 3px 0 5px 15px; border-left: 1px solid #8993a344;
  color: #a8afb9; overflow-wrap: anywhere; white-space: pre-wrap; }
.process-steps > .tool, .process-steps > .read-group { margin: 0; }
</style>
