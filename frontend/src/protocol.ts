export interface Workspace {
  id: string
  path: string
  name: string
  selected_path: string
  operation_path: string
  config_error: string
  mode: string
  models: { id: number; name: string; model: string }[]
}

export interface SessionRow {
  session_id: string
  title: string
  model: string | null
  modified_at: number
  size_bytes: number
}

export interface Message {
  role: 'user' | 'assistant' | 'tool'
  content: string
  tool_calls: { id: string; name: string; input: string }[]
  tool_results: { tool_call_id: string; content: string; is_error: boolean }[]
}

export interface Approval {
  id: string
  call_id: string
  name: string
  args: Record<string, unknown>
  reason: string
  allow_rule: string
}

export interface TimelineEvent {
  seq: number
  type: string
  workspace_id?: string
  session_id?: string
  run_id?: string
  text?: string
  name?: string
  args?: string
  call_id?: string
  result?: { text: string; is_error: boolean } | null
  message?: string
  approval?: Approval
  approval_id?: string
  decision?: string
  outcome?: string
  effects_possible?: boolean
  saved?: boolean
}

export interface Run {
  id: string
  workspace_id: string
  session_id: string
  status: 'running' | 'stopping' | 'finished'
  outcome: string | null
  message: string
  last_seq: number
  model: string
  saved: boolean
  timeline: TimelineEvent[]
  pending: Approval[]
  effects_possible: boolean
}

export interface SessionDetail {
  id: string
  title: string | null
  model: string | null
  operation_path: string
  saved: boolean
  history: Message[]
  run: Run | null
}

export type Active = { workspace_id: string; session_id: string; run_id: string; pending: boolean }

type Response<T> = Promise<{ ok: true; value: T } | { ok: false; code?: string; message: string }>
export type Decision = 'allow' | 'deny' | 'always'

export interface SendRequest {
  request_id: string
  model_id: number
  text: string
  use_original?: boolean
  discard_unsaved?: boolean
}

export interface Delivery {
  subscription?: string
  event?: TimelineEvent
  reset?: boolean
  expired?: boolean
  backendLost?: boolean
  disconnected?: boolean
}

type Runtime = { id: string; active: Active | null; unsaved: boolean }
interface Bridge {
  bootstrap(): Response<{ workspaces: Workspace[]; runtime: Runtime }>
  pickWorkspace(): Response<Workspace | null>
  reloadWorkspace(wid: string): Response<Workspace>
  listSessions(wid: string): Response<SessionRow[]>
  createSession(wid: string, key: string): Response<{ id: string }>
  getSession(wid: string, sid: string): Response<SessionDetail>
  startRun(wid: string, sid: string, body: SendRequest): Response<{ run_id: string }>
  getRun(wid: string, sid: string, rid: string): Response<Run>
  subscribe(wid: string, sid: string, rid: string, cursor: number, subscription: string): Response<null>
  unsubscribe(): Response<null>
  approve(wid: string, sid: string, rid: string, aid: string, decision: Decision): Response<unknown>
  stop(wid: string, sid: string, rid: string): Response<Run>
  runtime(): Response<Runtime>
  onEvent(callback: (delivery: Delivery) => void): () => void
}

declare global {
  interface Window { zhisway: Bridge }
}

export function applyEvent(run: Run, event: TimelineEvent): void {
  if (event.seq <= run.last_seq) return
  run.last_seq = event.seq
  switch (event.type) {
    case 'run.stopping':
      run.status = 'stopping'
      break
    case 'run.finished':
      run.status = 'finished'
      run.outcome = event.outcome ?? 'error'
      run.message = event.message ?? ''
      run.saved = event.saved ?? run.saved
      run.effects_possible = event.effects_possible ?? false
      break
    case 'approval.requested':
      if (event.approval) run.pending.push(event.approval)
      run.timeline.push(event)
      break
    case 'approval.settled':
      run.pending = run.pending.filter(item => item.id !== event.approval_id)
      run.timeline.push(event)
      break
    case 'assistant.delta': {
      const last = run.timeline.at(-1)
      if (last?.type === event.type) last.text = (last.text ?? '') + (event.text ?? '')
      else run.timeline.push(event)
      break
    }
    case 'usage':
    case 'run.started':
      break
    default:
      run.timeline.push(event)
  }
}
