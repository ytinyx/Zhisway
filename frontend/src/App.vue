<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MarkdownIt from 'markdown-it'
import Icon from './Icon.vue'
import ReviewPane from './ReviewPane.vue'
import FileRewindDialog from './FileRewindDialog.vue'
import ApprovalCard from './ApprovalCard.vue'
import ToolReceipt from './ToolReceipt.vue'
import ThinkingDetails from './ThinkingDetails.vue'
import PaneResizeHandle from './PaneResizeHandle.vue'
import WorkspaceSidebar from './WorkspaceSidebar.vue'
import DesktopSettings from './DesktopSettings.vue'
import ComposerModelPicker from './ComposerModelPicker.vue'
import ComposerPermissionPicker from './ComposerPermissionPicker.vue'
import { useWorkspacePresentation } from './workspacePresentation'
import { usePaneSize } from './paneSizePreference'
import { resolvePaneWidths } from './paneWidths'
import { useDesktop } from './useDesktop'
import { useWorkspaceTabs } from './workspaceTabs'
import { proposedDiff } from './fileDiff'
import { groupReadReceipts, timeline } from './timeline'
import type { Decision, EditWorkspace } from './protocol'
import mark from '../../docs/superpowers/sprint-15-桌面版基础/品牌素材/银色标志.png'
import wordmark from '../../docs/superpowers/sprint-15-桌面版基础/品牌素材/手写字标.png'

