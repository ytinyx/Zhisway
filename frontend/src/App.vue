<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import ReviewPane from './ReviewPane.vue'
import FileRewindDialog from './FileRewindDialog.vue'
import ApprovalCard from './ApprovalCard.vue'
import ProcessDetails from './ProcessDetails.vue'
import MarkdownReply from './MarkdownReply.vue'
import PaneResizeHandle from './PaneResizeHandle.vue'
import WorkspaceSidebar from './WorkspaceSidebar.vue'
import DesktopSettings from './DesktopSettings.vue'
import SubagentDialog from './SubagentDialog.vue'
import SideChatPane from './SideChatPane.vue'
import SideChatDeleteDialog from './SideChatDeleteDialog.vue'
import AgentTeamsDialog from './AgentTeamsDialog.vue'
import ComposerModelPicker from './ComposerModelPicker.vue'
import ComposerPermissionPicker from './ComposerPermissionPicker.vue'
import ComposerSkillPicker from './ComposerSkillPicker.vue'
import ConversationUsageBar from './ConversationUsageBar.vue'
import DesktopCommandDialog from './DesktopCommandDialog.vue'
import { composerSkillListId, composerSkillOptionId, parseComposerCommand, useComposerSkills } from './composerSkills'
import { useWorkspacePresentation } from './workspacePresentation'
import { usePaneSize } from './paneSizePreference'
import { resolvePaneWidths } from './paneWidths'
import { useDesktop } from './useDesktop'
import { useSideChats } from './useSideChats'
import { useWorkspaceTabs } from './workspaceTabs'
import { proposedDiff } from './fileDiff'
import { groupProcess, timeline } from './timeline'
import type { Decision, EditWorkspace, SubagentLaunch, SubagentTask } from './protocol'
import mark from '../../docs/superpowers/sprint-15-桌面版基础/品牌素材/银色标志.png'
import wordmark from '../../docs/superpowers/sprint-15-桌面版基础/品牌素材/手写字标.png'

const commandDialog = ref<'status' | 'resume' | null>(null)
const {
  workspaces, rows, wid, sid, detail, run, activity, submittingApproval, teamApprovalCount, active, sideActive, ready, connecting, reconnecting,
  error, submitBusy, archiveUnsaved, workspace, draft, model, reasoning, permissionMode, viewKey, viewRevision, runningHere,
  runningElsewhere, bootstrap, pick, reload, refreshModels, send, sendSubagent, retrySubagent, openSession, removeWorkspace, replaceWorkspaceDirectory, changeSession, approve, stop, retryDraft,
  listFileCheckpoints, previewFileRewind, applyFileRewind, ensureSideChatParent, refreshRuntime, readRows,
} = useDesktop(() => !input.value?.value && !settingsOpen.value && !rewindOpen.value && !subagentOpen.value && !teamOpen.value && !commandDialog.value && !sideChatDelete.value)
const sideChats = useSideChats({
  parent: () => ({ workspaceId: wid.value, sessionId: sid.value }),
  viewRevision: () => viewRevision.value,
  model: () => workspace.value?.models.find(item => item.id === model.value),
  mode: () => permissionMode.value,
  ready: () => ready.value,
  active: () => sideActive.value,
  blocked: () => !ready.value,
  ensureParent: ensureSideChatParent,
  refreshRuntime,
  refreshSessions: readRows,
})
const {
  opened: sideChatOpen, branches: sideChatBranches, selected: sideChatSelection, detail: sideChatDetail,
  run: sideChatRun, draft: sideChatDraft, loading: sideChatLoading, approving: sideChatApproving,
  busy: sideChatBusy, running: sideChatRunning, error: sideChatError, unsaved: sideChatUnsaved,
  runningElsewhere: sideChatRunningElsewhere,
} = sideChats
const sideChatBlockedReason = computed(() => {
  if (!ready.value) return '本机服务未连接。'
  if (sideChatRunningElsewhere.value) return '另一条侧边会话正在回复。'
  if (!sideChatSelection.value && detail.value?.archived) return '请先恢复已归档会话。'
  if (!sideChatSelection.value && model.value < 0) return '请先在聊天输入区选择可用模型。'
  return ''
})
const width = ref(innerWidth)
const sidebar = ref(innerWidth > 760)
const expandedWorkspace = ref<string | null>(null)
const chat = ref<HTMLElement>()
const composer = ref<HTMLElement>()
const composerHeight = ref(0)
const input = ref<HTMLTextAreaElement>()
const composerComposing = ref(false)
const composerWorkspacePath = computed(() => workspace.value?.operation_path)
const composerSkillScope = computed(() => {
  const path = composerWorkspacePath.value
  if (ready.value && path) return { workspaceId: wid.value, viewKey: viewKey.value, path }
})
const { focused: composerFocused, options: skillOptions, active: activeSkill, move: moveSkill, dismiss: dismissSkills } =
  useComposerSkills(draft, composerSkillScope, id => window.zhisway.listSkillSettings(id))
