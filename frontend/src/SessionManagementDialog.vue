<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import type { ChangeSession, SessionChange, SessionRow } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{
  mode: 'rename' | 'delete' | 'archived'
  workspace: PresentedWorkspace
  session?: SessionRow
  changeSession: ChangeSession
}>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const field = ref<HTMLInputElement>()
const done = ref<HTMLButtonElement>()
const name = ref(props.session?.title ?? '')
const archived = ref<SessionRow[]>([])
const loaded = ref(false)
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const heading = computed(() => ({
  rename: '重命名会话', delete: '删除会话', archived: '已归档会话',
})[props.mode])
const validName = computed(() => {
  const length = Array.from(name.value.trim()).length
  return length > 0 && length <= 120
})

function close() {
  if (busy.value) return
  dialog.value?.close()
  emit('close')
}

async function loadArchived() {
  loading.value = true
  error.value = ''
  try {
    const response = await window.zhisway.listSessions(props.workspace.id, true)
    if (response.ok) {
      archived.value = response.value
      loaded.value = true
    } else error.value = response.message
  } catch {
    error.value = '暂时无法读取已归档会话。'
  } finally {
    loading.value = false
  }
}

async function apply(session: SessionRow, change: SessionChange) {
  if (busy.value) return false
  busy.value = true
  error.value = ''
  try {
    const response = await props.changeSession(props.workspace.id, session.session_id, change)
    if (response.ok) return true
    error.value = response.message
  } catch {
    error.value = '暂时无法完成会话操作，请重试。'
  } finally {
    busy.value = false
  }
  return false
}

async function submit() {
  if (!props.session || props.mode === 'archived') return
  if (props.mode === 'rename' && !validName.value) return
  const change: SessionChange = props.mode === 'rename' ? { title: name.value.trim() } : { remove: true }
  if (await apply(props.session, change)) close()
}

async function restore(session: SessionRow) {
  const index = archived.value.findIndex(row => row.session_id === session.session_id)
  if (await apply(session, { archived: false })) {
    archived.value = archived.value.filter(row => row.session_id !== session.session_id)
    await nextTick()
    const buttons = dialog.value?.querySelectorAll<HTMLButtonElement>('.session-archive-list button')
    const next = buttons?.[index] ?? done.value
    next?.focus()
  }
}

onMounted(() => {
  dialog.value?.showModal()
  field.value?.select()
  if (props.mode === 'archived') void loadArchived()
})
</script>

<template>
  <dialog ref="dialog" class="workspace-editor session-editor" aria-labelledby="session-editor-title"
          :aria-describedby="mode === 'delete' ? 'session-delete-scope' : undefined"
          @cancel.prevent="close" @keydown.stop>
    <form @submit.prevent="submit">
      <header>
        <h2 id="session-editor-title">{{ heading }}</h2>
        <button type="button" class="icon-button" aria-label="关闭" :disabled="busy" @click="close"><Icon name="close" /></button>
      </header>

      <label v-if="mode === 'rename'" class="workspace-editor-label">
        会话名称<input ref="field" v-model="name" aria-label="会话名称" maxlength="240" :disabled="busy" required autofocus />
        <span v-if="name.trim() && !validName" class="sidebar-error">会话名称最多 120 个字。</span>
      </label>
      <p v-else-if="mode === 'delete'" id="session-delete-scope" class="session-editor-description">
        「{{ session?.title }}」的本地会话存档及会话内的工具记录将被永久删除。
      </p>
      <template v-else>
        <p class="session-editor-description">{{ workspace.label }}</p>
        <p v-if="loading" class="session-editor-description" role="status">正在读取已归档会话…</p>
        <p v-else-if="loaded && !archived.length" class="session-editor-description">暂无已归档会话。</p>
        <ul v-else-if="loaded" class="session-archive-list">
          <li v-for="row in archived" :key="row.session_id">
            <span :title="row.title">{{ row.title }}</span>
            <button type="button" :aria-label="'恢复会话：' + row.title" :disabled="busy" @click="restore(row)">恢复会话</button>
          </li>
        </ul>
      </template>
      <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>

      <footer>
        <template v-if="mode === 'archived'">
          <button v-if="error && !loaded" type="button" :disabled="loading" @click="loadArchived">重试</button>
          <button ref="done" type="button" :disabled="busy" @click="close">完成</button>
        </template>
        <template v-else>
          <button type="button" :disabled="busy" :autofocus="mode === 'delete'" @click="close">取消</button>
          <button v-if="mode === 'rename'" type="submit" class="workspace-save" :disabled="busy || !validName">保存</button>
          <button v-else type="submit" class="session-delete" :disabled="busy">永久删除</button>
        </template>
      </footer>
    </form>
  </dialog>
</template>
