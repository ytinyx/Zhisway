<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, type CSSProperties } from 'vue'
import Icon from './Icon.vue'
import type { Active, SessionRow } from './protocol'
import type { PresentedWorkspace } from './workspacePresentation'

const props = defineProps<{
  workspaces: PresentedWorkspace[]
  rows: Record<string, SessionRow[]>
  selectedWorkspace: string
  selectedSession: string
  expandedWorkspace: string
  active: Active | null
  ready: boolean
}>()
const emit = defineEmits<{
  pick: []
  expand: [workspace: string]
  select: [workspace: string, session?: string]
  togglePin: [workspace: PresentedWorkspace]
  rename: [workspace: PresentedWorkspace, label: string]
}>()

type SidebarOverlay = {
  kind: 'preview' | 'menu'
  workspace: PresentedWorkspace
  anchor: HTMLElement
  session?: SessionRow
}
const query = ref('')
const search = computed(() => query.value.trim().toLowerCase())
const listedWorkspaces = computed(() => search.value
  ? props.workspaces.filter(item => visibleSessions(item.id).length > 0)
  : props.workspaces)
const overlay = shallowRef<SidebarOverlay | null>(null)
const flyout = ref<HTMLDivElement>()
const position = ref<CSSProperties>({ left: '0px', top: '0px', visibility: 'hidden' })
const editing = shallowRef<PresentedWorkspace | null>(null)
const editor = ref<HTMLDialogElement>()
const field = ref<HTMLInputElement>()
const draftName = ref('')
const error = ref('')
let previewTimer: ReturnType<typeof setTimeout> | undefined
let editTrigger: HTMLElement | undefined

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
  const beside = (sidebar?.right ?? anchor.right) + 12
  const fitsBeside = beside + box.width <= innerWidth - 10
  const x = fitsBeside ? beside : anchor.right - box.width
  const rowTop = next.anchor.closest('.workspace-row')?.getBoundingClientRect().top ?? anchor.top
  const y = fitsBeside ? rowTop : anchor.bottom + 7
  position.value = {
    left: Math.max(8, Math.min(x, innerWidth - box.width - 8)) + 'px',
    top: Math.max(8, Math.min(y, innerHeight - box.height - 8)) + 'px',
    visibility: 'visible',
  }
  if (menu) {
    await nextTick()
    if (overlay.value === next) flyout.value?.querySelector('button')?.focus()
  }
}

