<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { SubagentLaunch, SubagentRole, SubagentTask } from './protocol'

type DispatchResult = { ok: true } | { ok: false; message: string; code?: string }
const props = defineProps<{
  workspaceId: string; workspaceName: string; ready: boolean; disabledReason: string;
  task?: SubagentTask | null; initial?: SubagentLaunch | null;
  dispatch: (task: SubagentLaunch, discardUnsaved?: boolean) => Promise<DispatchResult>;
}>()
const emit = defineEmits<{ close: []; launched: []; pick: [] }>()
const dialog = ref<HTMLDialogElement>()
const heading = ref<HTMLHeadingElement>()
const roles = ref<SubagentRole[]>([])
const role = ref(props.initial?.role ?? '')
const text = ref(props.initial?.text ?? '')
const forkContext = ref(props.initial?.forkContext ?? false)
const phase = ref<'idle' | 'loading' | 'sending'>('idle')
const error = ref('')
const needsDiscard = ref(false)
const selected = computed(() => roles.value.find(item => item.name === role.value))
const canDispatch = computed(() => props.ready && !props.disabledReason && phase.value === 'idle'
  && !!text.value.trim() && !!selected.value)
const roleLabels: Record<string, string> = { explore: '只读探索', plan: '方案规划', 'general-purpose': '通用任务' }
const sourceLabels: Record<string, string> = { builtin: '内置', user: '用户', project: '工作区' }
const statusLabels = { running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消' }
let revision = 0

function close() {
  if (phase.value === 'sending') return
  emit('close')
}

async function load() {
  const current = ++revision
  roles.value = []
  error.value = ''
  needsDiscard.value = false
  if (!props.ready || !props.workspaceId) {
    phase.value = 'idle'
    return
  }
  phase.value = 'loading'
  const response = await window.zhisway.listSubagents(props.workspaceId).catch(() => null)
  if (revision !== current) return
  phase.value = 'idle'
  if (response?.ok) {
    roles.value = response.value
    if (!roles.value.some(item => item.name === role.value))
      role.value = roles.value.find(item => item.name === 'explore')?.name ?? roles.value[0]?.name ?? ''
  } else error.value = response?.message ?? '暂时无法读取角色目录。'
}

async function launch(discardUnsaved = false) {
  if (!canDispatch.value) return
  const current = revision
  phase.value = 'sending'
  error.value = ''
  const task = { role: role.value, text: text.value.trim(), forkContext: forkContext.value }
  const result = await props.dispatch(task, discardUnsaved).catch(() => null)
  if (current !== revision) return
  phase.value = 'idle'
  if (result?.ok) {
    emit('launched')
    return
  }
  error.value = result?.message ?? '暂时无法派发任务，请重试。'
  needsDiscard.value = result?.code === 'unsaved'
}

watch([() => props.workspaceId, () => props.ready], () => void load(), { immediate: true })
onMounted(async () => {
  dialog.value?.showModal()
  await nextTick()
  heading.value?.focus()
})
onBeforeUnmount(() => {
  revision++
  dialog.value?.close()
})
</script>

<template>
  <dialog ref="dialog" class="subagent-dialog" aria-labelledby="subagent-heading"
          @cancel.prevent="close" @keydown.stop>
    <header>
      <div>
        <h1 id="subagent-heading" ref="heading" tabindex="-1">子智能体</h1>
        <p v-if="workspaceName">{{ workspaceName }} · 当前会话</p>
      </div>
      <button type="button" class="icon-button subagent-close" aria-label="关闭子智能体"
              :disabled="phase === 'sending'" @click="close"><Icon name="close" /></button>
    </header>
    <div class="subagent-body" :aria-busy="phase !== 'idle'">
      <p v-if="!ready" class="subagent-muted">本机服务未连接。</p>
      <div v-else-if="!workspaceId" class="subagent-empty">
        <p class="subagent-muted">请先打开工作区。</p>
        <button type="button" class="flat" @click="emit('pick')">打开工作区</button>
      </div>
      <template v-else>
        <section v-if="task" class="subagent-recent" aria-labelledby="recent-subagent-heading">
          <header>
            <h2 id="recent-subagent-heading">最近任务</h2>
            <span :data-status="task.status">{{ statusLabels[task.status] }}</span>
          </header>
          <p class="task-description">{{ task.description || roleLabels[task.name] || task.name }}</p>
          <p v-if="task.tool_count || task.last_activity" class="subagent-muted">
            {{ task.tool_count }} 次工具调用<template v-if="task.last_activity"> · {{ task.last_activity }}</template>
          </p>
          <p v-if="task.result || task.error" class="task-result">{{ task.result || task.error }}</p>
        </section>

        <form v-if="roles.length" class="subagent-form" aria-label="新建子智能体任务" @submit.prevent="launch()">
          <div class="subagent-field">
            <label for="subagent-role">角色</label>
            <select id="subagent-role" v-model="role" :disabled="phase === 'sending'"
                    :aria-describedby="selected ? 'subagent-role-description' : undefined">
              <option v-for="item in roles" :key="item.name" :value="item.name">
                {{ roleLabels[item.name] ?? item.name }} · {{ sourceLabels[item.source] ?? item.source }}
              </option>
            </select>
            <p v-if="selected" id="subagent-role-description" class="subagent-muted">{{ selected.description }}</p>
          </div>
          <div class="subagent-field">
            <label for="subagent-task">任务</label>
            <textarea id="subagent-task" v-model="text" :disabled="phase === 'sending'" rows="4"
                      maxlength="12000" placeholder="例如，检查桌面入口经过哪些模块" />
          </div>
          <div class="subagent-context">
            <label>
              <input v-model="forkContext" type="checkbox" :disabled="phase === 'sending'"
                     aria-describedby="subagent-fork-description" />
              Fork 当前对话
            </label>
            <p id="subagent-fork-description" class="subagent-muted">把当前会话历史带入此次子智能体任务。</p>
          </div>
          <p v-if="disabledReason" class="subagent-muted" role="status">{{ disabledReason }}</p>
          <p v-if="error" class="subagent-error" role="alert">{{ error }}</p>
          <footer>
            <button v-if="needsDiscard" type="button" class="flat" :disabled="!canDispatch"
                    @click="launch(true)">放弃未保存内容并派发</button>
            <button type="submit" class="subagent-primary" :disabled="!canDispatch || needsDiscard">
              {{ phase === 'sending' ? '正在派发…' : '派发任务' }}
            </button>
          </footer>
        </form>
        <p v-else-if="phase === 'loading'" class="subagent-muted" role="status">正在读取角色目录…</p>
        <div v-else-if="error" class="subagent-empty">
          <p class="subagent-error" role="alert">{{ error }}</p>
          <button type="button" class="flat" @click="load">重新读取</button>
        </div>
        <p v-else class="subagent-muted">当前工作区没有可用角色。</p>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
.subagent-dialog {
  position: fixed; inset: 0; width: min(620px, calc(100vw - 28px)); max-width: none;
  max-height: calc(100dvh - 36px); overflow: auto; margin: auto; padding: 22px 24px 24px;
  border: 1px solid #ffffff19; border-radius: 18px; background: #292929; color: #edf0f5;
  box-shadow: 0 22px 65px #0009; scrollbar-width: thin;
}
.subagent-dialog::backdrop { background: #0009; }
.subagent-dialog header { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.subagent-dialog h1 { margin: 0; font-size: 22px; font-weight: 600; }
.subagent-dialog h1:focus { outline: none; }
.subagent-dialog header p { margin: 6px 0 0; color: #b5bdcb; font-size: 13px; overflow-wrap: anywhere; }
.subagent-close { flex: none; width: 32px; height: 32px; }
.subagent-body { margin-top: 19px; }
.subagent-recent { margin-bottom: 18px; padding: 12px 14px; border: 1px solid #ffffff17; border-radius: 10px; }
.subagent-recent header { align-items: center; }
.subagent-recent h2 { margin: 0; font-size: 13px; }
.subagent-recent header span { color: #b5bdcb; font-size: 12px; }
.subagent-recent header span[data-status='running'] { color: #a8c7ee; }
.subagent-recent header span[data-status='completed'] { color: #a4cbb8; }
.subagent-recent header span[data-status='failed'] { color: #ffc0a7; }
.task-description { margin: 7px 0 0; color: #edf0f5; font-size: 13px; overflow-wrap: anywhere; }
.task-result {
  max-height: 140px; overflow: auto; margin: 9px 0 0; padding-top: 8px; border-top: 1px solid #ffffff12;
  color: #d2d9e3; font-size: 13px; line-height: 1.55; white-space: pre-wrap; overflow-wrap: anywhere;
}
.subagent-form { display: grid; gap: 14px; }
.subagent-field { display: grid; gap: 6px; }
.subagent-field label { font-size: 13px; font-weight: 600; }
.subagent-field select, .subagent-field textarea {
  width: 100%; min-width: 0; padding: 8px 10px; border: 1px solid #ffffff28; border-radius: 8px;
  background: #202124; color: inherit; font: inherit; font-size: 13px;
}
.subagent-field textarea { min-height: 84px; resize: vertical; }
.subagent-muted, .subagent-error { margin: 0; color: #b5bdcb; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.subagent-context label { display: flex; align-items: center; gap: 8px; width: fit-content; font-size: 13px; font-weight: 600; }
.subagent-context input { margin: 0; width: 16px; height: 16px; accent-color: #e9edf4; }
.subagent-context p { margin: 4px 0 0 24px; }
.subagent-recent .subagent-muted { margin-top: 4px; font-size: 12px; }
.subagent-error { color: #ffc0a7; }
.subagent-dialog footer, .subagent-empty { display: flex; align-items: center; gap: 8px 12px; flex-wrap: wrap; }
.subagent-dialog footer { justify-content: flex-end; }
.subagent-primary {
  min-height: 34px; padding: 5px 12px; border: 1px solid transparent;
  background: #e9edf4; color: #172029; border-radius: 8px; font-weight: 600;
}
.subagent-primary:hover:not(:disabled) { background: #fff; }
@media (max-width: 600px) { .subagent-dialog { padding: 16px; border-radius: 13px; } }
</style>
