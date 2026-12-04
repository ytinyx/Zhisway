import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { applyEvent, newestSnapshot, type Active, type ChangeSession, type Decision, type Delivery, type PermissionMode, type ReasoningEffort, type RemoveWorkspace, type Run, type SendRequest,
  type SessionDetail, type SessionRow, type Workspace } from './protocol'

const bridge = window.zhisway
const freshKey = () => crypto.randomUUID()

export function useDesktop() {
  const workspaces = ref<Workspace[]>([])
  const rows = ref<Record<string, SessionRow[]>>({})
  const wid = ref('')
  const sid = ref('')
  const detail = ref<SessionDetail | null>(null)
  const run = ref<Run | null>(null)
  const retained = ref<Run | null>(null)
  const activity = computed(() => run.value ?? retained.value)
  const submittingApproval = ref('')
  const active = ref<Active | null>(null)
  const ready = ref(false)
  const connecting = ref(true)
  const reconnecting = ref(false)
  const error = ref('')
  const submitBusy = ref(false)
  const archiveUnsaved = ref(false)
  const modelFor = ref<Record<string, string>>({})
  const reasoningFor = ref<Record<string, ReasoningEffort>>({})
  const modeFor = ref<Record<string, PermissionMode>>({})
  const drafts = ref<Record<string, string>>({})
  const viewRevision = ref(0)
  const keyFor = new Map<string, string>()
  const requestFor = new Map<string, SendRequest>()
  const emptySessions = new Map<string, string>()
  const rowRequests = new Map<string, number>()
  let subscription = ''
  let reconnectTimer: ReturnType<typeof setTimeout> | undefined
  let removeListener: (() => void) | undefined
  let instance = ''
  let retryText = ''
  let modelRefreshRevision = 0
  let runtimePoll: ReturnType<typeof setInterval> | undefined
  const workspace = computed(() => workspaces.value.find(item => item.id === wid.value))
  const viewKey = computed(() => wid.value + '/' + (sid.value || 'new'))
  const draft = computed({
    get: () => drafts.value[viewKey.value] ?? '',
    set: text => { drafts.value[viewKey.value] = text },
  })
  const permissionMode = computed<PermissionMode>({
    get: () => modeFor.value[wid.value] ?? 'default',
    set: mode => { modeFor.value[wid.value] = mode },
  })
  const model = computed({
    get: () => {
      const env = workspace.value
      if (!env) return -1
      const selected = env.models.find(item => item.key === modelFor.value[wid.value])
      const archived = env.models.filter(item => item.model === detail.value?.model)
      return selected?.id ?? (archived.length === 1 ? archived[0].id : undefined)
        ?? env.default_model_id ?? (env.models.length === 1 ? env.models[0].id : -1)
    },
    set: id => {
      const selected = workspace.value?.models.find(item => item.id === id)
      if (selected) modelFor.value[wid.value] = selected.key
      else delete modelFor.value[wid.value]
    },
  })
  const selectedModel = computed(() => workspace.value?.models.find(item => item.id === model.value))
  const reasoning = computed<ReasoningEffort | 'default'>({
    get: () => selectedModel.value?.reasoning ? reasoningFor.value[selectedModel.value.key] ?? 'default' : 'default',
    set: effort => {
      const selected = selectedModel.value
      if (!selected?.reasoning) return
      if (effort === 'default') delete reasoningFor.value[selected.key]
      else reasoningFor.value[selected.key] = effort
    },
  })
  const runningHere = computed(() => !!run.value && run.value.status !== 'finished')
  const runningElsewhere = computed(() => !!active.value
    && (active.value.workspace_id !== wid.value || active.value.session_id !== sid.value))

  async function readRows(id: string) {
    const request = (rowRequests.get(id) ?? 0) + 1
    rowRequests.set(id, request)
    const response = await bridge.listSessions(id)
    if (response.ok && rowRequests.get(id) === request) rows.value[id] = response.value
  }

  const changeSession: ChangeSession = async (id, sessionId, change) => {
    const response = 'remove' in change ? await bridge.deleteSession(id, sessionId)
      : 'title' in change ? await bridge.renameSession(id, sessionId, change.title)
      : await bridge.setSessionArchived(id, sessionId, change.archived)
    if (!response.ok) return response

    const sessions = (rows.value[id] ?? []).filter(row => row.session_id !== sessionId)
    const result = response.value
    const selected = wid.value === id && sid.value === sessionId
    if ('removed' in result || result.archived) {
      rows.value[id] = sessions
      if ('removed' in result) {
        const key = id + '/' + sessionId
        delete drafts.value[key]
        keyFor.delete(key)
        requestFor.delete(key)
      }
      if (selected) void openSession(id)
    } else {
      rows.value[id] = [...sessions, result].sort((left, right) => right.modified_at - left.modified_at)
      if (selected && detail.value) detail.value = { ...detail.value, title: result.title }
    }
    // Keep the acknowledged change visible if the follow-up list refresh fails.
    void readRows(id).catch(() => {})
    return response
  }

  async function refreshRuntime() {
    const response = await bridge.runtime()
    if (response.ok) {
      active.value = response.value.active
      archiveUnsaved.value = response.value.unsaved
      remember()
    }
  }

  function remember() {
    if (workspace.value) localStorage.setItem('zhisway.selection', JSON.stringify({
      path: workspace.value.path, sid: sid.value, instance,
      pending: active.value?.workspace_id === wid.value && active.value?.session_id === sid.value,
    }))
  }

  function cancelReconnect() {
    clearTimeout(reconnectTimer)
    reconnecting.value = false
  }

  async function openSession(id: string, sessionId = '') {
    const target = ++viewRevision.value
    cancelReconnect()
    subscription = ''
    void bridge.unsubscribe()
    wid.value = id
    sid.value = sessionId
    detail.value = null
    run.value = null
    retained.value = null
    error.value = ''
    retryText = ''
    remember()
    void refreshRuntime()
    if (!sessionId) return
    const response = await bridge.getSession(id, sessionId)
    if (target !== viewRevision.value) return
    if (!response.ok) {
      error.value = response.message
      return
    }
    detail.value = response.value
    attach(response.value.run)
    if (response.value.run?.status === 'finished') await finished(response.value.run)
    if (!response.value.run && response.value.activity_run_id) {
      const prior = await bridge.getRun(id, sessionId, response.value.activity_run_id)
      if (prior.ok && viewRevision.value === target && !run.value) retained.value = prior.value
    }
  }

  function attach(value: Run | null) {
    run.value = value
    if (value && value.status !== 'finished') {
      active.value = {
        workspace_id: value.workspace_id, session_id: value.session_id, run_id: value.id, pending: !!value.pending.length,
      }
      subscription = freshKey()
      remember()
      void bridge.subscribe(value.workspace_id, value.session_id, value.id, value.last_seq, subscription)
    }
  }

  async function bootstrap() {
    if (!bridge) { error.value = '请从桌面入口启动知隧。'; connecting.value = false; return }
    connecting.value = true
    error.value = ''
    const response = await bridge.bootstrap()
    connecting.value = false
    ready.value = response.ok
    if (!response.ok) { error.value = response.message; return }
    workspaces.value = response.value.workspaces
    active.value = response.value.runtime.active
    archiveUnsaved.value = response.value.runtime.unsaved
    instance = response.value.runtime.id
    await Promise.all(workspaces.value.map(item => readRows(item.id)))
    try {
      const saved = JSON.parse(localStorage.getItem('zhisway.selection') ?? 'null')
      const item = saved && workspaces.value.find(item => item.path === saved.path)
      if (item) {
        const sameActive = active.value?.workspace_id === item.id && active.value?.session_id === saved.sid
        const exists = rows.value[item.id]?.some(row => row.session_id === saved.sid)
        if (!saved.sid || exists || sameActive) {
          await openSession(item.id, saved.sid)
          if (saved.instance !== instance && saved.pending) error.value = '上次运行已中断，请核对已保存的历史。'
          return
        }
        if (!active.value) {
          await openSession(item.id)
          if (saved.pending) error.value = '上次运行已中断，请核对已保存的历史。'
          return
        }
      }
    } catch { /* The saved selection is advisory. */ }
    if (active.value) await openSession(active.value.workspace_id, active.value.session_id)
  }

  async function pick() {
    const response = await bridge.pickWorkspace()
    if (!response.ok) { error.value = response.message; return }
    if (!response.value) return
    const selected = response.value
    workspaces.value = [selected, ...workspaces.value.filter(item => item.id !== selected.id)]
    await openSession(selected.id)
    await readRows(selected.id)
    return selected.id
  }

  async function replaceWorkspaceDirectory(id: string, token: string) {
    const response = await bridge.replaceWorkspaceDirectory(id, token)
    if (!response.ok) return response
    const replacement = response.value
    workspaces.value = workspaces.value.map(item => item.id === id ? replacement : item)
    if (id !== replacement.id) {
      rowRequests.set(id, (rowRequests.get(id) ?? 0) + 1)
      delete rows.value[id]
      delete modeFor.value[id]
      if (wid.value === id) await openSession(replacement.id)
    }
    void readRows(replacement.id).catch(() => {})
    return response
  }

  const removeWorkspace: RemoveWorkspace = async id => {
    const response = await bridge.removeWorkspace(id)
    if (!response.ok) return response
    workspaces.value = workspaces.value.filter(item => item.id !== id)
    rowRequests.set(id, (rowRequests.get(id) ?? 0) + 1)
    delete rows.value[id]
    delete modeFor.value[id]
    if (wid.value === id) {
      await openSession('')
      try { localStorage.removeItem('zhisway.selection') }
      catch { /* The saved selection is advisory. */ }
    }
    return response
  }

  async function reload() {
    const response = await bridge.reloadWorkspace(wid.value)
    if (response.ok) {
      workspaces.value = workspaces.value.map(item => item.id === response.value.id ? response.value : item)
      await readRows(response.value.id)
      error.value = ''
    } else error.value = response.message
  }

  async function refreshModels() {
    const revision = ++modelRefreshRevision
    const results = await Promise.allSettled(workspaces.value.map(({ id }) => bridge.getWorkspace(id)))
    if (modelRefreshRevision !== revision) return
    const updated = new Map<string, Workspace>()
    for (const result of results) {
      if (result.status === 'fulfilled' && result.value.ok) updated.set(result.value.value.id, result.value.value)
    }
    workspaces.value = workspaces.value.map(item => {
      const current = updated.get(item.id)
      if (!current || current.path !== item.path) return item
      const { models, default_model_id, config_error } = current
      return { ...item, models, default_model_id, config_error }
    })
  }

  async function send(options: { use_original?: boolean; discard_unsaved?: boolean } = {}) {
    const env = workspace.value
    const selected = selectedModel.value
    const effort = reasoning.value === 'default' ? undefined : reasoning.value
    const mode = permissionMode.value
    const text = draft.value
    if (!env || !selected || !text.trim() || submitBusy.value || runningHere.value || runningElsewhere.value) return
    const previousKey = viewKey.value
    const target = viewRevision.value
    submitBusy.value = true
    error.value = ''
    try {
      let id = sid.value || emptySessions.get(previousKey)
      if (!id) {
        const key = keyFor.get(previousKey) ?? freshKey()
        keyFor.set(previousKey, key)
        const created = await bridge.createSession(env.id, key)
        if (!created.ok) { error.value = created.message; return }
        id = created.value.id
        emptySessions.set(previousKey, id)
      }
      const key = env.id + '/' + id
      let request = requestFor.get(key)
      if (!request || request.text !== text || request.model_key !== selected.key || request.reasoning_effort !== effort || request.mode !== mode
          || !!request.use_original !== !!options.use_original || !!request.discard_unsaved !== !!options.discard_unsaved) {
        request = { request_id: freshKey(), text, model_id: selected.id, model_key: selected.key, reasoning_effort: effort, mode, ...options }
        requestFor.set(key, request)
      }
      const response = await bridge.startRun(env.id, id, request)
      if (!response.ok) {
        error.value = response.message
        if (response.code === 'unsaved') archiveUnsaved.value = true
        return
      }
      requestFor.delete(key)
      emptySessions.delete(previousKey)
      keyFor.delete(previousKey)
      drafts.value[previousKey] = ''
      if (viewRevision.value === target) {
        sid.value = id
        if (detail.value?.id !== id) detail.value = null
        retryText = text
        remember()
      }
      const snapshot = await bridge.getSession(env.id, id)
      if (snapshot.ok && viewRevision.value === target) {
        detail.value = snapshot.value
        attach(snapshot.value.run)
        if (snapshot.value.run?.status === 'finished') await finished(snapshot.value.run)
      }
      await Promise.all([refreshRuntime(), readRows(env.id)])
    } finally {
      submitBusy.value = false
    }
  }

  async function resubscribe(expired = false) {
    const current = run.value
    if (!current) return
    const target = viewRevision.value
    if (expired) {
      await openSession(current.workspace_id, current.session_id)
      return
    }
    const snapshot = await bridge.getRun(current.workspace_id, current.session_id, current.id)
    if (target !== viewRevision.value || current.id !== run.value?.id) return
    if (snapshot.ok) {
      cancelReconnect()
      const selected = newestSnapshot(run.value, snapshot.value)
      attach(selected)
      if (selected.status === 'finished') await finished(selected)
    } else if (snapshot.code === 'expired') {
      await openSession(current.workspace_id, current.session_id)
    } else {
      reconnecting.value = true
      reconnectTimer = setTimeout(() => void resubscribe(), 500)
    }
  }

  async function finished(current: Run) {
    if (['blocked', 'binding_unavailable'].includes(current.outcome ?? '')) {
      draft.value = retryText || current.timeline.find(item => item.type === 'user.message')?.text || ''
    }
    if (active.value?.run_id === current.id) active.value = null
    await Promise.all([refreshRuntime(), readRows(current.workspace_id)])
  }

  function delivered(data: Delivery) {
    if (data.backendLost) {
      ready.value = false
      error.value = '本机服务已中断，重新连接后可核对已保存的会话。'
      cancelReconnect()
      return
    }
    if (subscription !== data.subscription || !run.value) return
    if (data.reset) { void resubscribe(data.expired); return }
    if (data.disconnected) {
      reconnecting.value = true
      reconnectTimer = setTimeout(() => void resubscribe(), 350)
      return
    }
    const event = data.event
    if (!event || event.run_id !== run.value.id || event.seq <= run.value.last_seq) return
    if (event.seq !== run.value.last_seq + 1) { void resubscribe(); return }
    applyEvent(run.value, event)
    if (event.type === 'approval.requested' || event.type === 'approval.settled') {
      if (active.value) active.value.pending = !!run.value.pending.length
    }
    if (run.value.status === 'finished') void finished(run.value)
  }

  async function approve(id: string, decision: Decision) {
    const current = run.value
    if (!current || submittingApproval.value === id || !current.pending.some(item => item.id === id)) return
    submittingApproval.value = id
    try {
      const response = await bridge.approve(current.workspace_id, current.session_id, current.id, id, decision)
      if (run.value?.id !== current.id) return
      if (!response.ok) error.value = response.message
      if (run.value.pending.some(item => item.id === id)) await resubscribe()
    } finally {
      if (submittingApproval.value === id) submittingApproval.value = ''
    }
  }

  async function stop() {
    const current = run.value
    if (!current || current.status === 'finished') return
    const response = await bridge.stop(current.workspace_id, current.session_id, current.id)
    if (!response.ok) error.value = response.message
    else if (run.value?.id === current.id && response.value.last_seq >= run.value.last_seq) {
      run.value = response.value
      if (run.value.status === 'finished') await finished(run.value)
    }
  }

  function retryDraft() {
    if (!run.value) return
    draft.value = run.value.effects_possible ? '' : retryText || run.value.timeline.find(item => item.type === 'user.message')?.text || ''
  }

  function listFileCheckpoints() {
    return bridge.listFileCheckpoints(wid.value, sid.value)
  }

  function previewFileRewind(checkpointId: string) {
    return bridge.previewFileRewind(wid.value, sid.value, checkpointId, permissionMode.value)
  }

  async function applyFileRewind(previewId: string) {
    const revision = viewRevision.value
    const workspaceId = wid.value
    const sessionId = sid.value
    const result = await bridge.applyFileRewind(workspaceId, sessionId, previewId, permissionMode.value)
    if (result.ok && viewRevision.value === revision) {
      if (run.value) run.value = { ...run.value, changes: [], changes_incomplete: false }
      if (retained.value) retained.value = { ...retained.value, changes: [], changes_incomplete: false }
      const updated = await bridge.getSession(workspaceId, sessionId).catch(() => null)
      if (updated?.ok && viewRevision.value === revision) {
        detail.value = updated.value
        run.value = updated.value.run
        if (retained.value?.id !== updated.value.activity_run_id) retained.value = null
      }
    }
    return result
  }

  onMounted(() => {
    if (bridge) {
      removeListener = bridge.onEvent(delivered)
      runtimePoll = setInterval(() => {
        if (ready.value && active.value && !runningHere.value) {
          const owner = active.value.workspace_id
          void refreshRuntime().then(() => { if (!active.value) void readRows(owner) })
        }
      }, 850)
    }
    void bootstrap()
  })
  onBeforeUnmount(() => { removeListener?.(); clearInterval(runtimePoll); cancelReconnect(); void bridge?.unsubscribe() })

  return {
    workspaces, rows, wid, sid, detail, run, activity, submittingApproval, active, ready, connecting, reconnecting, error,
    submitBusy, archiveUnsaved, workspace, draft, model, reasoning, permissionMode, viewKey, runningHere, runningElsewhere,
    bootstrap, pick, reload, refreshModels, send, openSession, removeWorkspace, replaceWorkspaceDirectory, changeSession, approve, stop, retryDraft,
    listFileCheckpoints, previewFileRewind, applyFileRewind,
  }
}
