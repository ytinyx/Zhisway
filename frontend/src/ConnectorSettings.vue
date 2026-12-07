<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import LocalToolSettings from './LocalToolSettings.vue'
import McpConnectorSettings from './McpConnectorSettings.vue'
import SkillConnectorSettings from './SkillConnectorSettings.vue'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{ ready: boolean; workspaces: PresentedWorkspace[]; workspaceId: string }>()
const emit = defineEmits<{ 'busy-change': [busy: boolean] }>()
const tabs = [
  { id: 'local', label: '本地工具' },
  { id: 'mcp', label: 'MCP' },
  { id: 'skills', label: '技能' },
] as const
type ConnectorTab = typeof tabs[number]['id']
const tab = ref<ConnectorTab>('local')
const workspace = ref('')
const busy = ref(false)
const tabList = ref<HTMLElement>()
const tabIndex = computed(() => tabs.findIndex(item => item.id === tab.value))

watch(() => props.workspaces, items => {
  if (items.some(item => item.id === workspace.value)) return
  workspace.value = items.find(item => item.id === props.workspaceId)?.id ?? items[0]?.id ?? ''
}, { immediate: true })

function setBusy(value: boolean) {
  busy.value = value
  emit('busy-change', value)
}

async function navigate(event: KeyboardEvent) {
  if (busy.value) return
  const index = tabIndex.value
  const last = tabs.length - 1
  const next = {
    ArrowRight: index === last ? 0 : index + 1,
    ArrowLeft: index === 0 ? last : index - 1,
    Home: 0,
    End: last,
  }[event.key]
  if (next === undefined) return
  event.preventDefault()
  tab.value = tabs[next].id
  await nextTick()
  tabList.value?.querySelector<HTMLButtonElement>('[aria-selected=true]')?.focus()
}
</script>

<template>
  <div ref="tabList" class="connector-tabs" role="tablist" aria-label="连接器类别" @keydown="navigate">
    <button v-for="item in tabs" :id="'connector-tab-' + item.id" :key="item.id" type="button" role="tab"
            :aria-controls="'connector-panel-' + item.id" :aria-selected="tab === item.id"
            :tabindex="tab === item.id ? 0 : -1" :disabled="busy" @click="tab = item.id">
      {{ item.label }}
    </button>
  </div>
  <section :id="'connector-panel-' + tab" role="tabpanel" :aria-labelledby="'connector-tab-' + tab">
    <label v-if="tab !== 'local' && workspaces.length" class="connector-workspace">
      <span>工作区</span>
      <select v-model="workspace" :disabled="busy">
        <option v-for="item in workspaces" :key="item.id" :value="item.id" :title="item.path">
          {{ workspaces.filter(other => other.label === item.label).length > 1 ? `${item.label} · ${item.path}` : item.label }}
        </option>
      </select>
    </label>
    <LocalToolSettings v-if="tab === 'local'" :ready="ready" @busy-change="setBusy" />
    <McpConnectorSettings v-else-if="tab === 'mcp'" :ready="ready" :workspace-id="workspace" @busy-change="setBusy" />
    <SkillConnectorSettings v-else :ready="ready" :workspace-id="workspace" @busy-change="setBusy" />
  </section>
</template>

<style scoped>
.connector-tabs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-bottom: 17px;
  padding-bottom: 10px;
  border-bottom: 1px solid #ffffff13;
}
.connector-tabs button {
  min-height: 32px;
  padding: 5px 12px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: #bfc5d0;
  font-size: 13px;
}
.connector-tabs button[aria-selected='true'] { background: #414143; color: #f5f6fa; }
.connector-tabs button:not([aria-selected='true'], :disabled):hover { background: #ffffff0a; color: #f5f6fa; }
.connector-workspace {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 13px;
  color: #d6dbe4;
  font-size: 13px;
}
.connector-workspace span { flex: 0 0 auto; }
.connector-workspace select {
  min-width: 0;
  max-width: 100%;
  min-height: 32px;
  padding: 4px 8px;
  border: 1px solid #494a50;
  border-radius: 7px;
  background: #232324;
  color: #f0f2f6;
}
</style>
