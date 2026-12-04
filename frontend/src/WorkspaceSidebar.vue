<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, type CSSProperties } from 'vue'
import Icon from './Icon.vue'
import SessionManagementDialog from './SessionManagementDialog.vue'
import WorkspaceRemovalDialog from './WorkspaceRemovalDialog.vue'
import WorkspaceEditDialog from './WorkspaceEditDialog.vue'
import type { Active, ChangeSession, EditWorkspace, RemoveWorkspace, SessionRow } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{
  workspaces: PresentedWorkspace[]
  rows: Record<string, SessionRow[]>
  selectedWorkspace: string
  selectedSession: string
  expandedWorkspace: string
  active: Active | null
  ready: boolean
  changeSession: ChangeSession
  removeWorkspace: RemoveWorkspace
  editWorkspace: EditWorkspace
}>()
const emit = defineEmits<{
  pick: []
  expand: [workspace: string]
  select: [workspace: string, session?: string]
  togglePin: [workspace: PresentedWorkspace]
}>()

type SidebarOverlay = {
  kind: 'preview' | 'menu'
  workspace: PresentedWorkspace
  anchor: HTMLElement
  session?: SessionRow
}
type SessionDialog = {
  mode: 'rename' | 'delete'
  workspace: PresentedWorkspace
  session: SessionRow
}
const searchOpen = ref(false)
const query = ref('')
const search = computed(() => query.value.trim().toLowerCase())
const listedWorkspaces = computed(() => search.value
  ? props.workspaces.filter(item => visibleSessions(item.id).length > 0)
  : props.workspaces)
const overlay = shallowRef<SidebarOverlay | null>(null)
const flyout = ref<HTMLDivElement>()
const position = ref<CSSProperties>({ left: '0px', top: '0px', visibility: 'hidden' })
const editing = shallowRef<PresentedWorkspace | null>(null)
const sessionDialog = shallowRef<SessionDialog | null>(null)
const workspaceToRemove = shallowRef<PresentedWorkspace | null>(null)
const pickButton = ref<HTMLButtonElement>()
const searchButton = ref<HTMLButtonElement>()
const searchField = ref<HTMLInputElement>()
const error = ref('')
const notice = ref('')
const archiving = ref(false)
let previewTimer: ReturnType<typeof setTimeout> | undefined
let editTrigger: HTMLElement | undefined
let dialogTrigger: HTMLElement | undefined

function visibleSessions(id: string) {
  const sessions = props.rows[id] ?? []
  return search.value ? sessions.filter(session => session.title.toLowerCase().includes(search.value)) : sessions
}

function showActivePlaceholder(id: string) {
  return props.active?.workspace_id === id
    && !props.rows[id]?.some(row => row.session_id === props.active?.session_id)
    && !search.value
}

const relativeTime = new Intl.RelativeTimeFormat('zh-CN', { numeric: 'auto' })

function activityLabel(row: SessionRow) {
  if (!row.modified_at) return ''
  const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - row.modified_at))
  if (elapsed < 60) return '刚刚'
  if (elapsed < 3600) return relativeTime.format(-Math.floor(elapsed / 60), 'minute')
  if (elapsed < 86400) return relativeTime.format(-Math.floor(elapsed / 3600), 'hour')
  return relativeTime.format(-Math.floor(elapsed / 86400), 'day')
}

function dismiss(restoreFocus = false) {
  clearTimeout(previewTimer)
  const anchor = overlay.value?.anchor
  overlay.value = null
  if (restoreFocus && anchor?.isConnected) anchor.focus()
}

async function toggleSearch() {
  dismiss()
  searchOpen.value = !searchOpen.value
  if (!searchOpen.value) {
    query.value = ''
    searchButton.value?.focus()
    return
  }
  await nextTick()
  searchField.value?.focus()
}

function closeSearchOnEscape(event: KeyboardEvent) {
  if (!searchOpen.value) return
  event.stopPropagation()
  if (event.isComposing) return
  event.preventDefault()
  void toggleSearch()
}

