<script setup lang="ts">
import { computed } from 'vue'
import DiffView from './DiffView.vue'
import Icon from './Icon.vue'
import PaneResizeHandle from './PaneResizeHandle.vue'
import RunChangesPane from './RunChangesPane.vue'
import type { Approval, FileChange } from './protocol'
import type { FileDiff } from './fileDiff'
import type { resolvePaneWidths } from './paneWidths'

const props = defineProps<{
  approval?: Approval; decision?: string; overlay: boolean; tab: 'request' | 'changes'
  changes: FileChange[]; incomplete: boolean; available: boolean
  diff?: FileDiff | null; active: boolean; busy: boolean
  widthRange: ReturnType<typeof resolvePaneWidths>['review']
}>()
const emit = defineEmits<{
  close: []; tab: [tab: 'request' | 'changes']; returnApproval: []; always: []
  resize: [width: number]; saveWidth: []; resetWidth: []
}>()
const wide = computed(() => props.widthRange.width > props.widthRange.defaultWidth)

function toggleWidth() {
  if (wide.value) emit('resetWidth')
  else {
    emit('resize', props.widthRange.max)
    emit('saveWidth')
  }
}
const path = computed(() => typeof props.approval?.args.path === 'string' ? props.approval.args.path : '')
const command = computed(() => typeof props.approval?.args.command === 'string' ? props.approval.args.command : '')
const writing = computed(() => props.approval?.name === 'write_file')
const reason = computed(() => props.approval?.reason.replace(/^default 模式/, '默认权限'))
const rows = computed(() => writing.value
  ? props.diff?.rows.map(row => ({ ...row, kind: 'context' as const, startsChange: false })) ?? []
  : props.diff?.rows ?? [])
const status = computed(() => {
  if (props.decision === 'deny') return '已拒绝'
  if (props.decision === 'cancelled') return '已停止'
  return props.decision ? '已允许 · 执行结果见工具回执' : '待审批 · 尚未执行'
})
</script>

<template>
  <aside id="review-pane" class="review" :class="{ overlay }" :role="overlay ? 'dialog' : 'region'"
         :style="{ width: widthRange.width + 'px' }"
         :aria-modal="overlay || undefined" aria-label="审阅栏">
    <PaneResizeHandle class="review-divider" label="调整审阅栏宽度" orientation="vertical" :direction="-1"
                      controls="review-pane" :value="widthRange.width" :min="widthRange.min" :max="widthRange.max"
                      @resize="emit('resize', $event)" @commit="emit('saveWidth')" @reset="emit('resetWidth')" />
    <header class="review-tabs">
      <button v-if="approval" type="button" :aria-pressed="tab === 'request'" @click="emit('tab', 'request')">当前请求</button>
      <button type="button" :aria-pressed="tab === 'changes'" @click="emit('tab', 'changes')">本轮变更 <small>{{ changes.length }}</small></button>
      <button v-if="!overlay" type="button" class="icon-button review-resize" :aria-pressed="wide" :aria-label="wide ? '还原审阅栏宽度' : '加宽审阅栏'"
              :disabled="!wide && widthRange.max === widthRange.defaultWidth" @click="toggleWidth">↔</button>
      <button type="button" class="icon-button review-close" aria-label="关闭审阅栏" title="关闭审阅栏" @click="emit('close')"><Icon name="close" /></button>
    </header>
    <RunChangesPane v-if="tab === 'changes' || !approval" v-bind="{ changes, incomplete, available }" />
    <div v-else :key="approval.id" class="review-body request-review">
      <header class="review-file">
        <Icon :name="path ? 'doc' : 'code'" />
        <h2 :title="path || approval.name">{{ path || approval.name }}</h2>
        <span v-if="diff && !writing && !diff.alignmentLimited" class="line-counts"><i class="added">+{{ diff.added }}</i><i class="removed">−{{ diff.removed }}</i></span>
      </header>
      <p v-if="diff" class="review-note">{{ writing ? '拟写入内容' : '拟替换片段 · 行号相对于片段' }}<template v-if="diff.alignmentLimited"> · 大片段按写前、写后顺序展示</template></p>
      <DiffView v-if="rows.length" :rows="rows" :label="writing ? '拟写入内容' : '拟替换片段差异'" />
      <div v-else class="review-placeholder">
        <pre v-if="command" class="request-command">{{ command }}</pre>
        <p v-if="command && approval.operation_dir" class="why">运行目录 {{ approval.operation_dir }}</p>
        <p v-if="diff" class="why">{{ writing ? '拟写入空文件。' : '片段为空。' }}</p>
        <pre v-if="!command && !diff" class="request-command">{{ JSON.stringify(approval.args, null, 2) }}</pre>
      </div>
      <footer class="review-footer">
        <span class="review-status" :class="{ pending: !decision }"><i v-if="!decision" class="amber-dot" />{{ status }}</span>
        <details class="arguments request-details">
          <summary>请求详情</summary>
          <div class="request-details-body">
            <p v-if="reason" class="why">{{ reason }}</p>
            <p v-if="approval.operation_dir && !command" class="why">运行目录 {{ approval.operation_dir }}</p>
            <p><code>{{ approval.name }}</code></p>
            <template v-if="approval.allow_rule">
              <p>授权范围 <code>{{ approval.allow_rule }}</code></p>
              <button v-if="active" type="button" class="flat" :disabled="busy" @click="emit('always')">始终允许此规则</button>
            </template>
          </div>
        </details>
        <button v-if="active && overlay" type="button" class="flat return-approval" @click="emit('returnApproval')">返回审批</button>
      </footer>
    </div>
  </aside>
</template>