const skillPickerActive = computed(() => composerComposing.value ? undefined : activeSkill.value)
const composerCommand = computed(() => parseComposerCommand(draft.value))
const localCommand = computed(() => {
  const command = composerCommand.value
  return command?.name === 'compact' ? undefined : command
})
const commandNotice = ref('')
const sendDisabled = computed(() => {
  if (runningHere.value) return run.value?.status === 'stopping'
  if (localCommand.value) return false
  return !draft.value.trim() || model.value < 0 || submitBusy.value || runningElsewhere.value || !ready.value
})
const permissionLabels = {
  default: '默认权限', acceptEdits: '接受编辑', plan: '计划模式', bypassPermissions: '跳过常规确认',
}
const conversationStats = computed(() => run.value?.stats ?? detail.value?.stats)
const desktopCommandStatus = computed(() => {
  const current = runningHere.value ? run.value : null
  const selected = workspace.value?.models.find(item => item.id === model.value)
  let running = '空闲'
  if (!ready.value) running = '本机服务未连接'
  else if (current?.status === 'stopping') running = '正在停止'
  else if (runningElsewhere.value) running = '其他会话运行中'
  else if (current || active.value) running = current?.pending.length || active.value?.pending ? '等待审批' : '运行中'
  else if (submitBusy.value) running = '正在提交'
  return {
    model: selected?.model || current?.model || '未选择模型',
    mode: permissionLabels[current?.mode ?? permissionMode.value],
    directory: detail.value?.operation_path || workspace.value?.operation_path || '',
    running,
    stats: conversationStats.value,
  }
})
const sidebarButton = ref<HTMLButtonElement>()
const settingsTrigger = ref<HTMLButtonElement>()
const settingsOpen = ref(false)
let settingsOpener: HTMLButtonElement | undefined
const subagentTrigger = ref<HTMLButtonElement>()
const subagentOpen = ref(false)
const teamTrigger = ref<HTMLButtonElement>()
const teamOpen = ref(false)
let teamOpener: HTMLButtonElement | undefined
const subagentSeed = ref<SubagentLaunch | null>(null)
const subagentUseOriginal = ref(false)
const recentSubagents = ref(new Map<string, SubagentTask>())
let subagentOpener: HTMLButtonElement | undefined
const follow = ref(true)
const reviewId = ref('')
const panel = useWorkspaceTabs()
const { tabs: rightTabs, selected: activeRightTab, visible: rightOpen } = panel
const reviewTab = computed(() => rightTabs.value.find(tab => tab.id === activeRightTab.value)?.kind)
const sideChatVisible = computed(() => rightOpen.value && reviewTab.value === 'side-chat')
const sideChatDelete = ref<{ tabId: string; branchId: string; title: string; view: string }>()
const sideChatDeleteBlockedReason = computed(() => {
  if (!ready.value) return '本机服务未连接。'
  const activeBranch = sideActive.value?.workspace_id === wid.value &&
    sideActive.value?.session_id === sideChatDelete.value?.branchId
  return sideChatRunning.value || activeBranch ? '请先停止侧边回复，再删除会话。' : ''
})
let sideChatDeleteTrigger: HTMLElement | undefined
const { size: sidebarWidth, save: saveSidebarWidth } = usePaneSize('sidebar-width')
const { size: reviewWidth, save: saveReviewWidth, reset: resetReviewWidth } = usePaneSize('review-width')
const { size: chatWidth, save: saveChatWidth, reset: resetChatWidth } = usePaneSize('chat-content-width')
const workspacePresentation = useWorkspacePresentation()
const presentedWorkspaces = computed(() => workspacePresentation.present(workspaces.value))
const subagentTask = computed(() => activity.value?.subagent ?? recentSubagents.value.get(viewKey.value))
const subagentCommonDisabledReason = computed(() => {
  if (detail.value?.archived) return '请先恢复已归档会话。'
  if (model.value < 0) return '请先在聊天输入区选择可用模型。'
  return ''
})
const subagentDisabledReason = computed(() => subagentCommonDisabledReason.value ||
  (runningHere.value || runningElsewhere.value ? '当前回合结束后可派发新任务。' : ''))
const teamDisabledReason = computed(() => detail.value?.archived ? '请先恢复已归档会话。' : '')
watch(() => activity.value?.subagent, task => {
  const current = activity.value
  if (!current || !task) return
  const key = current.workspace_id + '/' + current.session_id
  const tasks = recentSubagents.value
  tasks.delete(key)
  tasks.set(key, task)
  if (tasks.size > 64) tasks.delete(tasks.keys().next().value!)
})
const displayedExpansion = computed(() => {
  if (expandedWorkspace.value === '') return ''
  const expanded = workspaces.value.find(item => item.id === expandedWorkspace.value)
  return expanded?.id ?? workspace.value?.id ?? presentedWorkspaces.value[0]?.id ?? ''
})
const fittedReviewWidth = ref<number>()
const paneWidths = computed(() => resolvePaneWidths({
  viewport: width.value,
  sidebarVisible: sidebar.value,
  reviewVisible: rightOpen.value,
  sidebarWidth: sidebarWidth.value,
  reviewWidth: fittedReviewWidth.value ?? reviewWidth.value,
}))
const activeApproval = computed(() => run.value?.pending[0])
const pendingDiff = computed(() => proposedDiff(activeApproval.value))
const pendingTotals = computed(() => activeApproval.value?.name === 'edit_file' && !pendingDiff.value?.alignmentLimited
  ? pendingDiff.value ?? undefined : undefined)
const changes = computed(() => activity.value?.changes ?? [])
const changesAvailable = computed(() => !!activity.value || !detail.value?.history.length)
const rewindOpen = ref(false)
const rewindNotice = ref('')
const rewindAvailable = computed(() => !!sid.value && detail.value?.id === sid.value && !detail.value.archived)
const rewindDisabledReason = computed(() => {
  if (!ready.value) return '连接本机服务后可回退文件。'
  if (active.value || sideActive.value || runningHere.value || submitBusy.value) return '当前回合结束后可回退文件。'
  if (permissionMode.value === 'plan') return '切换权限模式后可回退文件。'
  if (!detail.value?.saved || archiveUnsaved.value) return '会话保存后可回退文件。'
  return ''
})
let rewindTrigger: HTMLButtonElement | undefined
let reviewTrigger: HTMLElement | null = null
let followDecision = ''
const scrollPositions = new Map<string, number>()
let pendingScroll: string | null = null
const items = computed(() => timeline(detail.value?.history ?? [], run.value, activity.value))
const visibleItems = computed(() => groupProcess(
  run.value?.operation === 'compact' ? items.value
    : items.value.filter(item => item.type !== 'notice' || item.text !== run.value?.message),
))
const review = computed(() => {
  const id = reviewId.value || activeApproval.value?.id
  if (!id) return null
  const row = items.value.find(item => item.type === 'tool' && item.approval?.id === id)
  return row?.type === 'tool' ? row : null
})
const reviewingActive = computed(() => !!activeApproval.value && review.value?.approval?.id === activeApproval.value.id)
const reviewDiff = computed(() => reviewTab.value !== 'request' ? null
  : reviewingActive.value ? pendingDiff.value : proposedDiff(review.value?.approval))