function clearPreview() {
  clearTimeout(previewTimer)
  if (overlay.value?.kind === 'preview') overlay.value = null
}

async function openOverlay(next: SidebarOverlay) {
  if (!next.anchor.isConnected) return
  position.value = { left: '0px', top: '0px', visibility: 'hidden' }
  overlay.value = next
  await nextTick()
  if (overlay.value !== next || !flyout.value) return
  const anchor = next.anchor.getBoundingClientRect()
  const sidebar = next.anchor.closest('.workspace-sidebar')?.getBoundingClientRect()
  const box = flyout.value.getBoundingClientRect()
  const menu = next.kind === 'menu'
  const sessionMenu = menu && !!next.session
  const beside = (sidebar?.right ?? anchor.right) + 12
  const fitsBeside = beside + box.width <= innerWidth - 10
  const x = fitsBeside ? beside : anchor.right - box.width
  const rowTop = next.anchor.closest('.workspace-row')?.getBoundingClientRect().top ?? anchor.top
  const below = anchor.bottom + (sessionMenu ? 3 : 7)
  const fallbackTop = sessionMenu && below + box.height > innerHeight - 8 ? anchor.top - box.height - 3 : below
  const y = fitsBeside ? rowTop : fallbackTop
  position.value = {
    left: Math.max(8, Math.min(x, innerWidth - box.width - 8)) + 'px',
    top: Math.max(8, Math.min(y, innerHeight - box.height - 8)) + 'px',
    visibility: 'visible',
  }
  if (menu) {
    await nextTick()
    if (overlay.value === next) flyout.value?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus()
  }
}

function preview(event: PointerEvent | FocusEvent, workspace: PresentedWorkspace, session?: SessionRow) {
  if (editing.value || sessionDialog.value || workspaceToRemove.value || overlay.value?.kind === 'menu') return
  const anchor = event.currentTarget as HTMLElement
  if (event instanceof PointerEvent && event.pointerType === 'touch') return
  if (event instanceof FocusEvent && !anchor.matches(':focus-visible')) return
  clearPreview()
  previewTimer = setTimeout(() => {
    void openOverlay({ kind: 'preview', workspace, anchor, session })
  }, 210)
}

function closePreviewOnEscape(event: KeyboardEvent) {
  if (overlay.value?.kind !== 'preview') return
  event.stopPropagation()
  dismiss()
}

function describedBy(workspace: PresentedWorkspace, session?: SessionRow) {
  return overlay.value?.kind === 'preview'
    && overlay.value.workspace.id === workspace.id && overlay.value.session?.session_id === session?.session_id
    ? 'sidebar-row-preview' : undefined
}

function toggleMenu(event: MouseEvent, workspace: PresentedWorkspace, session?: SessionRow) {
  const anchor = event.currentTarget as HTMLElement
  if (overlay.value?.kind === 'menu' && overlay.value.anchor === anchor) {
    dismiss(true)
    return
  }
  dismiss()
  error.value = ''
  notice.value = ''
  void openOverlay({ kind: 'menu', workspace, anchor, session })
}

function closeWhenOutside(event: PointerEvent) {
  const target = event.target
  if (!(target instanceof Node) || !overlay.value) return
  if (!overlay.value.anchor.contains(target) && !flyout.value?.contains(target)) dismiss()
}

function navigateMenu(event: KeyboardEvent) {
  if (event.key === 'Escape' || event.key === 'Tab') {
    event.stopPropagation()
    if (event.key === 'Escape') event.preventDefault()
    dismiss(true)
    return
  }
  if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
  const entries = Array.from(flyout.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])
  if (!entries.length) return
  const current = entries.findIndex(node => node === document.activeElement)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? entries.length - 1
    : (current + (event.key === 'ArrowUp' ? -1 : 1) + entries.length) % entries.length
  event.preventDefault()
  entries[next].focus()
}

function select(workspace: string, session?: string) {
  dismiss()
  emit('select', workspace, session)
}

function toggleWorkspace(id: string) {
  dismiss()
  emit('expand', props.expandedWorkspace === id ? '' : id)
}

