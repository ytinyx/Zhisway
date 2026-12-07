<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { McpServerInput, McpServerSetting } from './protocol'

const props = defineProps<{ ready: boolean; workspaceId: string }>()
const emit = defineEmits<{ 'busy-change': [busy: boolean] }>()
const rows = ref<McpServerSetting[]>([])
const loading = ref(false)
const saving = ref(false)
const editing = ref(false)
const enabling = ref<McpServerSetting>()
const editorName = ref<HTMLInputElement>()
const confirmEnable = ref<HTMLButtonElement>()
const addButton = ref<HTMLButtonElement>()
const notice = ref('')
const error = ref('')
const draft = ref({ name: '', transport: 'stdio' as McpServerInput['transport'], command: '', args: '', url: '' })
const available = computed(() => props.ready && !!props.workspaceId && !loading.value && !saving.value)
const canAdd = computed(() => available.value && !!draft.value.name.trim()
  && !!(draft.value.transport === 'stdio' ? draft.value.command.trim() : draft.value.url.trim()))
const sourceLabels = { user: '用户配置', project: '项目配置', desktop: '桌面设置' }
let version = 0
let switchTrigger: HTMLButtonElement | undefined

async function load() {
  const request = ++version
  enabling.value = undefined
  rows.value = []
  error.value = notice.value = ''
  loading.value = props.ready && !!props.workspaceId
  if (!loading.value) return
  try {
    const result = await window.zhisway.listMcpSettings(props.workspaceId)
    if (request !== version) return
    if (result.ok) rows.value = result.value
    else error.value = result.message
  } catch {
    if (request === version) error.value = '暂时无法读取 MCP 设置。'
  } finally {
    if (request === version) loading.value = false
  }
}

async function showEditor() {
  if (!available.value || enabling.value) return
  draft.value = { name: '', transport: 'stdio', command: '', args: '', url: '' }
  error.value = notice.value = ''
  editing.value = true
  await nextTick()
  editorName.value?.focus()
}

async function cancelEdit() {
  if (saving.value) return
  editing.value = false
  error.value = ''
  await nextTick()
  addButton.value?.focus()
}

async function cancelEnable() {
  if (saving.value) return
  enabling.value = undefined
  error.value = ''
  await nextTick()
  switchTrigger?.focus()
}

function handleEscape(event: KeyboardEvent) {
  if (!editing.value && !enabling.value) return
  event.preventDefault()
  if (editing.value) void cancelEdit()
  else void cancelEnable()
}

async function save(
  request: () => ReturnType<typeof window.zhisway.listMcpSettings>,
  message: string,
) {
  const revision = version
  saving.value = true
  emit('busy-change', true)
  error.value = notice.value = ''
  try {
    const result = await request()
    if (revision !== version) return false
    if (result.ok) {
      rows.value = result.value
      notice.value = message
      return true
    }
    error.value = result.message
  } catch {
    if (revision === version) error.value = '暂时无法保存 MCP 设置。'
  } finally {
    saving.value = false
    emit('busy-change', false)
  }
  return false
}

async function addServer() {
  if (!canAdd.value) return
  const { transport, name, command, args, url } = draft.value
  const input: McpServerInput = transport === 'stdio'
    ? { name: name.trim(), transport, command: command.trim(), args: args.split(/\r?\n/).filter(line => line !== '') }
    : { name: name.trim(), transport, url: url.trim() }
  if (await save(() => window.zhisway.addMcpServer(props.workspaceId, input), '已添加服务。可在当前工作区启用。')) {
    editing.value = false
    await nextTick()
    addButton.value?.focus()
  }
}

async function toggle(row: McpServerSetting, event: MouseEvent) {
  if (!available.value || editing.value || enabling.value) return
  if (row.enabled) {
    await save(() => window.zhisway.setMcpEnabled(props.workspaceId, row.name, false), '已停用服务。')
    return
  }
  switchTrigger = event.currentTarget as HTMLButtonElement
  error.value = notice.value = ''
  enabling.value = row
  await nextTick()
  confirmEnable.value?.focus()
}

