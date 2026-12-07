<script setup lang="ts">
import { computed, nextTick, watch } from 'vue'
import DiffView from './DiffView.vue'
import Icon from './Icon.vue'
import PaneResizeHandle from './PaneResizeHandle.vue'
import RunChangesPane from './RunChangesPane.vue'
import WorkspaceFilesPane from './WorkspaceFilesPane.vue'
import { workspaceTabLabels, type WorkspaceTab } from './workspaceTabs'
import type { Approval, FileChange, Workspace } from './protocol'
import type { FileDiff } from './fileDiff'
import type { resolvePaneWidths } from './paneWidths'

const props = defineProps<{
  approval?: Approval; decision?: string; overlay: boolean
  workspace: Workspace; tabs: WorkspaceTab[]; selected: string
  changes: FileChange[]; incomplete: boolean; available: boolean
  rewindAvailable: boolean; rewindDisabledReason: string; rewindNotice: string
  diff?: FileDiff | null; active: boolean; busy: boolean
  widthRange: ReturnType<typeof resolvePaneWidths>['review']
}>()
const emit = defineEmits<{
  close: []; selectTab: [id: string]; newTab: []; closeTab: [id: string]
  launchTab: [id: string, kind: 'files' | 'changes' | 'side-chat']; returnApproval: []; always: []
  resize: [width: number]; saveWidth: []; resetWidth: []
  rewind: [event: MouseEvent]
}>()
const showingSideChat = computed(() => props.tabs.some(tab => tab.id === props.selected && tab.kind === 'side-chat'))
const launchOptions = [
  { kind: 'side-chat', name: '侧边聊天', icon: 'chat-add' },
  { kind: 'files', name: '文件', icon: 'folder' },
  { kind: 'changes', name: '变更', icon: 'doc-add' },
] as const