function requestWorkspaceRemoval(workspace: PresentedWorkspace) {
  if (!props.ready || props.active?.workspace_id === workspace.id) return
  dialogTrigger = overlay.value?.anchor
  dismiss()
  workspaceToRemove.value = workspace
}

function workspaceRemoved() {
  if (workspaceToRemove.value) notice.value = `已从侧栏移除「${workspaceToRemove.value.label}」。`
}

async function closeWorkspaceRemoval() {
  workspaceToRemove.value = null
  const trigger = dialogTrigger
  dialogTrigger = undefined
  await nextTick()
  if (trigger?.isConnected) trigger.focus()
  else pickButton.value?.focus()
}

function sessionRunning(workspace: PresentedWorkspace, session: SessionRow) {
  return props.active?.workspace_id === workspace.id && props.active.session_id === session.session_id
}

async function restoreActionFocus(workspace: string, anchor?: HTMLElement) {
  await nextTick()
  const fallback = document.getElementById('workspace-sessions-' + workspace)
    ?.closest('section')?.querySelector<HTMLButtonElement>('.project')
  const searchControl = searchOpen.value ? searchField.value : searchButton.value
  const target = anchor?.isConnected && anchor.offsetParent ? anchor : fallback ?? searchControl
  target?.focus()
}

function showSessionDialog(mode: SessionDialog['mode'], workspace: PresentedWorkspace, session: SessionRow) {
  dialogTrigger = overlay.value?.anchor
  dismiss()
  sessionDialog.value = { mode, workspace, session }
}

function closeSessionDialog() {
  const workspace = sessionDialog.value?.workspace.id
  sessionDialog.value = null
  if (workspace) void restoreActionFocus(workspace, dialogTrigger)
  dialogTrigger = undefined
}

async function archiveSession(workspace: PresentedWorkspace, session: SessionRow) {
  if (archiving.value || sessionRunning(workspace, session)) return
  const anchor = overlay.value?.anchor
  dismiss()
  archiving.value = true
  try {
    const response = await props.changeSession(workspace.id, session.session_id, { archived: true })
    if (response.ok) notice.value = '会话已归档，可在「设置 → 已归档会话」恢复。'
    else error.value = response.message
  } catch {
    error.value = '暂时无法归档会话，请重试。'
  } finally {
    archiving.value = false
    if (document.activeElement === document.body) void restoreActionFocus(workspace.id, anchor)
  }
}

function pin(workspace: PresentedWorkspace) {
  emit('togglePin', workspace)
  dismiss(true)
}

async function openFolder(workspace: PresentedWorkspace) {
  dismiss(true)
  try {
    const response = await window.zhisway.openWorkspaceFolder(workspace.id)
    if (!response.ok) error.value = response.message
  } catch {
    error.value = '无法打开工作区文件夹。'
  }
}

function edit(workspace: PresentedWorkspace) {
  editTrigger = overlay.value?.anchor
  dismiss()
  editing.value = workspace
}

async function finishEdit(workspaceId?: string) {
  editing.value = null
  const trigger = editTrigger
  editTrigger = undefined
  await nextTick()
  if (trigger?.isConnected) trigger.focus()
  else if (workspaceId) {
    const replacement = document.getElementById('workspace-sessions-' + workspaceId)
      ?.closest('section')?.querySelector<HTMLButtonElement>('.workspace-more')
    ;(replacement ?? pickButton.value)?.focus()
  }
}

function dismissOnResize() { dismiss() }
onMounted(() => {
  document.addEventListener('pointerdown', closeWhenOutside)
  window.addEventListener('resize', dismissOnResize)
})
onBeforeUnmount(() => {
  clearTimeout(previewTimer)
  document.removeEventListener('pointerdown', closeWhenOutside)
  window.removeEventListener('resize', dismissOnResize)
})
</script>