const {
  workspaces, rows, wid, sid, detail, run, activity, submittingApproval, active, ready, connecting, reconnecting,
  error, submitBusy, archiveUnsaved, workspace, draft, model, reasoning, permissionMode, viewKey, runningHere,
  runningElsewhere, bootstrap, pick, reload, refreshModels, send, openSession, removeWorkspace, replaceWorkspaceDirectory, changeSession, approve, stop, retryDraft,
  listFileCheckpoints, previewFileRewind, applyFileRewind,
} = useDesktop()
const md = new MarkdownIt({ html: false, linkify: false, typographer: false })
md.disable(['image', 'link', 'autolink'])
const width = ref(innerWidth)
const sidebar = ref(innerWidth > 760)
const expandedWorkspace = ref<string | null>(null)
const chat = ref<HTMLElement>()
const composer = ref<HTMLElement>()
const composerHeight = ref(0)
const input = ref<HTMLTextAreaElement>()
const sidebarButton = ref<HTMLButtonElement>()
const settingsTrigger = ref<HTMLButtonElement>()
const settingsOpen = ref(false)
let settingsOpener: HTMLButtonElement | undefined
const follow = ref(true)
const reviewId = ref('')
const panel = useWorkspaceTabs()
const { tabs: rightTabs, selected: activeRightTab, visible: rightOpen } = panel
const reviewTab = computed(() => rightTabs.value.find(tab => tab.id === activeRightTab.value)?.kind)
const { size: sidebarWidth, save: saveSidebarWidth } = usePaneSize('sidebar-width')
const { size: reviewWidth, save: saveReviewWidth, reset: resetReviewWidth } = usePaneSize('review-width')
const { size: chatWidth, save: saveChatWidth, reset: resetChatWidth } = usePaneSize('chat-content-width')
const workspacePresentation = useWorkspacePresentation()
const presentedWorkspaces = computed(() => workspacePresentation.present(workspaces.value))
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
  if (active.value || runningHere.value || submitBusy.value) return '当前回合结束后可回退文件。'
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
const visibleItems = computed(() => groupReadReceipts(
  items.value.filter(item => item.type !== 'notice' || item.text !== run.value?.message),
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
function launchTab(id: string, kind: 'files' | 'changes') {
  const tab = rightTabs.value.find(item => item.id === id)
  if (tab?.kind === 'home') tab.kind = kind
}
function closePanelTab(id: string) {
  panel.close(id)
  if (!rightOpen.value) void closeReview()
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
function keyboard(event: KeyboardEvent) {
  if (settingsOpen.value || rewindOpen.value || event.defaultPrevented) return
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
async function keyInput(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (!runningHere.value) await sendMessage()
}
async function sendMessage(options: { use_original?: boolean; discard_unsaved?: boolean } = {}) {
  await send(options)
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
watch(viewKey, (next, previous) => {
  rewindOpen.value = false
  rewindNotice.value = ''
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
function busyLink() { if (active.value) void select(active.value.workspace_id, active.value.session_id) }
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
                  <ThinkingDetails v-else-if="item.type === 'thinking'" :item="item" />
                  <article v-else-if="item.type === 'assistant'" class="assistant" v-html="md.render(item.text)" />
                  <p v-else-if="item.type === 'notice'" class="notice">{{ item.text }}</p>
                  <details v-else-if="item.type === 'read-group'" class="read-group">
                    <summary><Icon name="right" /><span>读取文件</span><small>{{ item.tools.length }} 次</small></summary>
                    <ToolReceipt v-for="tool in item.tools" :key="tool.key" :item="tool" :can-locate="false" />
                  </details>
                  <ToolReceipt v-else-if="item.type === 'tool'" :item="item"
                               :can-locate="!!activeApproval && item.approval?.id === activeApproval.id"
                               @locate="focusApproval" @review="item.approval && showReview(item.approval.id, $event)" />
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
          <div id="chat-composer" ref="composer" class="composer-area">
            <button v-if="!follow && items.length" type="button" class="flat latest" @click="latest">回到最新</button>
            <div v-if="workspace.config_error" class="notice controls"><span>{{ workspace.config_error }}</span><button type="button" class="flat" @click="reload">重新读取</button></div>
            <div v-if="!ready" class="notice controls"><button type="button" class="flat" @click="bootstrap">重新连接</button></div>
            <div v-if="error" class="notice controls" role="alert">{{ error }}
              <button v-if="archiveUnsaved && draft.trim() && !runningHere" type="button" class="flat" @click="sendMessage({ discard_unsaved: true })">放弃未保存部分并发送</button>
            </div>
            <div v-if="run?.outcome && outcomes[run.outcome]" class="notice controls" role="status">
              <span>{{ outcomes[run.outcome] }}{{ run.outcome !== 'cancelled' && run.message && !run.message.includes(outcomes[run.outcome]) ? ' · ' + run.message : '' }}</span>
              <button v-if="run.outcome === 'error'" type="button" class="flat" @click="retryDraft(); input?.focus()">{{ run.effects_possible ? '继续询问' : '编辑后重发' }}</button>
              <button v-if="run.outcome === 'binding_unavailable'" type="button" class="flat" @click="sendMessage({ use_original: true })">回到原工作区并发送</button>
            </div>
            <div v-if="run?.status === 'stopping'" class="notice controls" role="status">正在停止</div>
            <div v-if="runningElsewhere" class="notice controls"><button type="button" class="flat" @click="busyLink">查看正在运行的会话</button></div>
            <ApprovalCard v-if="activeApproval" :key="activeApproval.id" :approval="activeApproval" :totals="pendingTotals"
                          :count="run?.pending.length ?? 0" :busy="submittingApproval === activeApproval.id"
                          @details="showReview(activeApproval.id, $event)" @decide="decide(activeApproval.id, $event)" />
            <form class="composer" aria-label="输入区" @submit.prevent="runningHere ? stop() : sendMessage()">
              <textarea ref="input" v-model="draft" rows="1" aria-label="输入消息" :placeholder="runningHere ? '可以先写下后续问题…' : '发送消息'" @keydown="keyInput" />
              <div class="composer-bottom">
                <ComposerPermissionPicker :key="wid" v-model="permissionMode" />
                <span v-if="archiveUnsaved && (run?.saved === false || detail?.saved === false)" class="unsaved">仅本次窗口，尚未保存</span>
                <ComposerModelPicker v-model:model="model" v-model:reasoning="reasoning" :models="workspace.models"
                                     :disabled="runningHere || !ready" @configure="openSettings" />
                <button class="send" type="submit" :aria-label="runningHere ? '停止本轮' : '发送消息'" :title="runningHere ? '停止本轮' : '发送消息'"
                        :disabled="runningHere ? run?.status === 'stopping' : !draft.trim() || model < 0 || submitBusy || runningElsewhere || !ready"><Icon :name="runningHere ? 'stop' : 'send'" /></button>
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
                  @resize="applyReviewWidth" @save-width="saveReviewWidth" @reset-width="restoreReviewWidth" />
    </div>
    <FileRewindDialog v-if="rewindOpen" :list-checkpoints="listFileCheckpoints" :preview-rewind="previewFileRewind"
                      :apply-rewind="applyFileRewind" :disabled-reason="rewindDisabledReason"
                      @close="closeFileRewind" @success="finishFileRewind" />
    <DesktopSettings v-if="settingsOpen" :ready="ready" :workspaces="presentedWorkspaces"
                     :change-session="changeSession" @close="closeSettings" @models-changed="refreshModels" />
  </div>
</template>
