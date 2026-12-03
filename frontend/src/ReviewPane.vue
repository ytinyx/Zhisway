<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { Approval, Decision } from './protocol'
import { pathname, replacement } from './timeline'

const props = defineProps<{ approval: Approval; decision?: string; overlay: boolean }>()
const emit = defineEmits<{ close: []; decide: [decision: Decision] }>()
const diff = computed(() => replacement(props.approval))
const name = computed(() => pathname(props.approval))
const expanded = ref(false)
watch(() => props.approval.id, () => { expanded.value = false })
const visible = (lines: string[]) => expanded.value ? lines : lines.slice(0, 18)
</script>

<template>
  <aside class="review" :class="{ overlay }" :role="overlay ? 'dialog' : 'region'"
         :aria-modal="overlay || undefined" aria-label="审阅栏">
    <header class="review-tabs">
      <span><Icon name="doc" />{{ name ? '变更 · ' + name : '工具请求' }}</span>
      <button type="button" class="icon-button review-close" aria-label="关闭审阅栏" title="关闭审阅栏" @click="emit('close')"><Icon name="close" /></button>
    </header>
    <div class="review-body">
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
        <summary><Icon name="right" />请求详情</summary>
        <pre>{{ JSON.stringify(approval.args, null, 2) }}</pre>
        <template v-if="approval.allow_rule && !decision">
          <code>{{ approval.allow_rule }}</code>
          <button type="button" class="flat always" @click="emit('decide', 'always')">始终允许此规则</button>
        </template>
      </details>
      <div v-if="!decision" class="verdict">
        <button type="button" @click="emit('decide', 'deny')">拒绝本次</button>
        <button type="button" class="primary" @click="emit('decide', 'allow')">允许本次</button>
      </div>
    </div>
  </aside>
</template>
