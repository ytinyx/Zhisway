<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import DiffView from './DiffView.vue'
import Icon from './Icon.vue'
import type { FileChange } from './protocol'

const props = defineProps<{ changes: FileChange[]; incomplete: boolean; available: boolean }>()
const selectedKey = ref('')
const selected = computed(() => props.changes.find(file => file.key === selectedKey.value) ?? props.changes[0])
watch(selected, file => { selectedKey.value = file?.key ?? '' }, { immediate: true })
const rows = computed(() => {
  let followsContext = true
  return (selected.value?.rows ?? []).map(line => {
    const startsChange = line.kind !== 'context' && followsContext
    followsContext = line.kind === 'context'
    return {
      kind: line.kind,
      oldLine: line.old_line ?? (line.kind === 'remove' ? line.line : null),
      newLine: line.new_line ?? (line.kind === 'add' ? line.line : null),
      text: line.text,
      ending: line.ending,
      startsChange,
    }
  })
})
const labels: Record<string, string> = {
  discontinuous: '存在外部修改，无法合并',
  unavailable: '差异预览不可用',
  redacted: '内容已脱敏',
}
</script>

<template>
  <div class="review-body run-changes">
    <div v-if="incomplete" class="notice review-note">本轮可能包含未记录的文件变更。</div>
    <div v-if="!available || !selected" class="review-placeholder">
      <p v-if="!available" class="why">出于保留期限或服务重启，本轮运行快照不可用。可从对话查看已保存的工具回执。</p>
      <p v-else class="why">本轮暂无已确认的文件变更。</p>
    </div>
    <template v-else>
      <div class="changed-files" role="group" aria-label="本轮已写入的文件">
        <button v-for="file in changes" :key="file.key" type="button" class="actual-file"
                :aria-pressed="selected.key === file.key" @click="selectedKey = file.key">
          <Icon name="doc" /><span class="changed-path" :title="file.path">{{ file.path }}</span>
          <small>{{ file.kind === 'added' ? '新增' : '修改' }}</small>
          <span v-if="file.added !== null || file.removed !== null" class="line-counts">
            <i v-if="file.added !== null" class="added">+{{ file.added }}</i>
            <i v-if="file.removed !== null" class="removed">−{{ file.removed }}</i>
          </span>
        </button>
      </div>
      <header class="review-file selected-file"><h2 :title="selected.path">{{ selected.path }}</h2></header>
      <p v-if="selected.truncated" class="notice review-note">差异预览已截断。</p>
      <DiffView v-if="selected.preview === 'ready' && rows.length" :key="selected.key" :rows="rows" :label="selected.path + ' 的实际差异'" />
      <div v-else class="review-placeholder">
        <p v-if="selected.preview !== 'ready'" class="why">{{ labels[selected.preview] }}</p>
        <p v-else class="why">文件已写入，暂无可展示的差异行。</p>
        <ol v-if="selected.commits" class="confirmed-steps">
          <li v-for="(step, index) in selected.commits" :key="step.call_id + '-' + index">
            已确认提交 {{ index + 1 }} · {{ step.before_size ?? '无文件' }} → {{ step.after_size ?? 0 }} B
          </li>
        </ol>
      </div>
    </template>
    <footer class="review-footer scope-hint">统计本轮内置文件工具的已确认提交。Shell 和钩子造成的改动需单独核对。</footer>
  </div>
</template>
