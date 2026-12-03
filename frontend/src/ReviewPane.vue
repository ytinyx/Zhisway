<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Icon from './Icon.vue'
import RunChangesPane from './RunChangesPane.vue'
import type { Approval, FileChange } from './protocol'
import { pathname, replacement } from './timeline'

const props = defineProps<{
  approval?: Approval; decision?: string; overlay: boolean; tab: 'request' | 'changes'
  changes: FileChange[]; incomplete: boolean; available: boolean
}>()
const emit = defineEmits<{ close: []; tab: [tab: 'request' | 'changes']; returnApproval: [] }>()
const diff = computed(() => replacement(props.approval))
const name = computed(() => props.approval && pathname(props.approval))
const expanded = ref(false)
watch(() => props.approval?.id, () => { expanded.value = false })
const visible = (lines: string[]) => expanded.value ? lines : lines.slice(0, 18)
</script>

<template>
  <aside class="review" :class="{ overlay }" :role="overlay ? 'dialog' : 'region'"
         :aria-modal="overlay || undefined" aria-label="审阅栏">
    <header class="review-tabs">
      <button v-if="approval" type="button" :aria-pressed="tab === 'request'" @click="emit('tab', 'request')"><Icon name="doc" />请求详情</button>
      <button type="button" :aria-pressed="tab === 'changes'" @click="emit('tab', 'changes')">本轮变更 <small>{{ changes.length }}</small></button>
      <button type="button" class="icon-button review-close" aria-label="关闭审阅栏" title="关闭审阅栏" @click="emit('close')"><Icon name="close" /></button>
    </header>
    <RunChangesPane v-if="tab === 'changes' || !approval" v-bind="{ changes, incomplete, available }" />
    <div v-else class="review-body">
      <div class="review-meta"><i v-if="!decision" class="amber-dot" />{{ decision === 'deny' ? '已拒绝' : decision === 'cancelled' ? '已停止' : decision ? '已结算' : '待审批' }}<code>{{ approval.name }}</code></div>
      <h2>{{ name || approval.name }}</h2>
      <p class="why">{{ approval.reason }}</p>
      <div v-if="diff" class="diff" :aria-label="name + ' 的拟替换片段'">
        <header>拟替换片段 <span><i class="added">+{{ diff.added.length }}</i> <i class="removed">−{{ diff.removed.length }}</i></span></header>
        <div tabindex="0" class="diff-scroll" aria-label="差异行">
          <pre v-for="(line, index) in visible(diff.removed)" :key="'old-' + index" class="remove-line">−  {{ line }}</pre>
          <pre v-for="(line, index) in visible(diff.added)" :key="'new-' + index" class="add-line">+  {{ line }}</pre>
        </div>
        <button v-if="diff.removed.length > 18 || diff.added.length > 18" class="flat" @click="expanded = !expanded">{{ expanded ? '收起' : '展开全部' }}</button>
      </div>
      <details class="arguments" :open="!diff || undefined">
        <summary><Icon name="right" />工具参数</summary>
        <p v-if="approval.operation_dir">运行目录 {{ approval.operation_dir }}</p>
        <pre>{{ JSON.stringify(approval.args, null, 2) }}</pre>
        <p v-if="approval.allow_rule"><code>{{ approval.allow_rule }}</code></p>
      </details>
      <button v-if="!decision" type="button" class="flat return-approval" @click="emit('returnApproval')">返回审批</button>
    </div>
  </aside>
</template>