function preview(event: PointerEvent | FocusEvent, workspace: PresentedWorkspace, session?: SessionRow) {
  if (editing.value || overlay.value?.kind === 'menu') return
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

function toggleMenu(event: MouseEvent, workspace: PresentedWorkspace) {
  const anchor = event.currentTarget as HTMLElement
  if (overlay.value?.kind === 'menu' && overlay.value.workspace.id === workspace.id) {
    dismiss(true)
    return
  }
  dismiss()
  error.value = ''
  void openOverlay({ kind: 'menu', workspace, anchor })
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
  const entries = Array.from(flyout.value?.querySelectorAll<HTMLButtonElement>('button') ?? [])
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

async function edit(workspace: PresentedWorkspace) {
  editTrigger = overlay.value?.anchor
  dismiss()
  editing.value = workspace
  draftName.value = workspace.label
  await nextTick()
  editor.value?.showModal()
  field.value?.select()
}

function finishEdit() {
  editor.value?.close()
  editing.value = null
  if (editTrigger?.isConnected) editTrigger.focus()
  editTrigger = undefined
}

function saveName() {
  if (!editing.value || !draftName.value.trim()) return
  emit('rename', editing.value, draftName.value)
  finishEdit()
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
  <div class="workspace-sidebar-content" @scroll.passive="dismiss()">
    <header><span>工作区</span><button class="icon-button" type="button" aria-label="打开工作区" title="打开工作区" :disabled="!ready" @click="emit('pick')"><Icon name="plus" /></button></header>
    <div class="search"><Icon name="search" /><input v-model="query" type="search" placeholder="搜索会话" aria-label="搜索会话" @input="dismiss()"></div>
    <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
    <p v-if="search && !listedWorkspaces.length" class="workspace-search-label" role="status">未找到匹配会话</p>
    <section v-for="item in listedWorkspaces" :key="item.id">
      <div v-if="!search" class="workspace-row"
           :class="{ selected: !!selectedSession && item.id === selectedWorkspace, 'menu-open': overlay?.kind === 'menu' && overlay.workspace.id === item.id }">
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
                  aria-haspopup="menu" :aria-expanded="overlay?.kind === 'menu' && overlay.workspace.id === item.id"
                  @click="toggleMenu($event, item)"><Icon name="more" /></button>
          <button type="button" class="icon-button" :aria-label="'在' + item.label + '新建会话'" title="新建会话" @click="select(item.id)"><Icon name="compose" /></button>
        </div>
      </div>
      <p v-else class="workspace-search-label" :title="item.path">{{ item.label }}</p>
      <ul v-show="search || expandedWorkspace === item.id" :id="'workspace-sessions-' + item.id">
        <li v-for="row in visibleSessions(item.id)" :key="row.session_id">
          <button type="button" class="session-row" :class="{ selected: item.id === selectedWorkspace && row.session_id === selectedSession }"
                  :aria-describedby="describedBy(item, row)" @click="select(item.id, row.session_id)"
                  @pointerenter="preview($event, item, row)" @pointerleave="clearPreview" @focus="preview($event, item, row)" @blur="clearPreview"
                  @keydown.esc="closePreviewOnEscape">
            <span>{{ row.title }}</span>
            <small v-if="active?.workspace_id === item.id && active.session_id === row.session_id"><i class="amber-dot" />{{ active.pending ? '待审批' : '运行中' }}</small>
          </button>
        </li>
        <li v-if="showActivePlaceholder(item.id)">
          <button type="button" class="session-row" @click="select(item.id, active?.session_id)"><span>新会话</span><small><i class="amber-dot" />{{ active?.pending ? '待审批' : '运行中' }}</small></button>
        </li>
      </ul>
    </section>
  </div>

  <div v-if="overlay" ref="flyout" class="sidebar-flyout" :class="overlay.kind" :style="position"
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
    <template v-else>
      <button type="button" role="menuitem" tabindex="-1" @click="select(overlay.workspace.id)"><Icon name="compose" />新建会话</button>
      <button type="button" role="menuitem" tabindex="-1" @click="pin(overlay.workspace)"><Icon name="pin" />{{ overlay.workspace.pinned ? '取消置顶' : '置顶工作区' }}</button>
      <button type="button" role="menuitem" tabindex="-1" @click="edit(overlay.workspace)"><Icon name="edit" />编辑工作区</button>
      <div class="sidebar-menu-separator" role="separator" />
      <button type="button" role="menuitem" tabindex="-1" @click="openFolder(overlay.workspace)"><Icon name="folder-open" />在资源管理器中打开</button>
    </template>
  </div>

  <dialog v-if="editing" ref="editor" class="workspace-editor" aria-labelledby="workspace-editor-title"
          @cancel.prevent="finishEdit" @keydown.esc.stop>
    <form @submit.prevent="saveName">
      <header><h2 id="workspace-editor-title">编辑工作区</h2><button type="button" class="icon-button" aria-label="关闭编辑工作区" @click="finishEdit"><Icon name="close" /></button></header>
      <label class="workspace-editor-label">工作区名称<input ref="field" v-model="draftName" aria-label="工作区名称" maxlength="80" required autofocus /></label>
      <div class="workspace-editor-folder"><Icon name="folder" /><span>{{ editing.path }}</span></div>
      <footer><button type="button" @click="finishEdit">取消</button><button type="submit" class="workspace-save" :disabled="!draftName.trim()">保存</button></footer>
    </form>
  </dialog>
</template>