<template>
  <div class="workspace-sidebar-content" @scroll.passive="dismiss()" @keydown.esc="closeSearchOnEscape">
    <header>
      <span>工作区</span>
      <div class="workspace-header-actions">
        <button ref="searchButton" class="icon-button" type="button" aria-label="搜索会话" title="搜索会话"
                aria-controls="workspace-session-search" :aria-expanded="searchOpen" @click="toggleSearch"><Icon name="search" /></button>
        <button ref="pickButton" class="icon-button" type="button" aria-label="打开工作区" title="打开工作区"
                :disabled="!ready" @click="emit('pick')"><Icon name="folder-add" /></button>
      </div>
    </header>
    <div v-show="searchOpen" id="workspace-session-search" class="workspace-search">
      <input ref="searchField" v-model="query" type="search" placeholder="搜索会话" aria-label="搜索会话" @input="dismiss()">
    </div>
    <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="workspace-search-label" role="status">{{ notice }}</p>
    <p v-if="search && !listedWorkspaces.length" class="workspace-search-label" role="status">未找到匹配会话</p>
    <section v-for="item in listedWorkspaces" :key="item.id">
      <div v-if="!search" class="workspace-row"
           :class="{ selected: !!selectedSession && item.id === selectedWorkspace, 'menu-open': overlay?.kind === 'menu' && !overlay.session && overlay.workspace.id === item.id }">
        <button type="button" class="project" :aria-current="selectedSession && item.id === selectedWorkspace ? 'true' : undefined"
                :aria-expanded="expandedWorkspace === item.id" :aria-controls="'workspace-sessions-' + item.id"
                :aria-describedby="describedBy(item)" @click="toggleWorkspace(item.id)"
                @pointerenter="preview($event, item)" @pointerleave="clearPreview" @focus="preview($event, item)" @blur="clearPreview"
                @keydown.esc="closePreviewOnEscape">
          <Icon :name="expandedWorkspace === item.id ? 'workspace-folder-open' : 'workspace-folder'" class="workspace-folder" />
          <span>{{ item.label }}</span><Icon v-if="item.pinned" class="workspace-pin" name="pin" />
        </button>
        <div class="workspace-actions">
          <button type="button" class="icon-button workspace-more" :aria-label="'工作区操作：' + item.label"
                  aria-haspopup="menu" :aria-expanded="overlay?.kind === 'menu' && !overlay.session && overlay.workspace.id === item.id"
                  @click="toggleMenu($event, item)"><Icon name="more" /></button>
          <button type="button" class="icon-button" :aria-label="'在' + item.label + '新建会话'" title="新建会话" @click="select(item.id)"><Icon name="chat-add" /></button>
        </div>
      </div>
      <p v-else class="workspace-search-label" :title="item.path">{{ item.label }}</p>
      <ul v-show="search || expandedWorkspace === item.id" :id="'workspace-sessions-' + item.id"
          :class="{ 'session-search-results': search }">
        <li v-for="row in visibleSessions(item.id)" :key="row.session_id" class="session-entry"
            :class="{ 'menu-open': overlay?.kind === 'menu' && overlay.workspace.id === item.id && overlay.session?.session_id === row.session_id }">
          <button type="button" class="session-row" :class="{ selected: item.id === selectedWorkspace && row.session_id === selectedSession }"
                  :aria-describedby="describedBy(item, row)" @click="select(item.id, row.session_id)"
                  @pointerenter="preview($event, item, row)" @pointerleave="clearPreview" @focus="preview($event, item, row)" @blur="clearPreview"
                  @keydown.esc="closePreviewOnEscape">
            <span>{{ row.title }}</span>
            <small v-if="active?.workspace_id === item.id && active.session_id === row.session_id"><i class="amber-dot" />{{ active.pending ? '待审批' : '运行中' }}</small>
          </button>
          <button type="button" class="icon-button session-more" :aria-label="'会话操作：' + row.title"
                  aria-haspopup="menu" :disabled="archiving"
                  :aria-expanded="overlay?.kind === 'menu' && overlay.workspace.id === item.id && overlay.session?.session_id === row.session_id"
                  @click="toggleMenu($event, item, row)"><Icon name="more" /></button>
        </li>
        <li v-if="showActivePlaceholder(item.id)">
          <button type="button" class="session-row" @click="select(item.id, active?.session_id)"><span>新会话</span><small><i class="amber-dot" />{{ active?.pending ? '待审批' : '运行中' }}</small></button>
        </li>
      </ul>
    </section>
  </div>

  <div v-if="overlay" ref="flyout" class="sidebar-flyout" :class="[overlay.kind, { 'session-menu': overlay.kind === 'menu' && overlay.session }]" :style="position"
       :id="overlay.kind === 'preview' ? 'sidebar-row-preview' : undefined" :data-sidebar-overlay="overlay.kind"
       :role="overlay.kind === 'preview' ? 'tooltip' : 'menu'" @keydown="overlay.kind === 'menu' && navigateMenu($event)">
    <template v-if="overlay.kind === 'preview'">
      <div class="sidebar-preview-title">
        <Icon :name="overlay.session ? 'chat' : 'folder'" />
        <strong>{{ overlay.session?.title ?? overlay.workspace.label }}</strong>
      </div>
      <template v-if="overlay.session">
        <div class="sidebar-preview-meta">
          <span class="sidebar-preview-workspace"><Icon name="folder" /><span>{{ overlay.workspace.label }}</span></span>
          <span>{{ activityLabel(overlay.session) }}</span>
        </div>
        <div v-if="overlay.session.model" class="sidebar-preview-model">{{ overlay.session.model }}</div>
      </template>
      <template v-else>
        <div class="sidebar-preview-count"><Icon name="chat" />{{ rows[overlay.workspace.id]?.length ?? 0 }} 个会话</div>
        <div class="sidebar-preview-path"><Icon name="folder-open" /><span>{{ overlay.workspace.path }}</span></div>
      </template>
    </template>
    <template v-else-if="overlay.session">
      <button type="button" role="menuitem" tabindex="-1" @click="showSessionDialog('rename', overlay.workspace, overlay.session)"><Icon name="edit" />重命名</button>
      <button type="button" role="menuitem" tabindex="-1" :disabled="sessionRunning(overlay.workspace, overlay.session)"
              @click="archiveSession(overlay.workspace, overlay.session)"><Icon name="archive" />归档</button>
      <button type="button" role="menuitem" tabindex="-1" class="session-menu-delete" :disabled="sessionRunning(overlay.workspace, overlay.session)"
              @click="showSessionDialog('delete', overlay.workspace, overlay.session)"><Icon name="trash" />删除</button>
    </template>
    <template v-else>
      <button type="button" role="menuitem" tabindex="-1" @click="pin(overlay.workspace)"><Icon name="pin" />{{ overlay.workspace.pinned ? '取消置顶' : '置顶工作区' }}</button>
      <button type="button" role="menuitem" tabindex="-1" @click="edit(overlay.workspace)"><Icon name="edit" />编辑工作区</button>
      <div class="sidebar-menu-separator" role="separator" />
      <button type="button" role="menuitem" tabindex="-1" @click="openFolder(overlay.workspace)"><Icon name="folder-open" />在资源管理器中打开</button>
      <div class="sidebar-menu-separator" role="separator" />
      <button type="button" role="menuitem" tabindex="-1" class="sidebar-menu-danger"
              :disabled="!ready || active?.workspace_id === overlay.workspace.id"
              @click="requestWorkspaceRemoval(overlay.workspace)"><Icon name="trash" />移除工作区</button>
    </template>
  </div>

  <SessionManagementDialog v-if="sessionDialog" v-bind="sessionDialog" :change-session="changeSession" @close="closeSessionDialog" />
  <WorkspaceRemovalDialog v-if="workspaceToRemove" :workspace="workspaceToRemove" :remove-workspace="removeWorkspace"
                          @removed="workspaceRemoved" @close="closeWorkspaceRemoval" />

  <WorkspaceEditDialog v-if="editing" :workspace="editing" :ready="ready" :edit-workspace="editWorkspace" @close="finishEdit" />
</template>
