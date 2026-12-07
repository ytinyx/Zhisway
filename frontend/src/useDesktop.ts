import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { applyEvent, modelReasoningLevels, newestSnapshot, type Active, type ChangeSession, type Decision, type Delivery, type PermissionMode, type ReasoningEffort, type RemoveWorkspace, type Run, type SendRequest,
  type SessionDetail, type SessionRow, type SubagentLaunch, type Workspace } from './protocol'

const bridge = window.zhisway
const freshKey = () => crypto.randomUUID()
type SendOptions = Pick<SendRequest, 'use_original' | 'discard_unsaved'>
type SubmitResult = { ok: true } | { ok: false; message: string; code?: string }

export function useDesktop(canWakeTeam: () => boolean) {
  const workspaces = ref<Workspace[]>([])
  const rows = ref<Record<string, SessionRow[]>>({})
  const wid = ref('')
  const sid = ref('')
  const detail = ref<SessionDetail | null>(null)
  const run = ref<Run | null>(null)
  const retained = ref<Run | null>(null)
  const activity = computed(() => run.value ?? retained.value)
  const submittingApproval = ref('')
  const teamApprovalCount = ref(0)
  const active = ref<Active | null>(null)
  const sideActive = ref<Active | null>(null)
  const ready = ref(false)
  const connecting = ref(true)
  const reconnecting = ref(false)
  const error = ref('')
  const submitBusy = ref(false)
  const retrySubagent = ref<SubagentLaunch | null>(null)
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
  let runtimeRevision = 0
  let wakingTeam = false
  let wakeRecoveryRevision = -1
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
    get: () => {
      const selected = selectedModel.value
      const effort = selected ? reasoningFor.value[selected.key] : undefined
      return effort && modelReasoningLevels(selected).includes(effort) ? effort : 'default'
    },
    set: effort => {
      const selected = selectedModel.value
      if (!selected) return
      if (effort === 'default') delete reasoningFor.value[selected.key]
      else if (modelReasoningLevels(selected).includes(effort)) reasoningFor.value[selected.key] = effort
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
    const revision = ++runtimeRevision
    const response = await bridge.runtime()
    if (response.ok && revision === runtimeRevision) {
      active.value = response.value.active
      sideActive.value = response.value.side_active ?? null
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
    teamApprovalCount.value = 0
    error.value = ''
    retryText = ''
    retrySubagent.value = null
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

  async function wakeTeam() {
    const session = detail.value
    if (wakingTeam || !ready.value || connecting.value || !session || session.archived || session.id !== sid.value ||
      document.visibilityState !== 'visible') return

    const workspaceId = wid.value
    const target = viewRevision.value
    const previousRun = run.value?.id
    const selected = selectedModel.value
    const allowStart = !!selected && wakeRecoveryRevision !== target && !reconnecting.value && !submitBusy.value &&
      !active.value && !runningHere.value && !run.value?.pending.length && !submittingApproval.value &&
      !archiveUnsaved.value && !draft.value && canWakeTeam() &&
      !Array.from(document.querySelectorAll('dialog[open], [aria-modal="true"]')).some(dialog => dialog.checkVisibility())
    wakingTeam = true
    try {
      const response = await bridge.wakeTeam(workspaceId, session.id, {
        model_id: selected?.id ?? 0, model_key: selected?.key, mode: permissionMode.value, allow_start: allowStart,
        reasoning_effort: reasoning.value === 'default' ? undefined : reasoning.value,
      }).catch(() => null)
      if (response?.ok && target === viewRevision.value) teamApprovalCount.value = response.value.approvals

      let snapshot = response?.ok ? response.value.session : null
      if (!response?.ok && allowStart) wakeRecoveryRevision = target
      if (!snapshot && wakeRecoveryRevision === target && target === viewRevision.value) {
        const recovered = await bridge.getSession(workspaceId, session.id).catch(() => null)
        if (recovered?.ok) {
          wakeRecoveryRevision = -1
          snapshot = recovered.value
        }
      }

      const accepted = snapshot?.run
      if (!snapshot || !accepted || accepted.origin !== 'team' || accepted.id === previousRun) return
      if (target !== viewRevision.value || previousRun !== run.value?.id) {
        if (runtimePoll !== undefined) await refreshRuntime().catch(() => {})
        return
      }
      retryText = ''
      retrySubagent.value = null
      detail.value = snapshot
      attach(accepted)
      if (accepted.status === 'finished') await finished(accepted)
    } finally {
      wakingTeam = false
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
    sideActive.value = response.value.runtime.side_active ?? null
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
        if (!active.value && !sideActive.value) {
          await openSession(item.id)
          if (saved.pending) error.value = '上次运行已中断，请核对已保存的历史。'
          return
        }
      }
    } catch { /* The saved selection is advisory. */ }
    if (active.value) await openSession(active.value.workspace_id, active.value.session_id)
    else if (sideActive.value?.main_session_id) {
      await openSession(sideActive.value.workspace_id, sideActive.value.main_session_id)
    }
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

  async function submit(options: SendOptions, task?: SubagentLaunch): Promise<SubmitResult> {
    const env = workspace.value
    const selected = selectedModel.value
    const effort = reasoning.value === 'default' ? undefined : reasoning.value
    const mode = permissionMode.value
    const text = task?.text ?? draft.value
    if (!env || !selected || !text.trim() || submitBusy.value || runningHere.value || runningElsewhere.value)
      return { ok: false, message: '当前无法发送，请检查工作区、模型和正在运行的回合。' }
    const previousKey = viewKey.value
    const target = viewRevision.value
    submitBusy.value = true
    error.value = ''
    let accepted = false
    try {
      let id = sid.value || emptySessions.get(previousKey)
      if (!id) {
        const key = keyFor.get(previousKey) ?? freshKey()
        keyFor.set(previousKey, key)
        const created = await bridge.createSession(env.id, key)
        if (!created.ok) {
          if (!task) error.value = created.message
          return created
        }
        id = created.value.id
        emptySessions.set(previousKey, id)
      }
      const key = env.id + '/' + id
      let request = requestFor.get(key)
      if (!request || request.text !== text || request.model_key !== selected.key || request.reasoning_effort !== effort || request.mode !== mode
          || request.subagent_type !== task?.role || !!request.fork_context !== !!task?.forkContext
          || !!request.use_original !== !!options.use_original
          || !!request.discard_unsaved !== !!options.discard_unsaved) {
        request = { request_id: freshKey(), text, model_id: selected.id, model_key: selected.key, reasoning_effort: effort,
          mode, ...options, ...(task ? { subagent_type: task.role, fork_context: task.forkContext } : {}) }
        requestFor.set(key, request)
      }
      const response = await bridge.startRun(env.id, id, request)
      if (!response.ok) {
        if (!task) error.value = response.message
        if (response.code === 'unsaved') archiveUnsaved.value = true
        return response
      }
      accepted = true
      requestFor.delete(key)
      emptySessions.delete(previousKey)
      keyFor.delete(previousKey)
      if (!task) {
        if (drafts.value[previousKey] === text) delete drafts.value[previousKey]
        if (key !== previousKey && drafts.value[key] === text) delete drafts.value[key]
      }
      if (viewRevision.value === target) {
        if (task && previousKey !== key && drafts.value[previousKey] !== undefined) {
          drafts.value[key] = drafts.value[previousKey]
          delete drafts.value[previousKey]
        }
        sid.value = id
        if (detail.value?.id !== id) detail.value = null
        retryText = text
        retrySubagent.value = task ?? null
        remember()
      }
      const snapshot = await bridge.getSession(env.id, id).catch(() => null)
      if (snapshot?.ok && viewRevision.value === target) {
        detail.value = snapshot.value
        attach(snapshot.value.run)
        if (snapshot.value.run?.status === 'finished') await finished(snapshot.value.run)
      }
      await Promise.allSettled([refreshRuntime(), readRows(env.id)])
      return { ok: true }
    } catch {
      if (accepted) return { ok: true }
      const message = '暂时无法连接本机服务，请重试。'
      if (!task) error.value = message
      return { ok: false, message }
    } finally {
      submitBusy.value = false
    }
  }

  function send(options: SendOptions = {}) { return submit(options) }
  function sendSubagent(task: SubagentLaunch, options: SendOptions = {}) {
    return submit(options, task)
  }

  async function ensureSideChatParent(): Promise<SubmitResult> {
    if (sid.value) return { ok: true }
    const workspaceId = wid.value
    if (!workspaceId) return { ok: false, message: '请先打开工作区。' }
    const target = viewRevision.value
    const previousKey = viewKey.value
    const key = keyFor.get(previousKey) ?? freshKey()
    keyFor.set(previousKey, key)
    const response = await bridge.createSession(workspaceId, key)
    if (!response.ok) return response
    if (target !== viewRevision.value) return { ok: false, message: '当前会话已切换。' }
    sid.value = response.value.id
    if (drafts.value[previousKey] !== undefined) {
      drafts.value[viewKey.value] = drafts.value[previousKey]
      delete drafts.value[previousKey]
    }
    keyFor.delete(previousKey)
    emptySessions.delete(previousKey)
    remember()
    return { ok: true }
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
    if (current.origin !== 'team' && !retrySubagent.value && !current.subagent && ['blocked', 'binding_unavailable'].includes(current.outcome ?? '')) {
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
      if (active.value?.run_id === run.value.id) active.value.pending = !!run.value.pending.length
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
    if (!run.value || run.value.origin === 'team' || retrySubagent.value || run.value.subagent) return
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
        if (ready.value && (sideActive.value || (active.value && !runningHere.value))) {
          const main = active.value
          void refreshRuntime().then(() => {
            if (main && !active.value) return readRows(main.workspace_id)
          }).catch(() => {})
        }
        void wakeTeam().catch(() => {})
      }, 850)
    }
    void bootstrap()
  })
  onBeforeUnmount(() => {
    viewRevision.value++
    removeListener?.()
    clearInterval(runtimePoll)
    runtimePoll = undefined
    cancelReconnect()
    void bridge?.unsubscribe()
  })

  return {
    workspaces, rows, wid, sid, detail, run, activity, submittingApproval, teamApprovalCount, active, sideActive, ready, connecting, reconnecting, error,
    submitBusy, archiveUnsaved, workspace, draft, model, reasoning, permissionMode, viewKey, viewRevision, runningHere, runningElsewhere,
    bootstrap, pick, reload, refreshModels, send, sendSubagent, retrySubagent, openSession, removeWorkspace, replaceWorkspaceDirectory, changeSession, approve, stop, retryDraft,
    listFileCheckpoints, previewFileRewind, applyFileRewind, ensureSideChatParent, refreshRuntime, readRows,
  }
}
