<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import Icon from './Icon.vue'
import type { ConversationStats, SessionRow } from './protocol'

const props = defineProps<{
  mode: 'status' | 'resume'
  workspaceId: string
  status: {
    model: string
    mode: string
    directory: string
    running: string
    windowSize?: number
    stats?: ConversationStats
  }
}>()
const emit = defineEmits<{ close: []; resume: [sessionId: string] }>()
const dialog = ref<HTMLDialogElement>()
const list = ref<HTMLUListElement>()
const id = useId()
const listId = `${id}-sessions`
const optionId = (index: number) => `${listId}-${index}`
const heading = computed(() => props.mode === 'status' ? '会话状态' : '恢复会话')
const countFormat = new Intl.NumberFormat('zh-CN')
const percentFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumSignificantDigits: 3 })

function tokens(value?: number | null) {
  return value == null ? '待记录' : `${countFormat.format(value)} tok`
}

const metrics = computed(() => {
  const { model, mode, directory, running, windowSize, stats } = props.status
  const contextRate = stats?.latest_reply_context_usage_rate
  return [
    { label: '模型', value: model || '不可用' },
    { label: '权限模式', value: mode || '不可用' },
    { label: '执行目录', value: directory || '不可用' },
    { label: '运行状态', value: running || '不可用' },
    { label: '累计输入 Token', value: tokens(stats?.input_tokens) },
    { label: '累计输出 Token', value: tokens(stats?.output_tokens) },
    { label: '上次上下文占用', value: contextRate == null ? '待记录' : percentFormat.format(contextRate) },
    { label: '模型上下文窗口', value: tokens(windowSize ?? stats?.latest_reply_context_window_tokens) },
  ]
})

const sessions = ref<SessionRow[]>([])
const filter = ref('')
const activeIndex = ref(0)
const loading = ref(false)
const error = ref('')
const matches = computed(() => {
  const query = filter.value.trim().toLocaleLowerCase()
  return sessions.value.filter(row => row.title.toLocaleLowerCase().includes(query))
})
const activeSession = computed(() => matches.value[activeIndex.value])

watch([() => props.mode, () => props.workspaceId], async ([mode, workspaceId], _, onCleanup) => {
  if (mode !== 'resume') return
  let cancelled = false
  onCleanup(() => { cancelled = true })
  loading.value = true
  error.value = ''
  sessions.value = []
  filter.value = ''
  activeIndex.value = 0
  const response = await window.zhisway.listSessions(workspaceId).catch(() => null)
  if (cancelled) return
  loading.value = false
  if (response?.ok) sessions.value = response.value.filter(row => !row.archived)
  else error.value = response?.message || '暂时无法读取会话，请重试。'
}, { immediate: true })

watch(filter, () => { activeIndex.value = 0 })
watch([matches, activeIndex], () => {
  list.value?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
}, { flush: 'post' })

function close() {
  dialog.value?.close()
  emit('close')
}

function handleDialogKey(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  close()
}

function chooseSession(index: number) {
  const session = matches.value[index]
  if (!session) return
  activeIndex.value = index
  emit('resume', session.session_id)
}

function handleSearchKey(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229 || !matches.value.length) return
  if (event.key === 'Enter') {
    event.preventDefault()
    chooseSession(activeIndex.value)
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const direction = event.key === 'ArrowDown' ? 1 : -1
    activeIndex.value = (activeIndex.value + direction + matches.value.length) % matches.value.length
  }
}

onMounted(() => dialog.value?.showModal())
onBeforeUnmount(() => dialog.value?.close())
</script>

<template>
  <dialog ref="dialog" class="workspace-editor command-dialog" :aria-labelledby="`${id}-title`"
          @cancel.prevent="close" @keydown.stop="handleDialogKey">
    <div class="command-content">
      <header>
        <h2 :id="`${id}-title`">{{ heading }}</h2>
        <button type="button" class="icon-button" aria-label="关闭" :autofocus="mode === 'status'" @click="close">
          <Icon name="close" />
        </button>
      </header>

      <dl v-if="mode === 'status'" class="command-status">
        <div v-for="metric in metrics" :key="metric.label">
          <dt>{{ metric.label }}</dt>
          <dd>{{ metric.value }}</dd>
        </div>
      </dl>

      <template v-else>
        <label class="workspace-editor-label">
          筛选会话
          <input v-model="filter" role="combobox" aria-autocomplete="list" autocomplete="off" autofocus
                 :aria-expanded="matches.length > 0" :aria-controls="listId"
                 :aria-activedescendant="activeSession ? optionId(activeIndex) : undefined"
                 @keydown="handleSearchKey" />
        </label>

        <p v-if="loading" class="resume-message" role="status">正在读取会话…</p>
        <p v-else-if="error" class="sidebar-error" role="alert">{{ error }}</p>
        <p v-else-if="!sessions.length" class="resume-message" role="status">当前工作区没有未归档的会话。</p>
        <p v-else-if="!matches.length" class="resume-message" role="status">未找到匹配的会话。</p>

        <ul v-show="matches.length" :id="listId" ref="list" class="resume-list" role="listbox" aria-label="可恢复的会话">
          <li v-for="(session, index) in matches" :key="session.session_id" role="presentation">
            <button :id="optionId(index)" type="button" role="option" tabindex="-1" :aria-selected="index === activeIndex"
                    :title="session.title" @mousedown.prevent @click="chooseSession(index)">
              {{ session.title }}
            </button>
          </li>
        </ul>

        <footer><button type="button" @click="close">取消</button></footer>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
.command-dialog { width: min(500px, calc(100vw - 32px)); }
.command-content { padding: 18px; }
.command-status { margin: 12px 0 0; }
.command-status > div {
  display: grid;
  grid-template-columns: minmax(118px, 36%) minmax(0, 1fr);
  gap: 12px;
  padding: 8px 0;
}
.command-status > div + div { border-top: 1px solid var(--line); }
.command-status dt { color: var(--muted); }
.command-status dd { margin: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.resume-message { margin: 12px 0; color: var(--muted); font-size: 13px; }
.command-dialog .sidebar-error { margin: 12px 0; }
.resume-list {
  max-height: min(320px, 42dvh);
  margin: 0;
  padding: 4px;
  overflow-y: auto;
  overscroll-behavior: contain;
  list-style: none;
  border: 1px solid #414650;
  border-radius: 9px;
  background: #20242b;
}
.resume-list button {
  width: 100%;
  min-height: 34px;
  padding: 5px 9px;
  overflow: hidden;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.resume-list button[aria-selected='true'] { background: #373b44; border-color: #525a68; }
</style>
