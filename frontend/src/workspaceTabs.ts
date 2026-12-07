import { ref } from 'vue'

export type WorkspaceTabKind = 'home' | 'files' | 'changes' | 'request' | 'side-chat'
export type WorkspaceTab = { id: string; kind: WorkspaceTabKind }

export const workspaceTabLabels: Record<WorkspaceTabKind, string> = {
  home: '新标签页', files: '文件', changes: '变更', request: '当前请求', 'side-chat': '侧边聊天',
}

export function useWorkspaceTabs() {
  const tabs = ref<WorkspaceTab[]>([])
  const selected = ref('')
  const visible = ref(false)
  let nextId = 0

  function select(id: string) {
    selected.value = id
    visible.value = true
  }

  function add(kind: WorkspaceTabKind = 'home') {
    const tab = { id: 'workbench-tab-' + ++nextId, kind }
    tabs.value.push(tab)
    select(tab.id)
  }

  function open(kind: WorkspaceTabKind) {
    const existing = tabs.value.find(tab => tab.id === selected.value && tab.kind === kind)
      ?? tabs.value.find(tab => tab.kind === kind)
    if (existing) select(existing.id)
    else add(kind)
  }

  function reveal() {
    if (tabs.value.length) visible.value = true
    else add()
  }

  function close(id: string) {
    const index = tabs.value.findIndex(tab => tab.id === id)
    if (index === -1) return
    tabs.value.splice(index, 1)
    if (selected.value !== id) return
    selected.value = (tabs.value[index] ?? tabs.value[index - 1])?.id ?? ''
    if (!selected.value) visible.value = false
  }

  return { tabs, selected, visible, add, select, open, reveal, close }
}
