<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { ToolSetting } from './protocol'

const props = defineProps<{ ready: boolean }>()
const emit = defineEmits<{ 'busy-change': [busy: boolean] }>()
const items = ref<ToolSetting[]>([])
const expanded = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
let loadVersion = 0

const toolNames: Record<string, string> = {
  read_file: '读取文件',
  glob: '按名称查找文件',
  grep: '搜索文件内容',
  edit_file: '编辑文件',
  write_file: '写入文件',
  bash: '运行命令',
}
const categories = [
  { id: 'read', title: '读取与搜索' },
  { id: 'write', title: '文件修改' },
  { id: 'command', title: '命令执行' },
] as const
const groups = computed(() => categories.map(category => ({
  ...category,
  tools: items.value.filter(tool => tool.category === category.id),
})).filter(group => group.tools.length))

async function load() {
  const version = ++loadVersion
  items.value = []
  error.value = ''
  loading.value = props.ready
  if (!props.ready) return
  try {
    const result = await window.zhisway.listToolSettings()
    if (version !== loadVersion) return
    if (result.ok) items.value = result.value
    else error.value = result.message
  } catch {
    if (version === loadVersion) error.value = '暂时无法读取工具设置。'
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

async function toggle(tool: ToolSetting) {
  if (!props.ready || loading.value || saving.value) return
  const version = loadVersion
  saving.value = true
  emit('busy-change', true)
  error.value = ''
  try {
    const result = await window.zhisway.setToolEnabled(tool.name, !tool.enabled)
    if (version !== loadVersion) return
    if (result.ok) items.value = result.value
    else error.value = result.message
  } catch {
    if (version === loadVersion) error.value = '暂时无法保存工具设置。'
  } finally {
    saving.value = false
    emit('busy-change', false)
  }
}

watch(() => props.ready, () => void load(), { immediate: true })
onBeforeUnmount(() => { loadVersion++ })
</script>

<template>
  <div class="tool-settings" :aria-busy="loading || saving">
    <p v-if="!ready" class="tool-note" role="alert">本机服务未连接。</p>
    <p v-else-if="loading" class="tool-note" role="status">正在读取工具设置…</p>
    <div v-if="error" class="tool-feedback">
      <p class="tool-note tool-error" role="alert">{{ error }}</p>
      <button v-if="!items.length" type="button" class="tool-retry" :disabled="!ready" @click="load">重新加载</button>
    </div>
    <section v-for="group in groups" :key="group.id" class="tool-group"
             :aria-labelledby="'tool-group-' + group.id">
      <h2 :id="'tool-group-' + group.id">{{ group.title }}</h2>
      <ul class="tool-list">
        <li v-for="tool in group.tools" :key="tool.name" class="tool-row">
          <div class="tool-controls">
            <button type="button" class="tool-label" :aria-expanded="expanded === tool.name"
                    :aria-controls="'tool-details-' + tool.name" :title="tool.name"
                    @click="expanded = expanded === tool.name ? '' : tool.name">
              <span>{{ toolNames[tool.name] ?? tool.name }}</span>
              <Icon name="down" />
            </button>
            <button type="button" role="switch" class="tool-switch" :aria-checked="tool.enabled"
                    :aria-label="toolNames[tool.name] ?? tool.name" :disabled="!ready || saving" @click="toggle(tool)">
              <span aria-hidden="true"></span>
            </button>
          </div>
          <div v-show="expanded === tool.name" :id="'tool-details-' + tool.name" class="tool-details">
            <code>{{ tool.name }}</code>
            <p>{{ tool.description }}</p>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.tool-note { margin: 0; color: #b6bdc8; font-size: 13px; line-height: 1.5; }
.tool-error { color: #efbfa3; }
.tool-feedback { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0 0 12px; }
.tool-retry { padding: 5px 9px; font-size: 12px; }
.tool-group + .tool-group { margin-top: 16px; }
.tool-group h2 { margin: 0 0 7px; color: #bec6d2; font-size: 13px; font-weight: 600; }
.tool-list { list-style: none; padding: 0; margin: 0; border: 1px solid #ffffff19; border-radius: 10px; }
.tool-row + .tool-row { border-top: 1px solid #ffffff14; }
.tool-controls { display: flex; align-items: center; gap: 8px; min-height: 41px; padding: 3px 10px 3px 4px; }
.tool-label {
  display: flex; align-items: center; justify-content: space-between; flex: 1; gap: 6px; min-width: 0;
  padding: 7px 8px; border: 0; background: transparent; color: inherit; text-align: left; font-size: 13px;
  overflow-wrap: anywhere;
}
.tool-label:hover { background: #ffffff0a; }
.tool-label svg { flex: none; width: 13px; height: 13px; color: #a7afbd; }
.tool-label[aria-expanded='true'] svg { transform: rotate(180deg); }
.tool-switch {
  display: inline-flex; align-items: center; flex: none; width: 34px; height: 19px;
  padding: 2px; border: 1px solid #61646c; border-radius: 999px; background: #44464b;
}
.tool-switch span { width: 13px; height: 13px; border-radius: 50%; background: #e4e7ed; }
.tool-switch[aria-checked='true'] { justify-content: flex-end; border-color: #76aa8c; background: #76aa8c; }
.tool-switch[aria-checked='true'] span { background: #202820; }
.tool-label:focus-visible, .tool-switch:focus-visible { outline: 2px solid #bfcce2; outline-offset: 2px; }
.tool-switch:disabled { opacity: .55; }
.tool-details { margin: 0 12px 10px; font-size: 12px; color: #b6bdc8; overflow-wrap: anywhere; }
.tool-details code { color: #d6dce8; }
.tool-details p { margin: 3px 0 0; line-height: 1.5; }
</style>
