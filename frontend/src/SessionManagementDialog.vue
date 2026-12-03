<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import type { ChangeSession, SessionChange, SessionRow } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{
  mode: 'rename' | 'delete' | 'remove'
  workspace: PresentedWorkspace
  session: SessionRow
  changeSession: ChangeSession
}>()
const emit = defineEmits<{ close: []; success: [] }>()
const dialog = ref<HTMLDialogElement>()
const field = ref<HTMLInputElement>()
const name = ref(props.session.title)
const busy = ref(false)
const error = ref('')
const heading = computed(() => ({ rename: '重命名会话', delete: '删除会话', remove: '移除会话' })[props.mode])
const validName = computed(() => {
  const length = Array.from(name.value.trim()).length
  return length > 0 && length <= 120
})

function close() {
  if (busy.value) return
  dialog.value?.close()
  emit('close')
}

async function submit() {
  if (busy.value || (props.mode === 'rename' && !validName.value)) return
  const change: SessionChange = props.mode === 'rename' ? { title: name.value.trim() } : { remove: true }
  busy.value = true
  error.value = ''
  const response = await props.changeSession(props.workspace.id, props.session.session_id, change).catch(() => null)
  busy.value = false
  if (response?.ok) {
    emit('success')
    close()
  } else error.value = response?.message ?? '暂时无法完成会话操作，请重试。'
}

onMounted(() => {
  dialog.value?.showModal()
  field.value?.select()
})
</script>

<template>
  <dialog ref="dialog" class="workspace-editor session-editor" aria-labelledby="session-editor-title"
          :aria-describedby="mode !== 'rename' ? 'session-delete-scope' : undefined"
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
      <p v-else id="session-delete-scope" class="session-editor-description">
        <template v-if="mode === 'remove'">将从「{{ workspace.label }}」永久移除会话「{{ session.title }}」及其本地存档。</template>
        <template v-else>「{{ session.title }}」的本地会话存档及会话内的工具记录将被永久删除。</template>
      </p>
      <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>

      <footer>
        <button type="button" :disabled="busy" :autofocus="mode !== 'rename'" @click="close">取消</button>
        <button v-if="mode === 'rename'" type="submit" class="workspace-save" :disabled="busy || !validName">保存</button>
        <button v-else type="submit" class="session-delete" :disabled="busy">{{ mode === 'remove' ? '永久移除' : '永久删除' }}</button>
      </footer>
    </form>
  </dialog>
</template>