async function enable() {
  if (!available.value || !enabling.value) return
  const { name, revision } = enabling.value
  if (await save(() => window.zhisway.setMcpEnabled(props.workspaceId, name, true, revision), '已启用服务，下次发送消息时生效。')) {
    enabling.value = undefined
    await nextTick()
    switchTrigger?.focus()
  }
}

watch([() => props.ready, () => props.workspaceId], () => {
  editing.value = false
  enabling.value = undefined
  void load()
}, { immediate: true })
onBeforeUnmount(() => { ++version })
</script>

<template>
  <div class="mcp-settings" :aria-busy="loading || saving" @keydown.esc="handleEscape">
    <p v-if="!ready" class="note error" role="alert">本机服务未连接。</p>
    <p v-else-if="!workspaceId" class="note">打开工作区后即可管理该工作区的 MCP 服务。</p>
    <template v-else>
      <div class="mcp-toolbar">
        <p class="note">服务按工作区启用。更改在下一次发送消息时生效。</p>
        <button class="action" type="button" :disabled="!available || editing" @click="load">刷新</button>
      </div>
      <p v-if="loading" class="note" role="status">正在读取 MCP 服务…</p>
      <p v-else-if="notice" class="note" role="status">{{ notice }}</p>
      <p v-if="error && !editing && !enabling" class="note error" role="alert">{{ error }}</p>
      <p v-if="!loading && !rows.length && !error" class="note empty">暂无 MCP 服务。</p>
      <ul v-if="rows.length" class="mcp-list" aria-label="MCP 服务">
        <li v-for="row in rows" :key="row.name" class="mcp-card">
          <div class="mcp-row">
            <div class="mcp-name">
              <h2>{{ row.name }}</h2>
              <span>{{ row.transport === 'stdio' ? 'stdio' : 'Streamable HTTP' }} · {{ sourceLabels[row.source] }}</span>
            </div>
            <button class="switch" type="button" role="switch" :aria-label="'启用 ' + row.name"
                    :aria-checked="row.enabled" :disabled="!available || editing || !!enabling"
                    @click="toggle(row, $event)">
              <span aria-hidden="true"></span>
            </button>
          </div>
          <div v-if="enabling?.name === row.name" class="enable-form">
            <h3>启用「{{ row.name }}」？</h3>
            <p class="note">
              {{ sourceLabels[row.source] }}<template v-if="row.target"> · <code>{{ row.target }}</code></template>
            </p>
            <p v-if="row.transport === 'stdio'" class="note">
              下次聊天会按此服务的配置运行本地命令。请确认你信任该服务及其启动命令。
            </p>
            <p v-else class="note">下次聊天会连接服务的配置地址并读取工具列表。</p>
            <p v-if="error" class="note error" role="alert">{{ error }}</p>
            <div class="actions">
              <button class="action" type="button" :disabled="saving" @click="cancelEnable">取消</button>
              <button ref="confirmEnable" class="action primary" type="button" :disabled="!available"
                      @click="enable">确认启用</button>
            </div>
          </div>
        </li>
      </ul>
      <button v-if="!editing" ref="addButton" class="add-service" type="button"
              :disabled="!available || !!enabling" @click="showEditor">
        <span aria-hidden="true">+</span> 添加 MCP 服务
      </button>
      <form v-else class="mcp-editor" aria-labelledby="mcp-editor-title" @submit.prevent="addServer">
        <h2 id="mcp-editor-title">添加 MCP 服务</h2>
        <fieldset :disabled="saving || !ready">
          <div class="field">
            <label for="mcp-service-name">服务名称</label>
            <input id="mcp-service-name" ref="editorName" v-model="draft.name" maxlength="48"
                   pattern="[A-Za-z0-9_\-]+" autocomplete="off" spellcheck="false" required />
          </div>
          <div class="field">
            <label for="mcp-transport">传输方式</label>
            <select id="mcp-transport" v-model="draft.transport">
              <option value="stdio">stdio</option>
              <option value="http">Streamable HTTP</option>
            </select>
          </div>
          <template v-if="draft.transport === 'stdio'">
            <div class="field">
              <label for="mcp-command">启动命令</label>
              <input id="mcp-command" v-model="draft.command" maxlength="4096"
                     autocomplete="off" spellcheck="false" required />
            </div>
            <div class="field">
              <label for="mcp-arguments">命令参数</label>
              <textarea id="mcp-arguments" v-model="draft.args" rows="3" maxlength="65536"
                        autocomplete="off" spellcheck="false" aria-describedby="mcp-argument-hint"></textarea>
              <p id="mcp-argument-hint" class="note">每行填写一个参数，保留参数内的空格。</p>
            </div>
          </template>
          <div v-else class="field">
            <label for="mcp-service-url">服务地址</label>
            <input id="mcp-service-url" v-model="draft.url" type="url" maxlength="2048"
                   autocomplete="off" spellcheck="false" required />
          </div>
          <p v-if="error" class="note error" role="alert">{{ error }}</p>
          <div class="actions">
            <button class="action" type="button" @click="cancelEdit">取消</button>
            <button class="action primary" type="submit" :disabled="!canAdd">
              {{ saving ? '正在保存…' : '保存服务' }}
            </button>
          </div>
        </fieldset>
      </form>
    </template>
  </div>