const narrow = computed(() => paneWidths.value.narrow)
const overlay = computed(() => paneWidths.value.overlay)
const chatSizing = computed(() => {
  const panes = paneWidths.value
  const side = sidebar.value && !panes.narrow ? panes.sidebar.width : 0
  const review = rightOpen.value && !panes.overlay ? panes.review.width : 0
  const max = Math.max(0, Math.floor(width.value - side - review - 48))
  const min = Math.min(280, max)
  return { min, max, width: Math.min(max, Math.max(min, chatWidth.value ?? 820)) }
})
const title = computed(() => rows.value[wid.value]?.find(row => row.session_id === sid.value)?.title
  ?? detail.value?.title ?? (run.value?.timeline.find(item => item.type === 'user.message')?.text?.slice(0, 50) || '新会话'))
const prompts = [
  { name: '读一份文件', icon: 'doc', text: '请读取 README.md，告诉我当前标题。' },
  { name: '梳理项目结构', icon: 'folder', text: '请梳理当前工作区的目录结构。' },
  { name: '解释一段代码', icon: 'code', text: '请解释这段代码的作用：' },
]
const outcomes: Record<string, string> = {
  cancelled: '已停止', truncated: '输出已截断', empty: '模型未返回正文', limit: '已达本轮限额',
  error: '本轮未完成', blocked: '提交被拦截', binding_unavailable: '工作树不可用', handed_off: '已移交',
}

