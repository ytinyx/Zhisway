<script setup lang="ts">
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import type { ToolItem } from './timeline'

const props = defineProps<{ item: ToolItem; canLocate: boolean }>()
const emit = defineEmits<{ review: [event: MouseEvent]; locate: [] }>()
const expanded = ref(false)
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
  <article class="tool" :data-call-id="item.callId">
    <div class="tool-heading">
      <button type="button" class="tool-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
        <Icon :name="item.result && !item.result.is_error && item.result.status !== 'failed' ? 'checked' : 'doc'" />
        <code>{{ item.name }}</code><span class="tool-target" :title="item.args">{{ item.args }}</span>
        <span class="tool-status">· {{ status }}</span>
      </button>
      <button v-if="canLocate" type="button" class="tool-action" @click="emit('locate')">定位审批</button>
      <button v-else-if="item.approval" type="button" class="tool-action" @click="emit('review', $event)">查看请求详情</button>
    </div>
    <template v-if="expanded">
      <small v-if="item.result?.exit_code != null">退出码 {{ item.result.exit_code }}</small>
      <pre v-if="item.result">{{ item.result.text }}</pre>
      <small v-else>{{ status }}</small>
    </template>
  </article>
</template>
