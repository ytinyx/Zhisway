<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { FileCheckpoint, FileRewindPreview } from './protocol'

type Result<T> = { ok: true; value: T } | { ok: false; message: string }
const props = defineProps<{
  listCheckpoints: () => Promise<Result<FileCheckpoint[]>>
  previewRewind: (checkpointId: string) => Promise<Result<FileRewindPreview>>
  applyRewind: (previewId: string) => Promise<{ ok: true } | { ok: false; message: string }>
  disabledReason: string
}>()
const emit = defineEmits<{ close: []; success: [] }>()
const dialog = ref<HTMLDialogElement>()
const checkpoints = ref<FileCheckpoint[]>([])
const checkpointId = ref('')
const preview = ref<FileRewindPreview>()
const phase = ref<'loading' | 'ready' | 'previewing' | 'applying'>('loading')
const error = ref('')
const canPreview = computed(() => phase.value === 'ready' && !!checkpointId.value && !props.disabledReason)
const pendingMessage = computed(() => ({ loading: '正在读取检查点…', ready: '', previewing: '正在校验文件并生成预览…', applying: '正在回退文件…' })[phase.value])
const formatDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
let disposed = false

function close() {
  if (phase.value === 'applying') return
  dialog.value?.close()
  emit('close')
}

async function load() {
  const response = await props.listCheckpoints().catch(() => null)
  if (disposed) return
  phase.value = 'ready'
  if (response?.ok) {
    checkpoints.value = response.value
    checkpointId.value = response.value[0]?.id ?? ''
  } else error.value = response?.message ?? '暂时无法读取检查点，请重试。'
}

async function prepare() {
  if (!canPreview.value) return
  phase.value = 'previewing'
  preview.value = undefined
  error.value = ''
  const response = await props.previewRewind(checkpointId.value).catch(() => null)
  if (disposed) return
  phase.value = 'ready'
  if (response?.ok) preview.value = response.value
  else error.value = response?.message ?? '暂时无法预览，请重试。'
}

async function confirm() {
  if (!canPreview.value || !preview.value?.changes.length) return
  phase.value = 'applying'
  error.value = ''
  const response = await props.applyRewind(preview.value.preview_id).catch(() => null)
  if (disposed) return
  phase.value = 'ready'
  if (response?.ok) {
    dialog.value?.close()
    emit('success')
    return
  }
  preview.value = undefined
  error.value = response?.message ?? '暂时无法确认回退结果，请重新预览。'
}

watch(checkpointId, () => {
  preview.value = undefined
  error.value = ''
})
onMounted(() => {
  dialog.value?.showModal()
  void load()
})
onBeforeUnmount(() => { disposed = true })
</script>

<template>
  <dialog ref="dialog" class="workspace-editor file-rewind-dialog" aria-labelledby="file-rewind-title"
          aria-describedby="file-rewind-description" @cancel.prevent="close" @keydown.stop>
    <form @submit.prevent>
      <header>
        <h2 id="file-rewind-title">回退文件</h2>
        <button type="button" class="icon-button" aria-label="关闭" :disabled="phase === 'applying'" @click="close"><Icon name="close" /></button>
      </header>
      <p id="file-rewind-description" class="session-editor-description">
        将此会话记录的文件改动恢复至所选检查点。对话记录会保留。
      </p>
      <label v-if="checkpoints.length" class="workspace-editor-label">
        检查点
        <select v-model="checkpointId" :disabled="phase !== 'ready'">
          <option v-for="checkpoint in checkpoints" :key="checkpoint.id" :value="checkpoint.id">
            {{ checkpoint.label || '会话检查点' }} · {{ formatDate.format(checkpoint.timestamp * 1000) }}
          </option>
        </select>
      </label>
      <p v-if="pendingMessage" class="rewind-message" role="status">{{ pendingMessage }}</p>
      <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
      <p v-else-if="disabledReason" class="rewind-message" role="status">{{ disabledReason }}</p>
      <p v-else-if="phase === 'ready' && !checkpoints.length" class="rewind-message">没有可用的文件检查点。</p>
      <section v-if="preview" class="rewind-preview" aria-label="回退预览">
        <p v-if="!preview.changes.length" class="rewind-message" role="status">所选检查点没有待回退的文件改动。</p>
        <ul v-else aria-label="将要回退的文件">
          <li v-for="(file, index) in preview.changes" :key="index">
            <span :class="file.action">{{ file.action === 'remove' ? '移除' : '恢复' }}</span>
            <code>{{ file.path }}</code>
          </li>
        </ul>
      </section>
      <footer>
        <button type="button" autofocus :disabled="phase === 'applying'" @click="close">取消</button>
        <button type="button" :disabled="!canPreview" @click="prepare">预览回退</button>
        <button v-if="preview?.changes.length" type="button" class="workspace-save"
                :disabled="!canPreview" @click="confirm">确认回退</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.file-rewind-dialog { width: min(520px, calc(100vw - 32px)); }
select { width: 100%; min-width: 0; min-height: 36px; padding: 5px 9px; background: #1c222b; border-color: #424e60; }
.rewind-message { color: #aeb9cb; font-size: 13px; }
.rewind-preview ul { margin: 12px 0 0; max-height: 38vh; overflow-y: auto; padding: 4px 10px; list-style: none; border: 1px solid #3a424f; border-radius: 7px; background: #20242c; }
.rewind-preview li { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 12px; padding: 7px 0; font-size: 12px; }
.rewind-preview li + li { border-top: 1px solid #373d48; }
.rewind-preview code { overflow-wrap: anywhere; }
.rewind-preview .restore { color: #a9d0bb; }
.rewind-preview .remove { color: #e3abaa; }
</style>
