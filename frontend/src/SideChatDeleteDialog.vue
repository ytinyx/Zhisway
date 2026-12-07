<script setup lang="ts">
import { onMounted, ref } from 'vue'

const props = defineProps<{ title: string; blockedReason: string; busy: boolean }>()
const emit = defineEmits<{ cancel: []; confirm: [] }>()
const dialog = ref<HTMLDialogElement>()

function cancel() {
  if (!props.busy) emit('cancel')
}

onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" class="workspace-editor session-editor" aria-labelledby="side-delete-title"
          aria-describedby="side-delete-description" @cancel.prevent="cancel" @keydown.stop>
    <form @submit.prevent="emit('confirm')">
      <header><h2 id="side-delete-title">删除侧边会话</h2></header>
      <p id="side-delete-description" class="session-editor-description">
        关闭此标签页会删除侧边会话「{{ title }}」和其中的消息。删除后无法恢复。
      </p>
      <p v-if="blockedReason" class="sidebar-error" role="status">{{ blockedReason }}</p>
      <footer>
        <button type="button" :disabled="busy" autofocus @click="cancel">取消</button>
        <button type="submit" class="session-delete" :disabled="busy || !!blockedReason">确认删除</button>
      </footer>
    </form>
  </dialog>
</template>
