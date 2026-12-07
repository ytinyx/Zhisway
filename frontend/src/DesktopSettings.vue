<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import ConnectorSettings from './ConnectorSettings.vue'
import Icon from './Icon.vue'
import ModelProviderSettings from './ModelProviderSettings.vue'
import RuntimeLogsPane from './RuntimeLogsPane.vue'
import SessionManagementDialog from './SessionManagementDialog.vue'
import type { ChangeSession, Run, SessionDetail, SessionRow } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{
  ready: boolean; workspaces: PresentedWorkspace[]; workspaceId: string; changeSession: ChangeSession;
  detail?: SessionDetail | null; activity?: Run | null;
}>()
const emit = defineEmits<{ close: []; 'models-changed': [] }>()
const sections = [
  { id: 'models', label: '模型', icon: 'database', description: '管理模型供应商，并选择默认用于聊天的模型。' },
  { id: 'connectors', label: '连接器', icon: 'link', description: '管理聊天中可用的工具、MCP 服务和技能。' },
  { id: 'logs', label: '运行日志', icon: 'doc', description: '' },
  { id: 'archived', label: '已归档会话', icon: 'archive', description: '恢复后，会话将回到所属工作区。' },
] as const
const section = ref<typeof sections[number]['id']>('models')
const currentSection = computed(() => sections.find(item => item.id === section.value) ?? sections[0])
const workspaceLabel = computed(() => props.workspaces.find(item => item.id === props.workspaceId)?.label)
const saving = ref(false)
const dialog = ref<HTMLDialogElement>()
const heading = ref<HTMLHeadingElement>()
const status = ref<HTMLElement>()
const actionError = ref<HTMLElement>()
const query = ref('')
const archives = ref<Record<string, SessionRow[]>>({})
const failed = ref(0)
const loading = ref(false)
const restoring = ref('')
const removal = ref<{ workspace: PresentedWorkspace; session: SessionRow } | null>(null)
const notice = ref('')
const error = ref('')
let loadRevision = 0
let removalTrigger: HTMLButtonElement | null = null

const search = computed(() => query.value.trim().toLowerCase())
const busy = computed(() => saving.value || !!restoring.value || !!removal.value)
const hasArchives = computed(() => Object.values(archives.value).some(rows => rows.length > 0))
const groups = computed(() => props.workspaces.flatMap(workspace => {
  const rows = archives.value[workspace.id] ?? []
  const matches = search.value ? rows.filter(row => row.title.toLowerCase().includes(search.value)) : rows
  return matches.length ? [{ workspace, rows: matches }] : []
}))
const rowKey = (workspace: PresentedWorkspace, row: SessionRow) => workspace.id + '/' + row.session_id

async function loadArchived() {
  if (!props.ready) return
  const revision = ++loadRevision
  const workspaces = props.workspaces.slice()
  loading.value = true
  error.value = ''
  const results = await Promise.allSettled(workspaces.map(({ id }) => window.zhisway.listSessions(id, true)))
  if (revision !== loadRevision) return

  const next: Record<string, SessionRow[]> = {}
  let failures = 0
  results.forEach((result, index) => {
    if (result.status === 'fulfilled' && result.value.ok) next[workspaces[index].id] = result.value.value
    else failures++
  })
  archives.value = next
  failed.value = failures
  loading.value = false
}

async function restore(workspace: PresentedWorkspace, row: SessionRow) {
  if (!props.ready || loading.value || restoring.value || removal.value) return
  restoring.value = rowKey(workspace, row)
  notice.value = ''
  error.value = ''
  try {
    const result = await props.changeSession(workspace.id, row.session_id, { archived: false })
    if (!result.ok) {
      error.value = result.message
      return
    }
    dropArchiveRow(workspace.id, row.session_id)
    notice.value = `已恢复「${row.title}」到「${workspace.label}」。`
    await nextTick()
    status.value?.focus()
  } catch {
    error.value = '暂时无法恢复会话，请重试。'
  } finally {
    restoring.value = ''
    if (error.value) {
      await nextTick()
      actionError.value?.focus()
    }
  }
}

function dropArchiveRow(workspaceId: string, sessionId: string) {
  archives.value[workspaceId] = (archives.value[workspaceId] ?? []).filter(row => row.session_id !== sessionId)
  if (loading.value) void loadArchived()
}

function requestRemoval(workspace: PresentedWorkspace, session: SessionRow, event: MouseEvent) {
  if (!props.ready || loading.value || restoring.value || removal.value) return
  removalTrigger = event.currentTarget as HTMLButtonElement
  removal.value = { workspace, session }
}

function onRemoved() {
  if (!removal.value) return
  const { workspace, session } = removal.value
  dropArchiveRow(workspace.id, session.session_id)
  notice.value = `已移除「${session.title}」。`
  removalTrigger = null
}