</template>

<style scoped>
.mcp-settings { font-size: 13px; }
.note { margin: 0; color: #b6bdc8; line-height: 1.55; overflow-wrap: anywhere; }
.error { color: #efbfa3; }
.mcp-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; }
.mcp-list { list-style: none; margin: 9px 0 0; padding: 0; }
.mcp-card { padding: 10px 12px; border: 1px solid #ffffff24; border-radius: 11px; }
.mcp-card + .mcp-card { margin-top: 8px; }
.mcp-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.mcp-name { min-width: 0; overflow-wrap: anywhere; }
.mcp-name span { color: #a7afbd; font-size: 12px; }
h2 { margin: 0 0 3px; font-size: 15px; font-weight: 600; }
h3 { margin: 0 0 5px; font-size: 14px; font-weight: 600; }
.empty { padding: 13px 0 4px; }
.switch {
  display: inline-flex; align-items: center; flex: none; width: 34px; height: 19px;
  padding: 2px; border: 1px solid #61646c; border-radius: 999px; background: #44464b;
}
.switch span { width: 13px; height: 13px; border-radius: 50%; background: #e4e7ed; }
.switch[aria-checked='true'] { justify-content: flex-end; border-color: #76aa8c; background: #76aa8c; }
.switch[aria-checked='true'] span { background: #202820; }
.action {
  min-height: 32px; padding: 5px 11px; border: 1px solid #555; border-radius: 8px;
  background: #ffffff08; color: #edf0f5; white-space: nowrap;
}
.action.primary { border-color: #ddd; background: #ddd; color: #222; }
.action:not(:disabled):hover, .add-service:not(:disabled):hover { filter: brightness(1.15); }
.action:disabled, .add-service:disabled, .switch:disabled { opacity: .55; }
.add-service {
  display: flex; align-items: center; justify-content: center; gap: 7px;
  width: 100%; min-height: 43px; margin-top: 10px; border: 1px dashed #666;
  border-radius: 12px; background: transparent; color: #d9dce3;
}
.add-service span { font-size: 17px; line-height: 1; }
.enable-form { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--line); }
.mcp-editor { margin-top: 12px; padding: 14px; border: 1px solid var(--line); border-radius: 11px; background: #303030; }
fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
.field { min-width: 0; margin-top: 11px; }
.field label { display: block; margin-bottom: 6px; }
.field :is(input, select, textarea) {
  width: 100%; min-width: 0; min-height: 38px; padding: 7px 10px;
  border: 1px solid #585858; border-radius: 8px; background: #202020; color: inherit; font: inherit;
}
.field textarea { resize: vertical; }
.field .note { margin-top: 4px; font-size: 12px; }
.actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 12px; }
.mcp-settings :is(button, input, select, textarea):focus-visible {
  outline: 2px solid #bfcce2; outline-offset: 2px;
}
</style>