watch(() => props.selected, async id => {
  await nextTick()
  document.getElementById(id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
})

async function focusSelected() {
  await nextTick()
  document.getElementById(props.selected)?.focus()
}

function selectWithKeyboard(event: KeyboardEvent, id: string) {
  const index = props.tabs.findIndex(tab => tab.id === id)
  const count = props.tabs.length
  if (event.key === 'Delete') {
    event.preventDefault()
    dismissTab(id)
    return
  }
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? count - 1
    : (index + count + (event.key === 'ArrowLeft' ? -1 : 1)) % count
  emit('selectTab', props.tabs[next].id)
  void focusSelected()
}

function dismissTab(id: string) {
  const sideChat = props.tabs.find(tab => tab.id === id)?.kind === 'side-chat'
  emit('closeTab', id)
  if (!sideChat) void focusSelected()
}

function newTab() {
  emit('newTab')
  void focusSelected()
}

const path = computed(() => typeof props.approval?.args.path === 'string' ? props.approval.args.path : '')
const command = computed(() => typeof props.approval?.args.command === 'string' ? props.approval.args.command : '')
const writing = computed(() => props.approval?.name === 'write_file')
const reason = computed(() => props.approval?.reason.replace(/^default 模式/, '默认权限'))
const rows = computed(() => writing.value
  ? props.diff?.rows.map(row => ({ ...row, kind: 'context' as const, startsChange: false })) ?? []
  : props.diff?.rows ?? [])
const status = computed(() => {
  if (props.decision === 'deny') return '已拒绝'
  if (props.decision === 'cancelled') return '已停止'
  return props.decision ? '已允许 · 执行结果见工具回执' : '待审批 · 尚未执行'
})
</script>

<template>
  <aside id="review-pane" class="review" :class="{ overlay }" :role="overlay ? 'dialog' : 'region'"
         :style="{ width: widthRange.width + 'px' }"
         :aria-modal="overlay || undefined" aria-label="审阅栏">
    <PaneResizeHandle class="review-divider" label="调整审阅栏宽度" orientation="vertical" :direction="-1"
                      controls="review-pane" :value="widthRange.width" :min="widthRange.min" :max="widthRange.max"
                      @resize="emit('resize', $event)" @commit="emit('saveWidth')" @reset="emit('resetWidth')" />
    <header class="workspace-tabs-bar">
      <div class="workspace-tab-list" role="tablist" aria-label="右侧标签页">
        <div v-for="tab in tabs" :key="tab.id" class="workspace-tab" role="presentation" :class="{ current: selected === tab.id }">
          <button :id="tab.id" class="workspace-tab-trigger" type="button" role="tab"
                  :tabindex="selected === tab.id ? 0 : -1" :aria-selected="selected === tab.id"
                  :aria-controls="tab.id + '-panel'" :aria-label="workspaceTabLabels[tab.kind]"
                  @click="emit('selectTab', tab.id)" @keydown="selectWithKeyboard($event, tab.id)">
            <Icon :name="tab.kind === 'files' ? 'folder' : tab.kind === 'home' ? 'plus'
              : tab.kind === 'side-chat' ? 'chat' : 'doc-add'" />
            <span>{{ workspaceTabLabels[tab.kind] }}</span>
            <small v-if="tab.kind === 'changes' && changes.length">{{ changes.length }}</small>
          </button>
          <button class="workspace-tab-close" type="button" :tabindex="selected === tab.id ? 0 : -1"
                  :aria-label="'关闭' + (tab.kind === 'home' ? '新标签页' : workspaceTabLabels[tab.kind] + '标签页')"
                  @click="dismissTab(tab.id)"><Icon name="close" /></button>
        </div>
      </div>
      <button type="button" class="icon-button" aria-label="新建右侧标签页" title="新建标签页" @click="newTab"><Icon name="plus" /></button>
      <button type="button" class="icon-button review-close" aria-label="关闭审阅栏"
              :title="showingSideChat ? '收起右侧栏' : '关闭审阅栏'" @click="emit('close')">
        <Icon :name="showingSideChat ? 'right-sidebar' : 'close'" />
      </button>
    </header>
    <section v-for="tab in tabs" v-show="tab.id === selected" :id="tab.id + '-panel'" :key="tab.id"
             class="workspace-tab-content" role="tabpanel" :aria-labelledby="tab.id">
      <div v-if="tab.kind === 'home'" class="workspace-tab-launcher">
        <button v-for="option in launchOptions" :key="option.kind" type="button" @click="emit('launchTab', tab.id, option.kind); focusSelected()">
          <Icon :name="option.icon" /><span>{{ option.name }}</span>
        </button>
      </div>
      <WorkspaceFilesPane v-else-if="tab.kind === 'files'" :workspace="workspace" />
      <RunChangesPane v-else-if="tab.kind === 'changes'"
                      v-bind="{ changes, incomplete, available, rewindAvailable, rewindDisabledReason, rewindNotice }"
                      @rewind="emit('rewind', $event)" />
      <slot v-else-if="tab.kind === 'side-chat'" name="side-chat" />
      <div v-else-if="approval" :key="approval.id" class="review-body request-review">
        <header class="review-file">
          <Icon :name="path ? 'doc' : 'code'" />
          <h2 :title="path || approval.name">{{ path || approval.name }}</h2>
          <span v-if="diff && !writing && !diff.alignmentLimited" class="line-counts"><i class="added">+{{ diff.added }}</i><i class="removed">−{{ diff.removed }}</i></span>
        </header>
        <p v-if="diff" class="review-note">{{ writing ? '拟写入内容' : '拟替换片段 · 行号相对于片段' }}<template v-if="diff.alignmentLimited"> · 大片段按写前、写后顺序展示</template></p>
        <DiffView v-if="rows.length" :rows="rows" :label="writing ? '拟写入内容' : '拟替换片段差异'" />
        <div v-else class="review-placeholder">
          <pre v-if="command" class="request-command">{{ command }}</pre>
          <p v-if="command && approval.operation_dir" class="why">运行目录 {{ approval.operation_dir }}</p>
          <p v-if="diff" class="why">{{ writing ? '拟写入空文件。' : '片段为空。' }}</p>
          <pre v-if="!command && !diff" class="request-command">{{ approval.disclosure || JSON.stringify(approval.args, null, 2) }}</pre>
        </div>
        <footer class="review-footer">
          <span class="review-status" :class="{ pending: !decision }"><i v-if="!decision" class="amber-dot" />{{ status }}</span>
          <details class="arguments request-details">
            <summary>请求详情</summary>
            <div class="request-details-body">
              <p v-if="reason" class="why">{{ reason }}</p>
              <p v-if="approval.operation_dir && !command" class="why">运行目录 {{ approval.operation_dir }}</p>
              <p><code>{{ approval.name }}</code></p>
              <template v-if="approval.allow_rule">
                <p>授权范围 <code>{{ approval.allow_rule }}</code></p>
                <button v-if="active" type="button" class="flat" :disabled="busy" @click="emit('always')">始终允许此规则</button>
              </template>
            </div>
          </details>
          <button v-if="active && overlay" type="button" class="flat return-approval" @click="emit('returnApproval')">返回审批</button>
        </footer>
      </div>
      <p v-else class="review-note">该审批请求已不可用。</p>
    </section>
  </aside>
</template>