async function closeRemoval() {
  const trigger = removalTrigger
  removalTrigger = null
  removal.value = null
  await nextTick()
  if (trigger?.isConnected && !trigger.disabled) trigger.focus()
  else status.value?.focus()
}

function close() {
  if (busy.value) return
  dialog.value?.close()
  emit('close')
}

async function chooseSection(value: typeof section.value) {
  if (busy.value) return
  section.value = value
  await nextTick()
  heading.value?.focus()
}

function clearSearchOnEscape(event: KeyboardEvent) {
  if (!query.value) return
  event.preventDefault()
  query.value = ''
}

watch([() => props.ready, () => props.workspaces.map(item => item.id).join(','), section], ([ready, , current]) => {
  if (ready && current === 'archived') void loadArchived()
  else {
    ++loadRevision
    loading.value = false
  }
}, { immediate: true })
onMounted(() => {
  dialog.value?.showModal()
  heading.value?.focus()
})
</script>

<template>
  <dialog ref="dialog" class="desktop-settings" aria-labelledby="settings-label"
          @cancel.prevent="close" @keydown.stop>
    <button type="button" class="settings-close" aria-label="关闭设置" title="关闭设置"
            :disabled="busy" @click="close"><Icon name="close" /></button>
    <aside class="settings-rail">
      <p id="settings-label" class="settings-caption">设置</p>
      <nav aria-label="设置分类">
        <button v-for="item in sections" :key="item.id" type="button" class="settings-category"
                :aria-current="section === item.id ? 'page' : undefined" :disabled="busy"
                @click="chooseSection(item.id)">
          <Icon :name="item.icon" />{{ item.label }}
        </button>
      </nav>
    </aside>
    <section class="settings-content" aria-labelledby="settings-page-title">
      <header class="settings-header">
        <h1 id="settings-page-title" ref="heading" tabindex="-1">{{ currentSection.label }}</h1>
        <p v-if="section === 'logs' && workspaceLabel">工作区 {{ workspaceLabel }}</p>
        <p v-else-if="currentSection.description">{{ currentSection.description }}</p>
      </header>
      <div v-if="section === 'models'" class="settings-body">
        <ModelProviderSettings :ready="ready" @busy-change="saving = $event" @changed="emit('models-changed')" />
      </div>
      <div v-else-if="section === 'connectors'" class="settings-body">
        <ConnectorSettings :ready="ready" :workspaces="workspaces" :workspace-id="workspaceId"
                           @busy-change="saving = $event" />
      </div>
      <RuntimeLogsPane v-else-if="section === 'logs'" :ready="ready" :workspace-id="workspaceId"
                       :detail="detail ?? null" :activity="activity ?? null" />
      <div v-else class="settings-body" :aria-busy="loading">
        <p ref="status" class="archive-note" role="status" tabindex="-1">{{ loading ? '正在读取已归档会话…' : notice }}</p>
        <p v-if="!ready" class="archive-note archive-error" role="alert">本机服务连接已中断，关闭设置后可重新连接。</p>
        <div v-else-if="failed && !loading" class="archive-failure">
          <p class="archive-note archive-error" role="alert">有 {{ failed }} 个工作区的归档会话暂时无法读取。</p>
          <button type="button" class="archive-action" :disabled="!!restoring" @click="loadArchived">重新加载</button>
        </div>
        <p v-if="error && ready" ref="actionError" class="archive-note archive-error" role="alert" tabindex="-1">{{ error }}</p>
        <input v-if="hasArchives" v-model="query" type="search" class="archive-search" aria-label="搜索已归档会话"
               placeholder="搜索会话标题" :disabled="!!restoring" @keydown.esc="clearSearchOnEscape" />
        <p v-if="ready && !loading && !groups.length && (!failed || hasArchives)" class="archive-note">
          {{ search ? '没有匹配的已归档会话。' : '暂无已归档会话。' }}
        </p>
        <section v-for="{ workspace, rows } in groups" :key="workspace.id" class="archive-group"
                 :aria-labelledby="'archived-workspace-' + workspace.id">
          <h2 :id="'archived-workspace-' + workspace.id" :title="workspace.path">
            <Icon name="folder" />{{ workspace.label }}
          </h2>
          <p v-if="workspaces.filter(item => item.label === workspace.label).length > 1" class="archive-path">{{ workspace.path }}</p>
          <ul class="archive-list">
            <li v-for="row in rows" :key="row.session_id">
              <span class="archive-title">{{ row.title }}</span>
              <div class="archive-actions">
                <button type="button" class="archive-action" :aria-label="'恢复会话：' + row.title"
                        :disabled="!ready || loading || !!restoring" @click="restore(workspace, row)">
                  {{ restoring === rowKey(workspace, row) ? '正在恢复…' : '恢复会话' }}
                </button>
                <button type="button" class="archive-action archive-remove" :aria-label="'移除会话：' + row.title"
                        :disabled="!ready || loading || !!restoring" @click="requestRemoval(workspace, row, $event)">移除</button>
              </div>
            </li>
          </ul>
        </section>
      </div>
    </section>
    <SessionManagementDialog v-if="removal" mode="remove" v-bind="removal" :change-session="changeSession"
                             @success="onRemoved" @close="closeRemoval" />
  </dialog>
