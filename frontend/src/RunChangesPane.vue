<script setup lang="ts">
import type { FileChange } from './protocol'

defineProps<{ changes: FileChange[]; incomplete: boolean; available: boolean }>()
const labels: Record<string, string> = {
  discontinuous: '存在外部修改，无法合并',
  unavailable: '差异预览不可用',
  redacted: '内容已脱敏',
}
</script>

<template>
  <div class="review-body run-changes">
    <p v-if="!available" class="why">出于保留期限或服务重启，本轮运行快照不可用。可从对话查看已保存的工具回执。</p>
    <p v-else-if="changes.length === 0" class="why">本轮暂无已确认的文件变更。</p>
    <p v-if="incomplete" class="notice coverage">本轮可能包含未记录的文件变更。</p>
    <details v-for="file in changes" :key="file.key" class="actual-file" :open="changes.length === 1 || undefined">
      <summary><span :title="file.path">{{ file.path }}</span><small>{{ file.kind === 'added' ? '新增' : '修改' }}</small>
        <small v-if="file.added !== null" class="added">+{{ file.added }}</small>
        <small v-if="file.removed !== null" class="removed">−{{ file.removed }}</small>
      </summary>
      <p v-if="file.preview !== 'ready'" class="why">{{ labels[file.preview] }}</p>
      <ol v-if="file.commits" class="confirmed-steps">
        <li v-for="(step, index) in file.commits" :key="step.call_id + '-' + index">
          已确认提交 {{ index + 1 }} · {{ step.before_size ?? '无文件' }} → {{ step.after_size ?? 0 }} B
        </li>
      </ol>
      <div v-if="file.preview === 'ready'" class="diff-scroll" tabindex="0" :aria-label="file.path + ' 的实际差异'">
        <pre v-for="line in file.rows" :key="line.kind + '-' + line.line"
             :class="line.kind === 'add' ? 'add-line' : 'remove-line'"><span class="diff-number">{{ line.line }}</span> {{ line.kind === 'add' ? '+' : '−' }}  {{ line.text }}<small v-if="!line.ending">  无行尾换行</small></pre>
      </div>
      <p v-if="file.truncated" class="notice">差异预览已截断。</p>
    </details>
    <p class="coverage scope-hint">统计本轮内置文件工具的已确认提交。Shell 和钩子造成的改动需单独核对。</p>
  </div>
</template>
