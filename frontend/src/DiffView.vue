<script setup lang="ts">
import { computed, ref } from 'vue'
import type { FileDiffRow } from './fileDiff'

const props = defineProps<{ rows: FileDiffRow[]; label: string }>()
const scroll = ref<HTMLDivElement>()
const rows = computed(() => {
  let previousOld = 0
  let previousNew = 0
  return props.rows.map(row => {
    const gap = (row.oldLine !== null && row.oldLine > previousOld + 1)
      || (row.newLine !== null && row.newLine > previousNew + 1)
    previousOld = row.oldLine ?? previousOld
    previousNew = row.newLine ?? previousNew
    return { row, gap }
  })
})
const points = computed(() => props.rows.filter(row => row.startsChange).length)

function nextChange() {
  const panel = scroll.value
  if (!panel) return
  const top = panel.getBoundingClientRect().top
  const anchors = [...panel.querySelectorAll<HTMLElement>('[data-change-start]')]
  const atEnd = panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 2
  const target = (atEnd ? undefined : anchors.find(row => row.getBoundingClientRect().top > top + 2)) ?? anchors[0]
  if (target) panel.scrollTop += target.getBoundingClientRect().top - top
}
</script>

<template>
  <div class="diff-view">
    <button v-if="points > 1" type="button" class="flat next-change" @click="nextChange">下一处 ↓</button>
    <div ref="scroll" tabindex="0" class="diff-scroll" :aria-label="label">
      <template v-for="({ row, gap }, index) in rows" :key="index">
        <div v-if="gap" class="diff-gap">⋯ <span>省略未变更的上下文</span></div>
        <div class="diff-row" :class="row.kind === 'context' ? 'context-line' : row.kind + '-line'" :data-change-start="row.startsChange ? '' : undefined">
          <span class="diff-number">{{ row.oldLine }}</span>
          <span class="diff-number">{{ row.newLine }}</span>
          <span class="diff-sign">{{ row.kind === 'add' ? '+' : row.kind === 'remove' ? '−' : '' }}</span>
          <code>{{ row.text }}<small v-if="row.kind !== 'context' && !row.ending" class="line-ending">无行尾换行</small></code>
        </div>
      </template>
    </div>
  </div>
</template>