</template>

<style scoped>
.desktop-settings {
  position: fixed;
  inset: 0;
  width: min(810px, calc(100vw - 44px));
  max-width: none;
  height: min(590px, calc(100dvh - 44px));
  max-height: none;
  margin: auto;
  padding: 0;
  overflow: hidden;
  border: 1px solid #ffffff19;
  border-radius: 22px;
  background: #292929;
  color: #edf0f5;
  box-shadow: 0 22px 65px #0009;
}
.desktop-settings::backdrop { background: #0009; }
.desktop-settings[open] { display: grid; grid-template-columns: 170px minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); }
.settings-close {
  position: absolute;
  z-index: 1;
  top: 15px;
  right: 15px;
  display: grid;
  width: 32px;
  height: 32px;
  place-items: center;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: #c0c7d2;
}
.settings-close:not(:disabled):hover { background: #ffffff0a; color: #fff; }
.settings-rail { padding: 20px 12px; }
.settings-caption { margin: 0 10px 19px; font-size: 17px; font-weight: 600; }
.settings-rail nav { display: grid; gap: 5px; }
.settings-category {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 10px 12px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: #edf0f5;
  font-size: 13px;
  text-align: left;
  white-space: nowrap;
}
.settings-category[aria-current='page'] { background: #414143; }
.settings-category:not(:disabled):not([aria-current]):hover { background: #ffffff09; }
.settings-category svg { stroke-width: 1.7; }
.settings-content { display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.settings-header { flex: 0 0 auto; padding: 20px 26px 14px; }
.settings-header h1 { margin: 0 36px 0 0; font-size: 22px; font-weight: 600; }
.settings-header h1:focus, .archive-note[tabindex]:focus { outline: none; }
.settings-header p { margin: 6px 32px 0 0; color: #b5bdcb; font-size: 13px; line-height: 1.55; overflow-wrap: anywhere; }
.settings-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 26px 24px;
  scrollbar-width: thin;
  scrollbar-color: #5d5d5d transparent;
}
.archive-note, .archive-path { margin: 0 0 12px; color: #b6bdc8; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.archive-note:empty { margin: 0; }
.archive-error { color: #efbfa3; }
.archive-failure { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; margin-bottom: 14px; }
.archive-failure p { margin: 0; }
.archive-search {
  display: block; width: 100%; min-height: 32px; padding: 4px 10px; margin: 0 0 16px;
  background: #202124; border: 1px solid #47494e; border-radius: 7px; font-size: 13px;
}
.archive-group + .archive-group { margin-top: 16px; }
.archive-group h2 { display: flex; align-items: center; gap: 7px; margin: 0 0 7px; color: #bfc5cf; font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.archive-group h2 svg { width: 15px; height: 15px; }
.archive-path { margin: 0 0 8px 22px; font-size: 12px; }
.archive-list { list-style: none; margin: 0; padding: 0; border: 1px solid #3d3f44; border-radius: 9px; }
.archive-list li { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 11px; }
.archive-list li + li { border-top: 1px solid #3d3f44; }
.archive-title { min-width: 0; overflow-wrap: anywhere; font-size: 14px; }
.archive-actions { display: flex; flex: none; gap: 6px; align-items: center; }
.archive-action { flex: none; min-height: 30px; padding: 4px 9px; border: 1px solid #494c53; background: #303237; font-size: 13px; white-space: nowrap; }
.archive-remove { border-color: transparent; background: transparent; color: #ffb6b2; }
@media (max-width: 600px) {
  .desktop-settings { width: calc(100vw - 20px); height: min(590px, calc(100dvh - 20px)); border-radius: 13px; }
  .desktop-settings[open] { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); }
  .settings-close { top: 12px; right: 12px; }
  .settings-rail {
    display: flex;
    align-items: center;
    gap: 14px;
    min-height: 58px;
    padding: 10px 52px 10px 16px;
    border-bottom: 1px solid var(--line);
  }
  .settings-caption { margin: 0; }
  .settings-rail nav { display: flex; flex-wrap: wrap; min-width: 0; }
  .settings-category { width: auto; padding: 7px 11px; }
  .settings-header { padding: 16px 14px 12px; }
  .settings-header p { margin-right: 0; }
  .settings-body { padding: 0 14px 18px; }
}
@media (max-width: 420px) {
  .settings-caption { display: none; }
  .settings-category { gap: 5px; padding: 7px 8px; }
}
</style>
