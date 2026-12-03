<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import type { EditWorkspace, WorkspaceDirectoryChoice } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{ workspace: PresentedWorkspace; ready: boolean; editWorkspace: EditWorkspace }>()
const emit = defineEmits<{ close: [workspaceId?: string] }>()
const dialog = ref<HTMLDialogElement>()
const field = ref<HTMLInputElement>()
const picker = ref<HTMLButtonElement>()
const name = ref(props.workspace.label)
const choice = ref<WorkspaceDirectoryChoice | null>(null)
const picking = ref(false)
const saving = ref(false)
const error = ref('')
const busy = computed(() => picking.value || saving.value)
const currentPath = computed(() => props.workspace.selected_path || props.workspace.path)
const canSave = computed(() => !busy.value && !!name.value.trim() && (choice.value ? props.ready : name.value.trim() !== props.workspace.label))

function close(workspaceId?: string) {
  if (busy.value) return
  dialog.value?.close()
  emit('close', workspaceId)
}

async function pickDirectory() {
  if (!props.ready || busy.value) return
  picking.value = true
  error.value = ''
  try {
    const response = await window.zhisway.pickWorkspaceDirectory(props.workspace.id)
    if (!response.ok) error.value = response.message
    else if (response.value) choice.value = response.value
  } catch {
    error.value = '暂时无法打开文件夹选择窗口。'
  } finally {
    picking.value = false
    await nextTick()
    picker.value?.focus()
  }
}

async function save() {
  if (!canSave.value) return
  saving.value = true
  error.value = ''
  const result = await props.editWorkspace(props.workspace, name.value.trim(), choice.value?.token).catch(() => null)
  saving.value = false
  if (result?.ok) close(result.value.id)
  else error.value = result?.message ?? '暂时无法保存工作区，请重试。'
}

onMounted(() => {
  dialog.value?.showModal()
  field.value?.select()
})
</script>

<template>
  <dialog ref="dialog" class="workspace-editor" aria-labelledby="workspace-editor-title"
          @cancel.prevent="close()" @keydown.stop>
    <form @submit.prevent="save">
      <header>
        <h2 id="workspace-editor-title">编辑工作区</h2>
        <button type="button" class="icon-button" aria-label="关闭编辑工作区"
                :disabled="busy" @click="close()"><Icon name="close" /></button>
      </header>

      <label class="workspace-editor-label">
        工作区名称<input ref="field" v-model="name" aria-label="工作区名称" maxlength="80" :disabled="busy" required autofocus />
      </label>
      <div class="directory-field">
        <span>当前文件夹</span>
        <p class="workspace-editor-folder directory-path"><Icon name="folder" /><span>{{ currentPath }}</span></p>
      </div>
      <div v-if="choice && choice.path !== currentPath" class="directory-field">
        <span>保存后使用</span>
        <p class="workspace-editor-folder directory-path"><Icon name="folder" /><span>{{ choice.path }}</span></p>
        <small>已有会话保存在原工作区目录。</small>
      </div>
      <button ref="picker" type="button" class="pick-directory" :disabled="!ready || busy" @click="pickDirectory">
        <Icon name="folder-open" />{{ picking ? '正在选择文件夹…' : '重新选择文件夹' }}
      </button>
      <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
      <footer>
        <button type="button" :disabled="busy" @click="close()">取消</button>
        <button type="submit" class="workspace-save" :disabled="!canSave">{{ saving ? '正在保存…' : '保存' }}</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.directory-field { display: grid; gap: 6px; margin: 13px 0 9px; min-width: 0; color: #c1ccdc; font-size: 13px; }
.directory-path { margin: 0; padding: 8px 10px; border-radius: 7px; border: 1px solid #383d46; background: #202329; }
.directory-field small { color: #aeb8c8; font-size: 12px; }
.pick-directory { display: inline-flex; align-items: center; gap: 7px; padding: 6px 9px; border-color: #444850; background: #30333a; font-size: 13px; }
.sidebar-error { margin: 9px 0 0; }
</style>
