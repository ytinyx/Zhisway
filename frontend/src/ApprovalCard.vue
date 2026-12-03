<script setup lang="ts">
import { computed } from 'vue'
import Icon from './Icon.vue'
import type { Approval, Decision } from './protocol'
import { replacement } from './timeline'

const props = defineProps<{ approval: Approval; count: number; busy: boolean }>()
const emit = defineEmits<{ details: [event: MouseEvent]; decide: [decision: Decision] }>()
const diff = computed(() => replacement(props.approval))
const path = computed(() => typeof props.approval.args.path === 'string' ? props.approval.args.path : '')
const command = computed(() => typeof props.approval.args.command === 'string' ? props.approval.args.command : '')
const text = computed(() => typeof props.approval.args.content === 'string' ? props.approval.args.content : '')
const summary = computed(() => {
  if (command.value) return '运行命令'
  if (path.value) return (props.approval.name === 'write_file' ? '写入 ' : '修改 ') + path.value
  return props.approval.name
})
</script>

<template>
  <section class="approval-card" aria-label="当前审批" :data-approval-id="approval.id" :aria-busy="busy">
    <header class="approval-title">
      <span role="status"><i class="amber-dot" />{{ busy ? '正在提交' : '等待审批' }}<template v-if="count > 1"> · {{ count }} 项</template></span>
      <code>{{ approval.name }}</code>
    </header>
    <strong :title="summary">{{ summary }}</strong>
    <div v-if="diff" class="approval-preview">
      <pre v-for="(line, index) in diff.removed.slice(0, 2)" :key="'old-' + index" class="remove-line">−  {{ line }}</pre>
      <pre v-for="(line, index) in diff.added.slice(0, 2)" :key="'new-' + index" class="add-line">+  {{ line }}</pre>
    </div>
    <template v-else-if="command">
      <small v-if="approval.operation_dir" :title="approval.operation_dir">{{ approval.operation_dir }}</small>
      <pre class="command-preview">{{ command }}</pre>
    </template>
    <pre v-else-if="text" class="command-preview">{{ text.slice(0, 240) }}</pre>
    <p class="approval-reason">{{ approval.reason }}</p>
    <details v-if="approval.allow_rule" class="arguments">
      <summary><Icon name="right" />查看授权范围</summary>
      <code>{{ approval.allow_rule }}</code>
      <button type="button" class="flat always" :disabled="busy" @click="emit('decide', 'always')">始终允许此规则</button>
    </details>
    <div class="verdict">
      <button type="button" class="approval-details" @click="emit('details', $event)">查看请求</button>
      <button type="button" :disabled="busy" @click="emit('decide', 'deny')">拒绝本次</button>
      <button type="button" class="primary" :disabled="busy" @click="emit('decide', 'allow')">允许本次</button>
    </div>
  </section>
</template>
