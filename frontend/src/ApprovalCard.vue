<script setup lang="ts">
import { computed } from 'vue'
import Icon from './Icon.vue'
import type { Approval, Decision } from './protocol'

const props = defineProps<{
  approval: Approval; count: number; busy: boolean
  totals?: { added: number; removed: number }
}>()
const emit = defineEmits<{ details: [event: MouseEvent]; decide: [decision: Decision] }>()
const path = computed(() => typeof props.approval.args.path === 'string' ? props.approval.args.path : '')
const command = computed(() => typeof props.approval.args.command === 'string' ? props.approval.args.command : '')
const summary = computed(() => {
  if (props.approval.disclosure) return props.approval.disclosure
  if (command.value) return '运行命令 · ' + command.value
  if (path.value) return (props.approval.name === 'write_file' ? '写入 ' : '修改 ') + path.value
  return props.approval.name
})
const fileRequest = computed(() => ['edit_file', 'write_file'].includes(props.approval.name))
</script>

<template>
  <section class="approval-card" aria-label="当前审批" :data-approval-id="approval.id" :aria-busy="busy">
    <span class="approval-title" role="status"><i class="amber-dot" />{{ busy ? '正在提交' : '等待审批' }}<template v-if="approval.task_id"> · 子智能体</template><template v-if="count > 1"> · {{ count }} 项</template></span>
    <button type="button" class="approval-details" @click="emit('details', $event)">{{ fileRequest ? '查看差异' : '查看请求' }} <span aria-hidden="true">↗</span></button>
    <div class="approval-target">
      <Icon :name="fileRequest ? 'doc' : 'code'" />
      <strong :title="summary">{{ summary }}</strong>
      <span v-if="totals" class="line-counts"><i class="added">+{{ totals.added }}</i><i class="removed">−{{ totals.removed }}</i></span>
    </div>
    <div class="verdict">
      <button type="button" :disabled="busy" @click="emit('decide', 'deny')">拒绝本次</button>
      <button type="button" class="primary" :disabled="busy" @click="emit('decide', 'allow')">允许本次</button>
    </div>
  </section>
</template>
