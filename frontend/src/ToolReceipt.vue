<script setup lang="ts">
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import type { ToolItem } from './timeline'

const props = defineProps<{ item: ToolItem; canLocate: boolean }>()
const emit = defineEmits<{ review: [event: MouseEvent]; locate: [] }>()
const expanded = ref(false)
const actions: Record<string, { label: string; icon: string; file?: boolean }> = {
  read_file: { label: '读取', icon: 'doc', file: true },
  write_file: { label: '写入', icon: 'doc-add', file: true },
  edit_file: { label: '编辑', icon: 'edit', file: true },
  glob: { label: '查找文件', icon: 'search' },
  grep: { label: '搜索内容', icon: 'search' },
  bash: { label: '运行命令', icon: 'code' },
  agent: { label: '派发子智能体', icon: 'subagent' },
  load_skill: { label: '加载技能', icon: 'doc' },
  install_skill: { label: '安装技能', icon: 'doc-add' },
}
const action = computed(() => actions[props.item.name] ?? { label: '调用工具', icon: 'code' })
const fullTarget = computed(() => action.value.file && props.item.filePath ? props.item.filePath : props.item.args)
const target = computed(() => {
  if (action.value.file) return fullTarget.value.replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) ?? ''
  return actions[props.item.name] ? props.item.args : props.item.args || props.item.name
})

const status = computed(() => {
  const { result, approval, decision, name } = props.item
  if (result?.status === 'denied' || decision === 'deny') return '已拒绝'
  if (result?.status === 'cancelled' || decision === 'cancelled') return '已取消'
  if (result?.status === 'failed' || result?.is_error) return '执行失败'
  if (result) return name === 'read_file' ? '已读取' : '已完成'
  if (decision) return '已允许，等待结果'
  if (approval) return '待审批'
  return '处理中'
})
</script>

<template>
  <article class="tool" :data-call-id="item.callId" :class="{ 'tool-failed': status === '执行失败', 'tool-pending': status === '待审批' }">
    <div class="tool-heading">
      <button type="button" class="tool-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        <Icon :name="action.icon" />
        <span class="tool-label">{{ action.label }}</span>
        <span v-if="target" class="tool-target" :title="fullTarget">{{ target }}</span>
        <span class="tool-status">· {{ status }}</span>
        <Icon class="tool-chevron" name="right" />
      </button>
      <button v-if="canLocate" type="button" class="tool-action" @click="emit('locate')">定位审批</button>
      <button v-else-if="item.approval" type="button" class="tool-action" @click="emit('review', $event)">查看请求详情</button>
    </div>
    <template v-if="expanded">
      <small class="tool-arguments"><code>{{ item.name }}</code><span v-if="fullTarget">{{ fullTarget }}</span></small>
      <small v-if="item.result?.exit_code != null">退出码 {{ item.result.exit_code }}</small>
      <pre v-if="item.result">{{ item.result.text }}</pre>
    </template>
  </article>
</template>
