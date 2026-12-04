<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import Icon from './Icon.vue'
import type { Workspace, WorkspaceFileEntry } from './protocol'

const props = defineProps<{ workspace: Workspace }>()
const directory = ref('')
const entries = shallowRef<WorkspaceFileEntry[]>([])
const truncated = ref(false)
const loading = ref(false)
const error = ref('')
const viewport = ref<HTMLElement>()
let revision = 0

const breadcrumbs = computed(() => {
  const root = { name: props.workspace.name, path: '' }
  if (!directory.value) return [root]
  const parts = directory.value.split('/')
  return [root, ...parts.map((name, index) => ({ name, path: parts.slice(0, index + 1).join('/') }))]
})

async function load(path: string, focusList = false) {
  const id = props.workspace.id
  const request = ++revision
  const current = () => request === revision && id === props.workspace.id
  directory.value = path
  entries.value = []
  truncated.value = false
  error.value = ''
  loading.value = true
  viewport.value?.scrollTo({ top: 0 })
  if (focusList) viewport.value?.focus({ preventScroll: true })

  try {
    const response = await window.zhisway.listWorkspaceFiles(id, path)
    if (!current()) return
    if (response.ok) {
      entries.value = response.value.entries
      truncated.value = response.value.truncated
    } else error.value = response.message
  } catch {
    if (current()) error.value = '暂时无法读取目录，请刷新重试。'
  } finally {
    if (current()) loading.value = false
  }
}

watch(() => props.workspace.id, () => { void load('') }, { immediate: true })
onBeforeUnmount(() => { revision++ })
</script>

<template>
  <section class="workspace-files" aria-label="工作区文件">
    <header class="files-toolbar">
      <nav class="files-path" aria-label="当前目录">
        <ol>
          <li v-for="(crumb, index) in breadcrumbs" :key="crumb.path">
            <Icon v-if="index === 0" name="folder-open" />
            <Icon v-else class="files-crumb-separator" name="right" />
            <span v-if="index === breadcrumbs.length - 1" aria-current="location" :title="crumb.path || workspace.path">{{ crumb.name }}</span>
            <button v-else type="button" class="files-crumb" :title="crumb.path || workspace.path" @click="load(crumb.path, true)">{{ crumb.name }}</button>
          </li>
        </ol>
      </nav>
      <button type="button" class="files-refresh" aria-label="刷新文件列表" :aria-disabled="loading" @click="!loading && load(directory)">刷新</button>
    </header>

    <div ref="viewport" class="files-viewport" :aria-busy="loading" tabindex="0">
      <p v-if="loading" class="files-message" role="status">正在读取目录…</p>
      <p v-else-if="error" class="files-message files-error" role="alert">{{ error }}</p>
      <p v-else-if="!entries.length" class="files-message" role="status">此目录没有可显示的文件。</p>
      <ul v-else class="files-list" aria-label="目录条目">
        <li v-for="entry in entries" :key="entry.path">
          <button v-if="entry.directory" type="button" class="files-row files-directory" :title="entry.path"
                  @click="load(entry.path, true)">
            <Icon name="folder" />
            <span>{{ entry.name }}</span>
            <Icon class="files-forward" name="right" />
          </button>
          <span v-else class="files-row" :title="entry.path">
            <Icon name="doc" />
            <span>{{ entry.name }}</span>
          </span>
        </li>
      </ul>
      <p v-if="truncated" class="files-message" role="status">此目录只显示部分条目。</p>
    </div>
  </section>
</template>

<style scoped>
.workspace-files {
  display: flex; flex: 1 1 auto; flex-direction: column; min-width: 0; min-height: 0;
  color: #dce2ed; background: #1b1e25;
}
.files-toolbar {
  flex: none; display: flex; align-items: center; gap: 8px; min-height: 42px;
  padding: 5px 12px; border-bottom: 1px solid #323741; background: #22262e;
}
.files-path { flex: 1; min-width: 0; overflow-x: auto; scrollbar-width: thin; }
.files-path ol { display: flex; align-items: center; gap: 3px; width: max-content; margin: 0; padding: 0; list-style: none; }
.files-path li { display: flex; align-items: center; gap: 4px; font-size: 13px; }
.files-path svg { flex: none; width: 14px; height: 14px; color: #a0afc8; }
.files-path .files-crumb-separator { width: 11px; height: 11px; color: #8994a7; }
.files-path li > span, .files-crumb { max-width: 18ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.files-crumb, .files-refresh {
  padding: 3px 5px; border: 0; border-radius: 5px; background: transparent; color: #aebbd1; font-size: 13px;
}
.files-refresh { flex: none; }
.files-refresh[aria-disabled='true'] { cursor: default; opacity: .55; }
.files-crumb:is(:hover, :focus-visible), .files-refresh:not([aria-disabled='true']):is(:hover, :focus-visible) {
  color: #ebf1fd; background: #384251;
}
.files-viewport { flex: 1; min-height: 0; padding: 7px 8px; overflow: auto; }
.files-viewport:focus-visible { outline: 1px solid #8396b6; outline-offset: -2px; }
.files-list { margin: 0; padding: 0; list-style: none; }
.files-row {
  display: flex; align-items: center; gap: 8px; width: 100%; min-width: 0; padding: 7px 9px;
  border: 0; border-radius: 7px; background: transparent; color: inherit; text-align: start; font-size: 13px;
}
.files-row > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.files-row svg { flex: none; width: 14px; height: 14px; color: #a0afc8; }
.files-row .files-forward { margin-inline-start: auto; color: #8794aa; }
.files-directory:is(:hover, :focus-visible) { background: #303845; }
.files-message { margin: 8px 5px; color: #b6c0d0; font-size: 12px; overflow-wrap: anywhere; }
.files-error { color: #ecc4a0; }
</style>
