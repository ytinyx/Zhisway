<script setup lang="ts">
import { ref } from 'vue'

const props = withDefaults(defineProps<{
  label: string
  orientation: 'vertical' | 'horizontal'
  value: number
  min: number
  max: number
  controls?: string
  direction?: 1 | -1
  pointerScale?: number
}>(), { direction: 1, pointerScale: 1 })

const emit = defineEmits<{ resize: [size: number]; commit: []; reset: [] }>()
const drag = ref<{ pointerId: number; start: number; size: number } | null>(null)

function position(event: PointerEvent) {
  return props.orientation === 'vertical' ? event.clientX : event.clientY
}

function update(size: number) {
  const next = Math.round(Math.max(props.min, Math.min(props.max, size)))
  if (next !== props.value) emit('resize', next)
}

function start(event: PointerEvent) {
  if (event.button !== 0 || drag.value || props.min >= props.max) return
  const handle = event.currentTarget as HTMLElement
  handle.focus({ preventScroll: true })
  handle.setPointerCapture(event.pointerId)
  drag.value = { pointerId: event.pointerId, start: position(event), size: props.value }
}

function move(event: PointerEvent) {
  const current = drag.value
  if (current?.pointerId !== event.pointerId) return
  update(current.size + (position(event) - current.start) * props.direction * props.pointerScale)
}

function finish(event: PointerEvent) {
  if (drag.value?.pointerId !== event.pointerId) return
  drag.value = null
  const handle = event.currentTarget as HTMLElement
  if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId)
  emit('commit')
}

function keyboard(event: KeyboardEvent) {
  const forward = props.orientation === 'vertical' ? 'ArrowRight' : 'ArrowDown'
  const backward = props.orientation === 'vertical' ? 'ArrowLeft' : 'ArrowUp'
  const step = event.shiftKey ? 40 : 12
  if (event.key === forward || event.key === backward) {
    update(props.value + (event.key === forward ? step : -step) * props.direction)
  } else if (event.key === 'Home' || event.key === 'End') {
    update(event.key === 'Home' ? props.min : props.max)
  } else if (event.key === 'Enter') {
    emit('reset')
  } else {
    return
  }
  event.preventDefault()
  emit('commit')
}
</script>

<template>
  <div class="pane-resizer" :class="[orientation, { dragging: drag }]" role="separator"
       :tabindex="min < max ? 0 : -1" :aria-disabled="min >= max || undefined"
       :aria-label="label" :aria-orientation="orientation" :aria-controls="controls"
       :aria-valuemin="min" :aria-valuemax="max" :aria-valuenow="value"
       :aria-valuetext="value + ' 像素'" :title="label + '，双击恢复默认'"
       @pointerdown.prevent="start" @pointermove="move" @pointerup="finish"
       @pointercancel="finish" @lostpointercapture="finish"
       @dblclick.prevent="emit('reset')" @keydown="keyboard" />
</template>
