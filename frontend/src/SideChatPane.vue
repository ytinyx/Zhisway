<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ApprovalCard from './ApprovalCard.vue'
import Icon from './Icon.vue'
import MarkdownReply from './MarkdownReply.vue'
import ProcessDetails from './ProcessDetails.vue'
import { groupProcess, timeline } from './timeline'
import type { Decision, Run, SessionDetail, SideChat } from './protocol'

const props = defineProps<{
  branches: SideChat[]
  selected?: SideChat
  detail?: SessionDetail
  run: Run | null
  loading: boolean
  running: boolean
  busy: boolean
  blockedReason: string
  approving: boolean
  error: string
  unsaved: boolean
}>()
const draft = defineModel<string>('draft', { required: true })
const emit = defineEmits<{
  choose: [branchId: string]; startNew: []; send: [discard?: boolean, useOriginal?: boolean]; stop: [];
  decide: [decision: Decision];
}>()
const history = ref<HTMLElement>()
const autoFollow = ref(true)
const showRequest = ref(false)
const approval = computed(() => props.run?.pending[0])
const items = computed(() => groupProcess(timeline(props.detail?.history ?? [], props.run)))
const sendDisabled = computed(() => !!props.blockedReason || props.busy || props.loading || props.running ||
  !!(props.selected && (!props.detail || props.selected.model_id < 0)) || !draft.value.trim())

watch(() => props.selected?.id, () => {
  autoFollow.value = true
})
watch(() => approval.value?.id, () => { showRequest.value = false })
watch(items, () => {
  if (autoFollow.value && history.value) history.value.scrollTop = history.value.scrollHeight
}, { flush: 'post' })

function scrolled() {
  const element = history.value
  if (element) autoFollow.value = element.scrollHeight - element.scrollTop - element.clientHeight < 52
}
function send(discard = false) {
  if (sendDisabled.value) return
  autoFollow.value = true
  emit('send', discard)
}
function keyInput(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  send()
}
</script>

<template>
  <aside class="side-chat" aria-label="侧边聊天" tabindex="-1">
    <div v-if="branches.length" class="side-chat-selection">
      <label for="side-chat-branch">侧边会话</label>
      <select id="side-chat-branch" :disabled="busy || loading" :value="selected?.id ?? ''"
              @change="emit('choose', ($event.target as HTMLSelectElement).value)">
        <option v-if="!selected" value="" disabled>新侧边会话</option>
        <option v-for="branch in branches" :key="branch.id" :value="branch.id">{{ branch.title }}</option>
      </select>
      <button class="icon-button" type="button" aria-label="新建侧边会话" title="新建侧边会话"
              :disabled="busy || loading || !selected" @click="emit('startNew')"><Icon name="plus" /></button>
    </div>
    <p v-if="loading && !detail" class="side-chat-note" role="status">正在读取侧边会话…</p>
    <p v-else-if="!selected && !error" class="side-chat-note">发送第一条消息以新建侧边会话。</p>
    <div v-if="selected" ref="history" class="side-chat-history" aria-label="侧边聊天记录" @scroll.passive="scrolled">
      <template v-for="item in items" :key="item.key">
        <div v-if="item.type === 'user'" class="side-chat-user">{{ item.text }}</div>
        <MarkdownReply v-else-if="item.type === 'assistant'" :source="item.text" />
        <ProcessDetails v-else-if="item.type === 'process'" :item="item" :active-approval-id="approval?.id"
                        @review="showRequest = true" />
        <details v-else-if="item.type === 'compact-summary'" class="compact-summary">
          <summary>上下文摘要</summary>
          <div class="compact-summary-body">{{ item.text }}</div>
        </details>
        <p v-else class="side-chat-note">{{ item.text }}</p>
      </template>
    </div>
    <div class="side-chat-footer">
      <ApprovalCard v-if="approval && run" :approval="approval" :count="run.pending.length" :busy="approving"
                    @details="showRequest = !showRequest" @decide="emit('decide', $event)" />
      <div v-if="approval && showRequest" class="side-chat-request" aria-label="审批请求详情">
        <p>{{ approval.disclosure || approval.reason }}</p>
        <pre>{{ JSON.stringify(approval.args, null, 2) }}</pre>
      </div>
      <p v-if="error" class="side-chat-note" role="alert">{{ error }}</p>
      <p v-else-if="selected && selected.model_id < 0" class="side-chat-note" role="status">此会话绑定的模型服务当前不可用。</p>
      <p v-else-if="blockedReason && !running" class="side-chat-note" role="status">{{ blockedReason }}</p>
      <form class="side-chat-composer" aria-label="侧边聊天输入区" @submit.prevent="send()">
        <textarea v-model="draft" rows="3" aria-label="侧边聊天输入" :disabled="busy && !selected"
                  :placeholder="selected ? '在侧边会话继续提问' : '输入消息，开始侧边聊天'" @keydown="keyInput" />
        <button v-if="running" class="flat side-chat-submit" type="button" aria-label="停止侧边回复"
                :disabled="!run || run.status === 'stopping'" @click="emit('stop')"><Icon name="stop" /></button>
        <button v-else class="flat side-chat-submit" type="submit" aria-label="发送侧边消息" :disabled="sendDisabled"><Icon name="send" /></button>
      </form>
      <button v-if="unsaved && selected && !running" class="flat" type="button" :disabled="sendDisabled"
              @click="send(true)">放弃未保存部分并发送</button>
      <button v-if="run?.outcome === 'binding_unavailable' && !running" class="flat" type="button" :disabled="sendDisabled"
              @click="emit('send', false, true)">回到原工作区并发送</button>
    </div>
  </aside>
</template>

<style scoped>
.side-chat {
  display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; color: #edf0f5;
}
.side-chat-selection {
  display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-bottom: 1px solid #ffffff12;
}
.side-chat-selection label { flex: none; font-size: 12px; color: #bac2d0; }
.side-chat-selection select, .side-chat-composer textarea {
  min-width: 0; flex: 1; padding: 7px 9px; background: #292929; color: inherit;
  border: 1px solid #ffffff22; border-radius: 8px; font: inherit;
}
.side-chat-selection select { font-size: 13px; }
.side-chat-history { flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; gap: 10px; padding: 12px; }
.side-chat-history > * { flex-shrink: 0; min-width: 0; }
.side-chat-user {
  align-self: flex-end; max-width: 92%; padding: 8px 11px; background: #343434;
  border-radius: 11px; white-space: pre-wrap; overflow-wrap: anywhere;
}
.side-chat-note { margin: 8px 12px; color: #bcc4d1; overflow-wrap: anywhere; font-size: 12px; }
.side-chat-footer { margin-top: auto; padding: 8px 12px 12px; border-top: 1px solid #ffffff12; }
.side-chat-footer .side-chat-note { margin: 6px 0; }
.side-chat-footer > :deep(.approval-card) { margin: 0 0 8px; }
.side-chat-request { padding: 6px 8px; max-height: 160px; overflow: auto; font-size: 12px; }
.side-chat-request pre { white-space: pre-wrap; overflow-wrap: anywhere; }
.side-chat-composer { display: flex; align-items: flex-end; gap: 6px; margin: 0; }
.side-chat-composer textarea { resize: vertical; min-height: 54px; max-height: 140px; }
.side-chat-submit { padding: 7px; }
.side-chat-submit :deep(svg) { width: 17px; height: 17px; }
</style>