function resize() {
  const wasNarrow = narrow.value
  if (width.value !== innerWidth) fittedReviewWidth.value = undefined
  width.value = innerWidth
  if (wasNarrow !== narrow.value) sidebar.value = !narrow.value
}
function applySidebarWidth(value?: number) {
  const previousReview = paneWidths.value.review.width
  sidebarWidth.value = value
  if (rightOpen.value && !overlay.value && paneWidths.value.review.width > previousReview) {
    // Keep the opposite edge where it was after fitting the window. A window resize can use its saved size again.
    fittedReviewWidth.value = previousReview
  }
}
function restoreSidebarWidth() {
  applySidebarWidth()
  saveSidebarWidth()
}
function applyReviewWidth(value: number) {
  fittedReviewWidth.value = undefined
  reviewWidth.value = value
}
function restoreReviewWidth() {
  fittedReviewWidth.value = undefined
  resetReviewWidth()
}
async function select(id: string, session = '') {
  expandedWorkspace.value = id
  if (narrow.value) sidebar.value = false
  await openSession(id, session)
}
async function pickWorkspace() {
  const id = await pick()
  if (id && id === wid.value) expandedWorkspace.value = id
}
const editWorkspace: EditWorkspace = async (workspace, name, token) => {
  const result = token ? await replaceWorkspaceDirectory(workspace.id, token) : { ok: true as const, value: workspace }
  if (result.ok) {
    workspacePresentation.applyEdit(workspace, result.value, name)
    if (expandedWorkspace.value === workspace.id) expandedWorkspace.value = result.value.id
  }
  return result
}
async function openRightPane(event: MouseEvent) {
  reviewTrigger = event.currentTarget as HTMLElement
  followDecision = ''
  panel.reveal()
  if (narrow.value) sidebar.value = false
  await nextTick()
  document.querySelector<HTMLElement>('.review-close')?.focus()
}
function showReview(id: string, event: MouseEvent) {
  reviewId.value = id
  if (!rightTabs.value.some(item => item.kind === 'changes')) panel.add('changes')
  panel.open('request')
  void openRightPane(event)
}
function toggleRightPane(event: MouseEvent) {
  if (rightOpen.value) {
    reviewTrigger = event.currentTarget as HTMLElement
    void closeReview()
  } else void openRightPane(event)
}
function launchTab(id: string, kind: 'files' | 'changes' | 'side-chat') {
  const tab = rightTabs.value.find(item => item.id === id)
  if (tab?.kind !== 'home') return
  if (kind === 'side-chat') {
    const existing = rightTabs.value.find(item => item.kind === kind)
    if (existing) {
      panel.close(id)
      panel.select(existing.id)
      return
    }
  }
  tab.kind = kind
}
async function closePanelTab(id: string) {
  const tab = rightTabs.value.find(item => item.id === id)
  if (tab?.kind === 'side-chat') {
    if (sideChatBusy.value || sideChatLoading.value) return
    const view = viewKey.value
    sideChatDeleteTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : undefined
    if (!sideChatOpen.value && sid.value) await sideChats.open()
    if (view !== viewKey.value) {
      sideChatDeleteTrigger = undefined
      return
    }
    if (sideChatSelection.value) {
      const { id: branchId, title } = sideChatSelection.value
      sideChatDelete.value = { tabId: id, branchId, title, view }
      return
    }
    sideChats.close()
    sideChatDeleteTrigger = undefined
  }
  panel.close(id)
  if (!rightOpen.value) void closeReview()
}
async function cancelSideChatDelete() {
  sideChatDelete.value = undefined
  const trigger = sideChatDeleteTrigger
  sideChatDeleteTrigger = undefined
  await nextTick()
  if (trigger?.isConnected) trigger.focus()
}
async function confirmSideChatDelete() {
  const candidate = sideChatDelete.value
  if (!candidate || candidate.view !== viewKey.value || sideChatDeleteBlockedReason.value || sideChatBusy.value ||
      sideChatSelection.value?.id !== candidate.branchId) return
  const removed = await sideChats.remove()
  if (!removed) {
    await cancelSideChatDelete()
    if (candidate.view !== viewKey.value) return
    panel.select(candidate.tabId)
    await nextTick()
    focusSideChat()
    return
  }
  sideChatDelete.value = undefined
  sideChatDeleteTrigger = undefined
  if (candidate.view !== viewKey.value) return
  sideChats.close()
  panel.close(candidate.tabId)
  if (!rightOpen.value) await closeReview()
  else {
    await nextTick()
    document.getElementById(activeRightTab.value)?.focus()
  }
}
function openFileRewind(event: MouseEvent) {
  if (!rewindAvailable.value || rewindDisabledReason.value) return
  rewindTrigger = event.currentTarget as HTMLButtonElement
  rewindNotice.value = ''
  rewindOpen.value = true
}
async function closeFileRewind() {
  const trigger = rewindTrigger
  rewindTrigger = undefined
  rewindOpen.value = false
  await nextTick()
  if (trigger?.isConnected && !trigger.disabled) trigger.focus()
}
function finishFileRewind() {
  rewindNotice.value = '已回退文件改动。'
  void closeFileRewind()
}
function decide(id: string, decision: Decision) {
  if (decision !== 'deny' && reviewTab.value === 'request' && review.value?.approval?.id === id) {
    reviewId.value = id
    followDecision = id
  }
  void approve(id, decision)
}
watch(() => review.value?.decision, async decision => {
  if (!followDecision || review.value?.approval?.id !== followDecision || !decision) return
  followDecision = ''
  if ((decision === 'allow' || decision === 'always') && reviewTab.value === 'request') {
    const focusedInRequest = document.activeElement?.closest('.request-review')
    reviewId.value = ''
    panel.open('changes')
    if (focusedInRequest) {
      await nextTick()
      document.getElementById(activeRightTab.value)?.focus()
    }
  }
})
async function closeReview() {
  rightOpen.value = false
  followDecision = ''
  await nextTick()
  if (reviewTrigger?.isConnected) reviewTrigger.focus()
  else input.value?.focus()
  reviewTrigger = null
}
async function returnApproval() {
  await closeReview()
  focusApproval()
}
function focusApproval() {
  document.querySelector<HTMLElement>('.approval-card .approval-details')?.focus()
}
function isComposing(event: KeyboardEvent) {
  return event.isComposing || event.keyCode === 229 || (composerComposing.value && event.target === input.value)
}
function keyboard(event: KeyboardEvent) {
  if (settingsOpen.value || rewindOpen.value || subagentOpen.value || teamOpen.value || commandDialog.value
      || event.defaultPrevented || isComposing(event)) return
  const modal = rightOpen.value && overlay.value ? document.querySelector('.review')
    : narrow.value && sidebar.value ? document.querySelector('.workspace-sidebar') : null
  if (event.key === 'Escape') {
    if (rightOpen.value) { event.preventDefault(); void closeReview() }
    else if (narrow.value && sidebar.value) { sidebar.value = false; sidebarButton.value?.focus() }
  }
  if (event.key !== 'Tab' || !modal) return
  const targets = [...modal.querySelectorAll<HTMLElement>('button,input,summary,[tabindex="0"]')]
    .filter(element => element.offsetParent !== null && !element.hasAttribute('disabled') && element.tabIndex >= 0)
  if (!targets.length) return
  const first = targets[0], last = targets[targets.length - 1]
  if (event.shiftKey ? document.activeElement === first || !modal.contains(document.activeElement)
                     : document.activeElement === last || !modal.contains(document.activeElement)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
  }
}
async function chooseSkill(name: string) {
  if (composerComposing.value || !skillOptions.value.some(option => option.name === name)) return
  const view = viewKey.value
  const text = `/${name} `
  draft.value = text
  await nextTick()
  if (viewKey.value !== view || draft.value !== text) return
  input.value?.focus({ preventScroll: true })
  input.value?.setSelectionRange(text.length, text.length)
}
function skillKeyInput(event: KeyboardEvent) {
  const active = skillPickerActive.value
  if (!active || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return false
  const command = composerCommand.value
  if (event.key === 'Enter' && command?.name === active.name && !command.hasArguments) return false
  switch (event.key) {
    case 'ArrowUp': moveSkill(-1); break
    case 'ArrowDown': moveSkill(1); break
    case 'Enter':
    case 'Tab': void chooseSkill(active.name); break
    case 'Escape': dismissSkills(); break
    default: return false
  }
  event.preventDefault()
  return true
}
async function keyInput(event: KeyboardEvent) {
  if (isComposing(event) || skillKeyInput(event) || event.key !== 'Enter' || event.shiftKey) return
  event.preventDefault()
  if (!runningHere.value || localCommand.value) await sendMessage()
}
async function sendMessage(options: { use_original?: boolean; discard_unsaved?: boolean } = {}) {
  const command = localCommand.value
  if (!command) {
    await send(options)
    return
  }
  const { name, hasArguments } = command
  if (hasArguments) {
    commandNotice.value = `用法 /${name}（无需参数）。`
    return
  }
  if (name === 'status') {
    commandDialog.value = 'status'
    draft.value = ''
    return
  }
  if (!workspace.value) {
    commandNotice.value = '请先打开工作区。'
    return
  }
  if (rejectBusyCommand(name)) return
  draft.value = ''
  if (name === 'resume') commandDialog.value = 'resume'
  else {
    await select(wid.value)
    input.value?.focus({ preventScroll: true })
  }
}
function rejectBusyCommand(name: string) {
  if (!active.value && !runningHere.value && !submitBusy.value) return false
  commandNotice.value = `当前回合结束后可执行 /${name}。`
  return true
}
async function closeCommandDialog() {
  commandDialog.value = null
  await nextTick()
  input.value?.focus({ preventScroll: true })
}
async function resumeFromCommand(sessionId: string) {
  if (commandDialog.value !== 'resume') return
  if (rejectBusyCommand('resume')) {
    await closeCommandDialog()
    return
  }
  commandDialog.value = null
  await select(wid.value, sessionId)
  input.value?.focus({ preventScroll: true })
}
function scrollChanged() {
  if (!chat.value || pendingScroll === viewKey.value) return
  const { scrollHeight, clientHeight, scrollTop } = chat.value
  follow.value = scrollHeight - clientHeight - scrollTop < 40
  scrollPositions.set(viewKey.value, scrollTop)
}
function latest() {
  if (chat.value) chat.value.scrollTop = chat.value.scrollHeight
  follow.value = true
}
function scrollChatGutter(event: WheelEvent) {
  if (!chat.value || !event.deltaY || event.ctrlKey || event.shiftKey) return
  event.preventDefault()
  const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16
    : event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? chat.value.clientHeight : 1
  chat.value.scrollTop += event.deltaY * unit
}
watch(composer, (element, _, onCleanup) => {
  if (!element) {
    composerHeight.value = 0
    return
  }
  const measure = () => { composerHeight.value = element.offsetHeight }
  measure()
  const observer = new ResizeObserver(measure)
  observer.observe(element)
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })
watch([() => chatSizing.value.width, composerHeight], () => {
  if (follow.value && pendingScroll !== viewKey.value) latest()
}, { flush: 'post' })
watch(draft, () => { commandNotice.value = '' }, { flush: 'sync' })
watch(viewKey, (next, previous) => {
  rewindOpen.value = false
  rewindNotice.value = ''
  commandDialog.value = null
  commandNotice.value = ''
  rewindTrigger = undefined
  if (chat.value && previous) scrollPositions.set(previous, chat.value.scrollTop)
  pendingScroll = next
  reviewId.value = ''
  const request = rightTabs.value.find(tab => tab.kind === 'request')
  if (request) panel.close(request.id)
  if (!wid.value) rightOpen.value = false
  followDecision = ''
}, { flush: 'sync' })
watch(items, async () => {
  await nextTick()
  if (!chat.value || !items.value.length) return
  const key = viewKey.value
  if (pendingScroll === key) {
    pendingScroll = null
    if (scrollPositions.has(key)) {
      chat.value.scrollTop = scrollPositions.get(key) ?? 0
      scrollChanged()
      return
    }
    follow.value = true
  }
  if (follow.value) latest()
})
function focusDraft(text: string) { draft.value = text; input.value?.focus() }
async function busyLink() {
  const current = active.value
  if (current) await select(current.workspace_id, current.session_id)
}
async function openRunningSideChat() {
  const current = sideActive.value
  if (!current) return
  const parent = current.main_session_id
  if (!parent) return
  if (wid.value !== current.workspace_id || sid.value !== parent) {
    await select(current.workspace_id, parent)
  }
  if (wid.value === current.workspace_id && sid.value === parent) {
    await openSideChat(current.session_id)
  }
}
function focusSideChat() {
  const target = document.querySelector<HTMLElement>('.side-chat textarea')
    ?? document.querySelector<HTMLElement>('.side-chat')
  target?.focus()
}
async function openSideChat(branchId?: string, focus = true) {
  panel.open('side-chat')
  if (narrow.value) sidebar.value = false
  if (branchId || !sideChatOpen.value) await sideChats.open(branchId)
  if (focus && sideChatVisible.value) {
    await nextTick()
    focusSideChat()
  }
}
watch([wid, sid, () => sideActive.value?.run_id], () => {
  const current = sideActive.value
  if (current?.workspace_id === wid.value && current.main_session_id === sid.value && !sideChatOpen.value) {
    void openSideChat(current.session_id, false)
  }
}, { flush: 'post' })
watch([sideChatVisible, viewKey, ready], () => {
  if (sideChatVisible.value && wid.value && ready.value && !sideChatOpen.value) void sideChats.open()
}, { flush: 'post' })
async function startNewSideChat() {
  sideChats.startNew()
  await nextTick()
  focusSideChat()
}
function openSettings(trigger?: HTMLButtonElement) {
  settingsOpener = trigger ?? settingsTrigger.value
  settingsOpen.value = true
}
async function closeSettings() {
  settingsOpen.value = false
  await nextTick()
  const trigger = settingsOpener?.isConnected && !settingsOpener.disabled ? settingsOpener : sidebarButton.value
  trigger?.focus()
  settingsOpener = undefined
}
function openSubagent(trigger?: MouseEvent, retry = false) {
  subagentOpener = trigger?.currentTarget instanceof HTMLButtonElement ? trigger.currentTarget : subagentTrigger.value
  subagentSeed.value = retry ? retrySubagent.value : null
  subagentUseOriginal.value = retry && run.value?.outcome === 'binding_unavailable'
  subagentOpen.value = true
}
async function closeSubagent(launched = false) {
  subagentOpen.value = false
  if (launched && narrow.value) sidebar.value = false
  await nextTick()
  if (launched) {
    if (activeApproval.value) focusApproval()
    else input.value?.focus()
  } else if (subagentOpener?.isConnected) subagentOpener.focus()
  else sidebarButton.value?.focus()
  subagentOpener = undefined
}
function dispatchSubagent(task: SubagentLaunch, discardUnsaved?: boolean) {
  return sendSubagent(task, { ...(discardUnsaved ? { discard_unsaved: true } : {}),
    ...(subagentUseOriginal.value ? { use_original: true } : {}) })
}
function openTeamDialog(event: MouseEvent) {
  teamOpener = event.currentTarget instanceof HTMLButtonElement ? event.currentTarget : teamTrigger.value
  teamOpen.value = true
}
async function closeTeamDialog() {
  teamOpen.value = false
  await nextTick()
  const trigger = teamOpener?.isConnected ? teamOpener : teamTrigger.value ?? sidebarButton.value
  trigger?.focus()
  teamOpener = undefined
}
async function toggleSidebar() {
  sidebar.value = !sidebar.value
  fittedReviewWidth.value = undefined
  if (sidebar.value && narrow.value) {
    rightOpen.value = false
    followDecision = ''
    await nextTick()
    document.querySelector<HTMLElement>('.workspace-sidebar button')?.focus()
  }
}
onMounted(() => {
  addEventListener('resize', resize)
  addEventListener('keydown', keyboard)
})
onBeforeUnmount(() => {
  removeEventListener('resize', resize)
  removeEventListener('keydown', keyboard)
})
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <button ref="sidebarButton" type="button" class="icon-button" :aria-label="sidebar ? '收起工作区侧栏' : '展开工作区侧栏'" :aria-expanded="sidebar" @click="toggleSidebar"><Icon name="sidebar" /></button>
      <div class="brand"><img :src="mark" alt=""><strong>知隧</strong></div>
      <div class="active-heading" v-if="workspace" :title="detail?.operation_path || workspace.operation_path">{{ workspacePresentation.label(workspace) }} <span>/</span> {{ title }}</div>
      <div class="connection"><i :class="{ connected: ready }" />{{ connecting ? '正在连接' : !ready ? '服务未连接' : reconnecting ? '正在重连' : '本机服务已连接' }}</div>
      <button v-if="workspace" type="button" class="icon-button right-pane-toggle" :aria-expanded="rightOpen"
              :aria-label="rightOpen ? '收起右侧栏' : '打开右侧栏'" @click="toggleRightPane"><Icon name="right-sidebar" /></button>
    </header>

    <div class="layout">
      <button v-if="narrow && sidebar" class="scrim" aria-label="关闭工作区抽屉" @click="sidebar = false; sidebarButton?.focus()" />
      <aside v-if="sidebar" id="workspace-sidebar" class="workspace-sidebar" :class="{ drawer: narrow }" aria-label="工作区"
             :style="{ width: paneWidths.sidebar.width + 'px' }"
             :role="narrow ? 'dialog' : undefined" :aria-modal="narrow || undefined">
        <WorkspaceSidebar :workspaces="presentedWorkspaces" :rows="rows" :selected-workspace="wid"
                          :selected-session="sid" :active="active" :ready="ready"
                          :expanded-workspace="displayedExpansion" :change-session="changeSession" :remove-workspace="removeWorkspace"
                          :edit-workspace="editWorkspace"
                          @expand="expandedWorkspace = $event" @pick="pickWorkspace" @select="select"
                          @toggle-pin="workspacePresentation.togglePin" />
        <button ref="subagentTrigger" type="button" class="sidebar-settings-button sidebar-subagent-button"
                aria-haspopup="dialog" :aria-expanded="subagentOpen" @click="openSubagent($event)">
          <Icon name="subagent" />子智能体
        </button>
        <button ref="teamTrigger" type="button" class="sidebar-settings-button sidebar-subagent-button"
                aria-haspopup="dialog" :aria-expanded="teamOpen" @click="openTeamDialog">
          <Icon name="team" />团队协作
        </button>
        <button ref="settingsTrigger" type="button" class="sidebar-settings-button" aria-haspopup="dialog"
                :aria-expanded="settingsOpen" :disabled="!ready" @click="openSettings()">
          <Icon name="settings" />设置
        </button>
        <PaneResizeHandle class="sidebar-divider" label="调整工作区侧栏宽度" orientation="vertical"
                          controls="workspace-sidebar" :value="paneWidths.sidebar.width"
                          :min="paneWidths.sidebar.min" :max="paneWidths.sidebar.max"
                          @resize="applySidebarWidth" @commit="saveSidebarWidth" @reset="restoreSidebarWidth" />
      </aside>

      <main class="chat-main" :style="{
        '--chat-content-width': chatSizing.width + 'px',
        '--chat-composer-space': composerHeight + 'px',
      }">
        <section v-if="!workspace" class="welcome">
          <img class="hero-mark" :src="mark" alt="知隧">
          <h1><img :src="wordmark" alt="知你所想 隧你所托"></h1>
          <div v-if="ready" class="empty-action"><button type="button" class="flat" @click="pickWorkspace">打开工作区</button></div>
          <div v-else-if="!connecting" class="empty-action"><button type="button" class="flat" @click="bootstrap">重新连接</button></div>
          <p v-if="error" class="notice" role="alert">{{ error }}</p>
        </section>
        <template v-else>
          <div id="chat-transcript" class="chat-transcript">
            <section v-if="!items.length" class="welcome">
              <img class="hero-mark" :src="mark" alt="知隧">
              <h1><img :src="wordmark" alt="知你所想 隧你所托"></h1>
              <div class="eyebrow">ZHISWAY</div>
              <div class="suggestions">
                <button v-for="prompt in prompts" :key="prompt.name" type="button" @click="focusDraft(prompt.text)"><Icon :name="prompt.icon" /><span>{{ prompt.name }}</span><Icon name="right" /></button>
              </div>
            </section>
            <div v-else ref="chat" class="chat-scroll" @scroll.passive="scrollChanged">
              <div class="messages">
                <template v-for="item in visibleItems" :key="item.key">
                  <article v-if="item.type === 'user'" class="user"><div>{{ item.text }}</div></article>
                  <ProcessDetails v-else-if="item.type === 'process'" :item="item"
                                  :active-approval-id="activeApproval?.id" @locate="focusApproval" @review="showReview" />
                  <MarkdownReply v-else-if="item.type === 'assistant'" :source="item.text" />
                  <details v-else-if="item.type === 'compact-summary'" class="compact-summary">
                    <summary>上下文摘要</summary>
                    <div class="compact-summary-body">{{ item.text }}</div>
                  </details>
                  <p v-else-if="item.type === 'compact'" class="notice compact-status" role="status">{{ item.text }}</p>
                  <p v-else-if="item.type === 'notice'" class="notice">{{ item.text }}</p>
                </template>
              </div>
            </div>
            <div v-if="chatSizing.min < chatSizing.max" class="chat-width-guides">
              <PaneResizeHandle class="chat-width-left" label="调整聊天内容宽度（左侧）"
                                orientation="vertical" :direction="-1" :pointer-scale="2" controls="chat-transcript chat-composer"
                                :value="chatSizing.width" :min="chatSizing.min" :max="chatSizing.max"
                                @resize="chatWidth = $event" @commit="saveChatWidth" @reset="resetChatWidth"
                                @wheel="scrollChatGutter" />
              <PaneResizeHandle class="chat-width-right" label="调整聊天内容宽度（右侧）"
                                orientation="vertical" :pointer-scale="2" controls="chat-transcript chat-composer"
                                :value="chatSizing.width" :min="chatSizing.min" :max="chatSizing.max"
                                @resize="chatWidth = $event" @commit="saveChatWidth" @reset="resetChatWidth"
                                @wheel="scrollChatGutter" />
            </div>
          </div>
          <div id="chat-composer" ref="composer" class="composer-area" :class="{ 'has-session': sid }">
            <button v-if="!follow && items.length" type="button" class="flat latest" @click="latest">回到最新</button>
            <div v-if="workspace.config_error" class="notice controls"><span>{{ workspace.config_error }}</span><button type="button" class="flat" @click="reload">重新读取</button></div>
            <div v-if="!ready" class="notice controls"><button type="button" class="flat" @click="bootstrap">重新连接</button></div>
            <div v-if="error" class="notice controls" role="alert">{{ error }}
              <button v-if="archiveUnsaved && draft.trim() && !runningHere && !localCommand" type="button" class="flat" @click="sendMessage({ discard_unsaved: true })">放弃未保存部分并发送</button>
            </div>
            <div v-if="commandNotice" class="notice controls" role="status">{{ commandNotice }}</div>
            <div v-if="run?.outcome && outcomes[run.outcome] && (run.operation !== 'compact' || run.outcome === 'binding_unavailable')"
                 class="notice controls" :role="run.operation !== 'compact' ? 'status' : undefined">
              <span v-if="run.operation !== 'compact'">{{ outcomes[run.outcome] }}{{ run.outcome !== 'cancelled' && run.message && !run.message.includes(outcomes[run.outcome]) ? ' · ' + run.message : '' }}</span>
              <button v-if="retrySubagent && ['error', 'blocked', 'binding_unavailable'].includes(run.outcome)"
                      type="button" class="flat" @click="openSubagent($event, true)">
                {{ run.outcome === 'binding_unavailable' ? '回到原工作区并重派' : '编辑子智能体任务' }}
              </button>
              <button v-else-if="run.outcome === 'error' && run.origin !== 'team' && !run.subagent" type="button" class="flat"
                      @click="retryDraft(); input?.focus()">{{ run.effects_possible ? '继续询问' : '编辑后重发' }}</button>
              <button v-else-if="run.outcome === 'binding_unavailable' && run.origin !== 'team' && !run.subagent && !localCommand" type="button" class="flat"
                      @click="sendMessage({ use_original: true })">回到原工作区并发送</button>
            </div>
            <div v-if="run?.status === 'stopping'" class="notice controls" role="status">正在停止</div>
            <div v-if="runningElsewhere" class="notice controls"><button type="button" class="flat" @click="busyLink">查看正在运行的会话</button></div>
            <div v-if="sideActive && (!sideChatVisible || sideChatSelection?.id !== sideActive.session_id)" class="notice controls">
              <button type="button" class="flat" @click="openRunningSideChat">查看正在运行的侧边聊天</button>
            </div>
            <div v-if="runningHere && run?.subagent?.status === 'running'" class="notice controls subagent-progress">
              <span class="subagent-progress-label" role="status"><Icon name="subagent" />子智能体 <span>运行中</span></span>
              <span class="subagent-progress-task" :title="run.subagent.description">{{ run.subagent.description }}</span>
              <button type="button" class="flat" aria-label="查看子智能体任务" @click="openSubagent($event)">任务详情</button>
            </div>
            <div v-if="ready && teamApprovalCount" class="notice controls team-approval-cue">
              <span role="status">队员待审批 {{ teamApprovalCount }} 项</span>
              <button type="button" class="flat" aria-haspopup="dialog" :aria-expanded="teamOpen" @click="openTeamDialog">查看队员审批</button>
            </div>
            <ApprovalCard v-if="activeApproval" :key="activeApproval.id" :approval="activeApproval" :totals="pendingTotals"
                          :count="run?.pending.length ?? 0" :busy="submittingApproval === activeApproval.id"
                          @details="showReview(activeApproval.id, $event)" @decide="decide(activeApproval.id, $event)" />
            <form class="composer" aria-label="输入区" @submit.prevent="runningHere ? stop() : sendMessage()">
              <ComposerSkillPicker v-if="skillPickerActive" :options="skillOptions" :active-name="skillPickerActive.name"
                                   @choose="chooseSkill" />
              <textarea ref="input" v-model="draft" rows="1" aria-label="输入消息" aria-autocomplete="list"
                        :aria-controls="skillPickerActive ? composerSkillListId : undefined"
                        :aria-activedescendant="skillPickerActive ? composerSkillOptionId(skillPickerActive.name) : undefined"
                        :placeholder="runningHere ? '可以先写下后续问题…' : '发送消息'"
                        @focus="composerFocused = true" @blur="composerFocused = false; composerComposing = false"
                        @compositionstart="composerComposing = true" @compositionend="composerComposing = false" @keydown="keyInput" />
              <div class="composer-bottom">
                <div class="composer-controls">
                  <ComposerPermissionPicker :key="wid" v-model="permissionMode" />
                  <span v-if="archiveUnsaved && (run?.saved === false || detail?.saved === false)" class="unsaved">仅本次窗口，尚未保存</span>
                  <ComposerModelPicker v-model:model="model" v-model:reasoning="reasoning" :models="workspace.models"
                                       :disabled="runningHere || !ready" @configure="openSettings" />
                  <button class="send" type="submit" :aria-label="runningHere ? '停止本轮' : '发送消息'" :title="runningHere ? '停止本轮' : '发送消息'"
                          :disabled="sendDisabled"><Icon :name="runningHere ? 'stop' : 'send'" /></button>
                </div>
                <ConversationUsageBar v-if="sid && chatSizing.width > 300" :key="viewKey" :stats="conversationStats" />
              </div>
              <small v-if="detail?.model && workspace.models.find(item => item.id === model)?.model !== detail.model" class="archived-model">存档模型 {{ detail.model }} · 续写使用当前所选模型</small>
            </form>
          </div>
        </template>
      </main>

      <button v-if="rightOpen && overlay" class="scrim review-scrim" type="button" aria-label="关闭审阅覆盖层" tabindex="-1" @click="closeReview" />
      <ReviewPane v-if="workspace && rightTabs.length" v-show="rightOpen" :workspace="workspace"
                  :approval="review?.approval" :decision="review?.decision" :overlay="overlay"
                  :width-range="paneWidths.review"
                  :tabs="rightTabs" :selected="activeRightTab" :changes="changes" :incomplete="activity?.changes_incomplete ?? false"
                  :diff="reviewDiff" :active="reviewingActive" :busy="!!submittingApproval"
                  :rewind-available="rewindAvailable" :rewind-disabled-reason="rewindDisabledReason" :rewind-notice="rewindNotice"
                  :available="changesAvailable" @select-tab="panel.select" @new-tab="panel.add()" @close-tab="closePanelTab"
                  @launch-tab="launchTab" @close="closeReview" @rewind="openFileRewind"
                  @return-approval="returnApproval" @always="activeApproval && decide(activeApproval.id, 'always')"
                  @resize="applyReviewWidth" @save-width="saveReviewWidth" @reset-width="restoreReviewWidth">
        <template #side-chat>
          <SideChatPane v-model:draft="sideChatDraft" :branches="sideChatBranches"
                        :selected="sideChatSelection" :detail="sideChatDetail" :run="sideChatRun"
                        :loading="sideChatLoading" :busy="sideChatBusy" :blocked-reason="sideChatBlockedReason" :running="sideChatRunning"
                        :approving="sideChatApproving" :error="sideChatError" :unsaved="sideChatUnsaved"
                        @choose="sideChats.choose" @start-new="startNewSideChat" @send="sideChats.send"
                        @stop="sideChats.stop" @decide="sideChats.decide" />
        </template>
      </ReviewPane>
    </div>
    <SideChatDeleteDialog v-if="sideChatDelete" :title="sideChatDelete.title" :busy="sideChatBusy" :blocked-reason="sideChatDeleteBlockedReason"
                          @cancel="cancelSideChatDelete" @confirm="confirmSideChatDelete" />
    <FileRewindDialog v-if="rewindOpen" :list-checkpoints="listFileCheckpoints" :preview-rewind="previewFileRewind"
                      :apply-rewind="applyFileRewind" :disabled-reason="rewindDisabledReason"
                      @close="closeFileRewind" @success="finishFileRewind" />
    <DesktopSettings v-if="settingsOpen" :ready="ready" :workspaces="presentedWorkspaces" :workspace-id="wid"
                     :detail="detail" :activity="activity" :change-session="changeSession"
                     @close="closeSettings" @models-changed="refreshModels" />
    <SubagentDialog v-if="subagentOpen" :ready="ready" :workspace-id="wid"
                    :workspace-name="workspace ? workspacePresentation.label(workspace) : ''"
                    :task="subagentTask" :initial="subagentSeed" :disabled-reason="subagentDisabledReason"
                    :dispatch="dispatchSubagent" @pick="pickWorkspace" @close="closeSubagent()"
                    @launched="closeSubagent(true)" />
    <AgentTeamsDialog v-if="teamOpen" :ready="ready" :workspace-id="wid" :session-id="sid"
                      :workspace-name="workspace ? workspacePresentation.label(workspace) : ''"
                      :mode="permissionMode" :model-key="workspace?.models.find(item => item.id === model)?.key"
                      :disabled-reason="teamDisabledReason" @close="closeTeamDialog" />
    <DesktopCommandDialog v-if="commandDialog" :mode="commandDialog" :workspace-id="wid" :status="desktopCommandStatus"
                          @close="closeCommandDialog" @resume="resumeFromCommand" />
  </div>
</template>

<style scoped>
.composer { position: relative; }
.compact-summary { min-width: 0; margin-bottom: 12px; color: #a2a8b2; font-size: 12px; line-height: 1.6; }
.compact-summary > summary { width: fit-content; padding-block: 4px; cursor: pointer; }
.compact-summary > summary:hover { color: #d2d6dc; }
.compact-summary-body { margin: 3px 0 6px 4px; padding-left: 12px; border-left: 1px solid #8993a344;
  white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
