<script setup lang="ts">
import { computed, reactive, useId, watch } from 'vue'
import { groupChanges } from './changeDirectories'
import Icon from './Icon.vue'
import type { FileChange } from './protocol'

const props = defineProps<{ changes: FileChange[]; selectedKey: string }>()
const emit = defineEmits<{ select: [key: string] }>()
const grouped = computed(() => groupChanges(props.changes))
const openFolders = reactive(new Map<string, boolean>())
const prefix = useId()
const sections = computed(() => [
  { key: 'root', folder: '', files: grouped.value.rootFiles },
  ...grouped.value.folders.map(({ path, files }) => ({ key: 'folder-' + path, folder: path, files })),
  { key: 'single', folder: '', files: grouped.value.singleFiles },
])

watch(grouped, ({ folders }) => {
  const currentFolders = new Set(folders.map(folder => folder.path))
  for (const key of openFolders.keys()) {
    if (!currentFolders.has(key)) openFolders.delete(key)
  }
  for (const folder of folders) {
    if (!openFolders.has(folder.path)) {
      openFolders.set(folder.path, folder.files.some(({ file }) => file.key === props.selectedKey))
    }
  }
}, { immediate: true })
watch(() => props.selectedKey, key => {
  const folder = grouped.value.folders.find(({ files }) => files.some(({ file }) => file.key === key))
  if (folder) openFolders.set(folder.path, true)
})
const anyOpen = computed(() => [...openFolders.values()].includes(true))

function toggleAll() {
  const expand = !anyOpen.value
  for (const path of openFolders.keys()) openFolders.set(path, expand)
}

function fileLabel(file: FileChange) {
  const labels = [file.path, file.kind === 'added' ? '新增' : '修改']
  if (file.added) labels.push(`增加 ${file.added} 行`)
  if (file.removed) labels.push(`删除 ${file.removed} 行`)
  return labels.join(' · ')
}
</script>

<template>
  <div class="change-list">
    <div v-if="grouped.folders.length" class="change-list-tools">
      <button type="button" class="directory-toggle" @click="toggleAll">{{ anyOpen ? '收起目录' : '展开目录' }}</button>
    </div>
    <div class="changed-files" role="group" aria-label="本轮已写入的文件">
      <template v-for="(section, index) in sections" :key="section.key">
        <button v-if="section.folder" type="button" class="file-folder"
                :aria-label="section.folder + ' ' + section.files.length + ' 个文件'"
                :aria-controls="prefix + '-folder-' + index" :aria-expanded="openFolders.get(section.folder)"
                @click="openFolders.set(section.folder, !openFolders.get(section.folder))">
          <Icon class="folder-chevron" :name="openFolders.get(section.folder) ? 'down' : 'right'" />
          <Icon class="folder-icon" name="folder" />
          <span class="folder-path" :title="section.folder">{{ section.folder }}</span>
          <span class="folder-total">{{ section.files.length }}</span>
        </button>
        <div v-show="!section.folder || openFolders.get(section.folder)"
             :id="section.folder ? prefix + '-folder-' + index : undefined">
          <button v-for="{ file, name, parent } in section.files" :key="file.key" type="button"
                  class="actual-file" :class="{ 'folder-child': section.folder, 'new-file': file.kind === 'added' }"
                  :aria-label="fileLabel(file)" :aria-pressed="selectedKey === file.key"
                  @click="emit('select', file.key)">
            <Icon class="file-icon" :name="file.kind === 'added' ? 'doc-add' : 'doc'" />
            <span class="changed-path" :title="file.path">
              <span class="file-name">{{ name }}</span>
              <small v-if="!section.folder && parent" class="file-parent">{{ parent }}</small>
            </span>
            <span class="line-counts change-counts" aria-hidden="true">
              <i v-if="file.added" class="added">+{{ file.added }}</i>
              <i v-if="file.removed" class="removed">−{{ file.removed }}</i>
            </span>
          </button>
        </div>
      </template>
    </div>
  </div>
</template>
