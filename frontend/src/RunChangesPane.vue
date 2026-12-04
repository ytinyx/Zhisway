<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { describeChange } from './changeDirectories'
import ChangeFileList from './ChangeFileList.vue'
import DiffView from './DiffView.vue'
import PaneResizeHandle from './PaneResizeHandle.vue'
import { usePaneSize } from './paneSizePreference'
import type { FileChange } from './protocol'

const props = defineProps<{
  changes: FileChange[]; incomplete: boolean; available: boolean
  rewindAvailable: boolean; rewindDisabledReason: string; rewindNotice: string
}>()
const emit = defineEmits<{ rewind: [event: MouseEvent] }>()
const listId = useId()
const { size: listPreference, save: saveListSize, reset: resetListSize } = usePaneSize('change-list-height')
const split = ref<HTMLDivElement>()
const listViewport = ref<HTMLDivElement>()
const splitHeight = ref(0)
const measuredListHeight = ref(0)
const maximumListHeight = computed(() => Math.max(0, splitHeight.value - 8 - 124))
const minimumListHeight = computed(() => Math.min(maximumListHeight.value, props.changes.length <= 2 ? 40 : 72))
const listHeight = computed(() => listPreference.value === undefined ? undefined
  : Math.max(minimumListHeight.value, Math.min(maximumListHeight.value, listPreference.value)))
const listStyle = computed(() => listHeight.value === undefined ? {
  minHeight: minimumListHeight.value + 'px',
  maxHeight: splitHeight.value ? Math.min(maximumListHeight.value, splitHeight.value * 0.52) + 'px' : '52%',
} : { height: listHeight.value + 'px' })

watch([split, listViewport], ([container, list], _, onCleanup) => {
  if (!container || !list) return
  const measure = () => {
    splitHeight.value = container.clientHeight
    measuredListHeight.value = list.clientHeight
  }
  measure()
  const observer = new ResizeObserver(measure)
  observer.observe(container)
  observer.observe(list)
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })

const selectedKey = ref('')
const selected = computed(() => props.changes.find(file => file.key === selectedKey.value) ?? props.changes[0])
const selectedRow = computed(() => selected.value && describeChange(selected.value))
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
    <header v-if="rewindAvailable" class="file-rewind-bar">
      <p v-if="rewindNotice" class="file-rewind-notice" role="status">{{ rewindNotice }}</p>
      <button type="button" class="flat file-rewind-trigger" aria-haspopup="dialog"
              :disabled="!!rewindDisabledReason" :title="rewindDisabledReason || undefined"
              @click="emit('rewind', $event)">回退文件</button>
    </header>
    <div v-if="incomplete" class="notice review-note">本轮可能包含未记录的文件变更。</div>
    <div v-if="!available || !selected" class="review-placeholder">
      <p v-if="!available" class="why">出于保留期限或服务重启，本轮运行快照不可用。可从对话查看已保存的工具回执。</p>
      <p v-else class="why">本轮暂无已确认的文件变更。</p>
    </div>
    <div v-else-if="selectedRow" ref="split" class="change-split">
      <div :id="listId" ref="listViewport" class="change-viewport" :style="listStyle">
        <ChangeFileList :changes="changes" :selected-key="selected.key" @select="selectedKey = $event" />
      </div>
      <PaneResizeHandle label="调整变更文件列表高度" orientation="horizontal" :controls="listId"
                        :value="listHeight ?? measuredListHeight" :min="minimumListHeight" :max="maximumListHeight"
                        @resize="listPreference = $event" @commit="saveListSize" @reset="resetListSize" />
      <div class="selected-diff">
        <header class="review-file selected-file">
          <h2 :title="selected.path"><span v-if="selectedRow.parent" class="selected-parent">{{ selectedRow.parent }}/</span>{{ selectedRow.name }}</h2>
          <span v-if="selected.added || selected.removed" class="line-counts change-counts">
            <i v-if="selected.added" class="added">+{{ selected.added }}</i>
            <i v-if="selected.removed" class="removed">−{{ selected.removed }}</i>
          </span>
        </header>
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
      </div>
    </div>
    <footer class="review-footer scope-hint">统计本轮内置文件工具的已确认提交。Shell 和钩子造成的改动需单独核对。</footer>
  </div>
</template>

<style scoped>
.file-rewind-bar { display: flex; flex: none; align-items: center; gap: 8px; padding: 6px 12px; border-bottom: 1px solid #343943; }
.file-rewind-trigger { margin-left: auto; white-space: nowrap; font-size: 12px; }
.file-rewind-notice { margin: 0; color: #adcfbf; font-size: 12px; }
</style>
