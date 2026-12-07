import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { newestSnapshot, type Active, type CreateSideChat, type Decision, type PermissionMode,
  type Run, type SendRequest, type SessionDetail, type SideChat } from './protocol'

type Parent = { workspaceId: string; sessionId: string }
type Result = { ok: true } | { ok: false; message: string; code?: string }

export function useSideChats(options: {
  parent: () => Parent
  viewRevision: () => number
  model: () => { id: number; key?: string } | undefined
  active: () => Active | null
  mode: () => PermissionMode
  ready: () => boolean
  blocked: () => boolean
  ensureParent: () => Promise<Result>
  refreshRuntime: () => Promise<void>
  refreshSessions: (workspaceId: string) => Promise<void>
}) {
  const opened = ref(false)
  const branches = ref<SideChat[]>([])
  const selected = ref<SideChat>()
  const detail = ref<SessionDetail>()
  const run = ref<Run | null>(null)
  const runId = ref('')
  const loading = ref(false)
  const submitting = ref(false)
  const creating = ref(false)
  const approving = ref(false)
  const deleting = ref(false)
  const error = ref('')
  const unsaved = ref(false)
  const drafts = ref<Record<string, string>>({})
  const priorSelection = new Map<string, string>()
  const parentByBranch = new Map<string, Parent>()
  const pendingCreates = new Map<string, { signature: string; request: CreateSideChat }>()
  const pendingSends = new Map<string, SendRequest>()
  const parentKey = computed(() => {
    const { workspaceId, sessionId } = options.parent()
    return workspaceId + '/' + sessionId
  })
  const newDraftKey = (parent: string) => 'new:' + parent
  const branchKey = computed(() => selected.value
    ? options.parent().workspaceId + '/' + selected.value.id
    : newDraftKey(parentKey.value))
  const draft = computed({
    get: () => drafts.value[branchKey.value] ?? '',
    set: text => { drafts.value[branchKey.value] = text },
  })
  const activeForSelection = computed(() => {
    const active = options.active()
    return active?.workspace_id === options.parent().workspaceId && active.session_id === selected.value?.id
      ? active : null
  })
  const runningId = computed(() => {
    const localId = runId.value
    if (localId && (run.value?.id !== localId || run.value.status !== 'finished')) return localId
    const activeId = activeForSelection.value?.run_id
    return activeId && (run.value?.id !== activeId || run.value.status !== 'finished') ? activeId : ''
  })
  const running = computed(() => !!runningId.value)
  const runningElsewhere = computed(() => !!options.active() && !activeForSelection.value)
  const busy = computed(() => submitting.value || creating.value || deleting.value)
  let selectionRevision = 0
  let listRevision = 0
  let parentViewRevision = options.viewRevision()
  let timer: ReturnType<typeof setInterval> | undefined
  let polling = false

  function setError(message = '', code?: string) {
    error.value = message
    unsaved.value = code === 'unsaved'
  }

  function clearSelection() {
    selectionRevision++
    selected.value = undefined
    detail.value = undefined
    run.value = null
    runId.value = ''
  }

  watch(parentKey, (key, previousKey) => {
    const revision = options.viewRevision()
    const { workspaceId, sessionId } = options.parent()
    const savedCurrentDraft = revision === parentViewRevision && !!sessionId && previousKey === workspaceId + '/'
    parentViewRevision = revision
    if (savedCurrentDraft) {
      const previousDraft = newDraftKey(previousKey)
      if (drafts.value[previousDraft] !== undefined) {
        drafts.value[newDraftKey(key)] = drafts.value[previousDraft]
        delete drafts.value[previousDraft]
      }
      return
    }
    clearSelection()
    listRevision++
    opened.value = false
    branches.value = []
    loading.value = false
    setError()
  }, { flush: 'sync' })

  function rememberBranches(parent: Parent, list: SideChat[]) {
    for (const branch of list) parentByBranch.set(parent.workspaceId + '/' + branch.id, parent)
  }

  function restoreBlockedDraft(current: Run | null) {
    if (current?.status !== 'finished' || draft.value ||
        !['blocked', 'binding_unavailable'].includes(current.outcome ?? '')) return
    draft.value = current.timeline.find(item => item.type === 'user.message')?.text ?? ''
  }

  async function loadSession(revision: number, workspaceId: string, branchId: string, acceptedRunId?: string) {
    const response = await window.zhisway.getSession(workspaceId, branchId).catch(() => null)
    if (revision !== selectionRevision) return
    if (response?.ok) {
      detail.value = response.value
      if (!acceptedRunId || response.value.run?.id === acceptedRunId) {
        run.value = response.value.run
        runId.value = run.value?.id ?? ''
        restoreBlockedDraft(run.value)
      }
      setError()
    } else if (!acceptedRunId && !running.value) {
      setError(response?.message ?? '无法读取侧边会话。', response?.code)
    }
  }

  async function choose(branchId: string) {
    const branch = branches.value.find(item => item.id === branchId)
    if (!branch) return
    const revision = ++selectionRevision
    selected.value = branch
    priorSelection.set(parentKey.value, branch.id)
    detail.value = undefined
    run.value = null
    runId.value = ''
    loading.value = true
    setError()
    const { workspaceId } = options.parent()
    await loadSession(revision, workspaceId, branch.id)
    if (revision === selectionRevision) loading.value = false
  }

  async function open(branchId?: string) {
    const parent = options.parent()
    opened.value = true
    setError()
    if (!parent.sessionId) return
    loading.value = true
    const revision = ++listRevision
    const response = await window.zhisway.listSideChats(parent.workspaceId, parent.sessionId).catch(() => null)
    if (revision !== listRevision) return
    loading.value = false
    if (!response?.ok) {
      setError(response?.message ?? '无法读取侧边会话列表。', response?.code)
      return
    }
    branches.value = response.value
    rememberBranches(parent, branches.value)
    const active = options.active()
    const current = active?.workspace_id === parent.workspaceId && active.main_session_id === parent.sessionId
      ? active.session_id : undefined
    const id = branchId ?? current ?? priorSelection.get(parentKey.value)
    const next = id === '' ? undefined : branches.value.find(item => item.id === id) ?? branches.value[0]
    if (next) await choose(next.id)
    else clearSelection()
  }

  function startNew() {
    if (busy.value || loading.value) return
    priorSelection.set(parentKey.value, '')
    clearSelection()
    setError()
  }

  function close() {
    opened.value = false
  }

  async function send(discardUnsaved = false, useOriginal = false): Promise<void> {
    const branch = selected.value
    const text = draft.value.trim()
    if (!text || loading.value || running.value || runningElsewhere.value || submitting.value || options.blocked()) return
    if (!branch) {
      if (!busy.value) await create(text, discardUnsaved, useOriginal)
      return
    }
    if (branch.model_id < 0) return
    const { workspaceId } = options.parent()
    const key = branchKey.value
    const revision = selectionRevision
    const mode = options.mode()
    let request = pendingSends.get(key)
    if (!request || request.text !== text || request.mode !== mode ||
        !!request.discard_unsaved !== discardUnsaved || !!request.use_original !== useOriginal) {
      request = {
        request_id: crypto.randomUUID(), model_id: branch.model_id, model_key: branch.model_key,
        text, mode, discard_unsaved: discardUnsaved, use_original: useOriginal,
      }
      pendingSends.set(key, request)
    }

    submitting.value = true
    setError()
    try {
      const response = await window.zhisway.startRun(workspaceId, branch.id, request).catch(() => null)
      if (!response?.ok) {
        if (revision === selectionRevision) {
          setError(response?.message ?? '暂时无法发送侧边消息，请重试。', response?.code)
        }
        return
      }
      pendingSends.delete(key)
      if (drafts.value[key]?.trim() === text) delete drafts.value[key]
      if (revision === selectionRevision) {
        run.value = null
        runId.value = response.value.run_id
        await loadSession(revision, workspaceId, branch.id, response.value.run_id)
      }
      await options.refreshRuntime().catch(() => {})
    } finally {
      submitting.value = false
    }
  }

  async function create(text: string, discard: boolean, useOriginal: boolean) {
    const model = options.model()
    if (!model) return
    const revision = options.viewRevision()
    creating.value = true
    setError()
    try {
      const context = await options.ensureParent()
      if (revision !== options.viewRevision()) return
      if (!context.ok) {
        setError(context.message, context.code)
        return
      }
      const parent = options.parent()
      const key = parentKey.value
      const signature = JSON.stringify([text, model.key ?? model.id])
      let pending = pendingCreates.get(key)
      if (!pending || pending.signature !== signature) {
        pending = { signature, request: {
          request_id: crypto.randomUUID(), model_id: model.id, model_key: model.key,
          title: Array.from(text.replace(/\s+/gu, ' ')).slice(0, 75).join(''),
        } }
        pendingCreates.set(key, pending)
      }
      const response = await window.zhisway.createSideChat(parent.workspaceId, parent.sessionId, pending.request)
      if (!response.ok) {
        if (revision === options.viewRevision()) setError(response.message, response.code)
        return
      }
      pendingCreates.delete(key)
      rememberBranches(parent, [response.value])
      void options.refreshSessions(parent.workspaceId).catch(() => {})
      if (key !== parentKey.value || revision !== options.viewRevision()) return

      opened.value = true
      branches.value = [response.value, ...branches.value.filter(branch => branch.id !== response.value.id)]
      await choose(response.value.id)
      if (key === parentKey.value && revision === options.viewRevision() && selected.value?.id === response.value.id) {
        if (drafts.value[newDraftKey(key)]?.trim() === text) delete drafts.value[newDraftKey(key)]
        draft.value = text
        await send(discard, useOriginal)
      }
    } catch {
      if (revision === options.viewRevision()) setError('暂时无法创建侧边会话，请重试。')
    } finally {
      creating.value = false
    }
  }

  async function poll() {
    const branch = selected.value
    const id = runningId.value
    if (!branch || !options.ready() || !id || submitting.value || polling) return
    polling = true
    const { workspaceId } = options.parent()
    const revision = selectionRevision
    try {
      const response = await window.zhisway.getRun(workspaceId, branch.id, id).catch(() => null)
      if (revision !== selectionRevision || id !== runningId.value) return
      if (response?.ok) {
        run.value = run.value?.id === id ? newestSnapshot(run.value, response.value) : response.value
        runId.value = id
        restoreBlockedDraft(run.value)
        if (run.value.status === 'finished') await options.refreshRuntime().catch(() => {})
      } else if (response?.code === 'expired') {
        await loadSession(revision, workspaceId, branch.id)
      }
    } finally {
      polling = false
    }
  }

  async function decide(decision: Decision) {
    const current = run.value
    const approval = current?.pending[0]
    if (!current || !approval || approving.value) return
    approving.value = true
    try {
      const response = await window.zhisway.approve(
        current.workspace_id, current.session_id, current.id, approval.id, decision,
      ).catch(() => null)
      if (run.value?.id === current.id && !response?.ok) setError(response?.message ?? '未能提交审批。')
      await poll()
    } finally {
      approving.value = false
    }
  }

  async function stop() {
    const branch = selected.value
    const id = runningId.value
    if (!branch || !id) return
    const revision = selectionRevision
    const { workspaceId } = options.parent()
    const response = await window.zhisway.stop(workspaceId, branch.id, id).catch(() => null)
    if (revision !== selectionRevision || runningId.value !== id) return
    if (response?.ok) {
      run.value = run.value?.id === id ? newestSnapshot(run.value, response.value) : response.value
      runId.value = id
      if (run.value.status === 'finished') await options.refreshRuntime().catch(() => {})
    } else setError(response?.message ?? '未能停止侧边回复。')
  }

  async function remove(): Promise<boolean> {
    const branch = selected.value
    if (!branch || running.value || busy.value || options.blocked()) return false
    const revision = selectionRevision
    const { workspaceId } = options.parent()
    const key = branchKey.value
    deleting.value = true
    setError()
    try {
      const response = await window.zhisway.deleteSession(workspaceId, branch.id).catch(() => null)
      if (!response?.ok) {
        if (revision === selectionRevision) setError(response?.message ?? '暂时无法删除侧边会话。')
        return false
      }
      parentByBranch.delete(key)
      pendingSends.delete(key)
      delete drafts.value[key]
      if (revision === selectionRevision) {
        branches.value = branches.value.filter(item => item.id !== branch.id)
        if (branches.value.length) await choose(branches.value[0].id)
        else {
          priorSelection.delete(parentKey.value)
          clearSelection()
        }
      }
      return true
    } finally {
      deleting.value = false
    }
  }

  onMounted(() => { timer = setInterval(() => void poll(), 450) })
  onBeforeUnmount(() => {
    clearInterval(timer)
    selectionRevision++
    listRevision++
  })

  return {
    opened, branches, selected, detail, run, draft, loading, submitting, approving, busy,
    running, runningElsewhere, error, unsaved, open, close, startNew, choose, send, stop, decide, remove,
    branchParent: (workspaceId: string, branchId: string) => parentByBranch.get(workspaceId + '/' + branchId),
  }
}
