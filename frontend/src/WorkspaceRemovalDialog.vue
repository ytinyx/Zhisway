<script setup lang="ts">
import { onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import type { RemoveWorkspace } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{ workspace: PresentedWorkspace; removeWorkspace: RemoveWorkspace }>()
const emit = defineEmits<{ close: []; removed: [] }>()
const dialog = ref<HTMLDialogElement>()
const busy = ref(false)
const error = ref('')

function close() {
  if (busy.value) return
  dialog.value?.close()
  emit('close')
}

async function confirm() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  const response = await props.removeWorkspace(props.workspace.id).catch(() => null)
  busy.value = false
  if (response?.ok) {
    emit('removed')
    close()
  } else error.value = response?.message ?? '暂时无法移除工作区，请重试。'
}

onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" class="workspace-editor session-editor" aria-labelledby="workspace-remove-title"
          aria-describedby="workspace-remove-description" @cancel.prevent="close" @keydown.stop>
    <form @submit.prevent="confirm">
      <header>
        <h2 id="workspace-remove-title">移除工作区</h2>
        <button type="button" class="icon-button" aria-label="关闭" :disabled="busy" @click="close"><Icon name="close" /></button>
      </header>
      <p id="workspace-remove-description" class="session-editor-description">
        将「{{ workspace.label }}」从侧栏移除。本地文件和会话记录会保留，重新打开该目录后仍可查看。
      </p>
      <div class="workspace-editor-folder"><Icon name="folder" /><span>{{ workspace.path }}</span></div>
      <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
      <footer>
        <button type="button" :disabled="busy" autofocus @click="close">取消</button>
        <button type="submit" class="session-delete" :disabled="busy">移除工作区</button>
      </footer>
    </form>
  </dialog>
</template>
