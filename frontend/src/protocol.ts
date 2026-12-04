export type PermissionMode = 'default' | 'acceptEdits' | 'plan' | 'bypassPermissions'

export interface WorkspaceFileEntry {
  name: string
  path: string
  directory: boolean
}

export interface Workspace {
  id: string
  path: string
  name: string
  selected_path: string
  operation_path: string
  config_error: string
  mode: string
  models: WorkspaceModel[]
  default_model_id: number | null
}

export interface WorkspaceModel {
  id: number
  key: string
  name: string
  model: string
  provider: string
  reasoning: boolean
}

export interface CatalogModel {
  model: string
  name: string
  context_window: number
  context_window_override?: number
  reasoning: boolean
}

export interface DesktopModelProvider {
  id: string
  name: string
  protocol: 'openai' | 'anthropic'
  base_url: string | null
  has_api_key: boolean
  models: CatalogModel[]
}

export interface ModelProviderInput {
  name: string
  protocol: DesktopModelProvider['protocol']
  base_url: string | null
  api_key?: string
  models: { model: string; name?: string; context_window?: number; reasoning?: boolean }[]
}

export interface DiscoverProviderModelsInput extends Pick<ModelProviderInput, 'protocol' | 'base_url' | 'api_key'> {
  provider_id?: string
}

export interface ModelProviderCatalog {
  providers: DesktopModelProvider[]
  default_model: { provider_id: string; model: string } | null
}

export type ReasoningEffort = 'low' | 'medium' | 'high'

export interface SessionRow {
  session_id: string
  title: string
  archived: boolean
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
  operation_dir: string
}

export interface ToolResult {
  text: string
  is_error: boolean
  status?: 'succeeded' | 'failed' | 'denied' | 'cancelled'
  exit_code?: number | null
}

export interface FileChange {
  key: string
  path: string
  call_id: string
  kind: 'added' | 'modified'
  added: number | null
  removed: number | null
  steps: number
  commits?: { call_id: string; before_size: number | null; after_size: number | null }[]
  rows: {
    kind: 'context' | 'add' | 'remove'
    line: number
    old_line?: number | null
    new_line?: number | null
    text: string
    ending: string
  }[]
  preview: 'ready' | 'unavailable' | 'discontinuous' | 'redacted'
  truncated: boolean
}

export interface TimelineEvent {
  seq: number
  type: string
  elapsed_ms?: number
  workspace_id?: string
  session_id?: string
  run_id?: string
  text?: string
  name?: string
  args?: string
  file_path?: string | null
  call_id?: string
  result?: ToolResult | null
  key?: string
  change?: FileChange | null
  incomplete?: boolean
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
  elapsed_ms?: number
  model: string
  mode: PermissionMode
  saved: boolean
  timeline: TimelineEvent[]
  pending: Approval[]
  changes: FileChange[]
  changes_incomplete: boolean
  effects_possible: boolean
}

export interface SessionDetail {
  id: string
  title: string | null
  archived: boolean
  model: string | null
  operation_path: string
  saved: boolean
  history: Message[]
  run: Run | null
  activity_run_id: string | null
}

export type Active = { workspace_id: string; session_id: string; run_id: string; pending: boolean }

type Response<T> = Promise<{ ok: true; value: T } | { ok: false; code?: string; message: string }>
export type RemoveWorkspace = (workspace: string) => Response<null>
export type WorkspaceDirectoryChoice = { path: string; token: string }
export type EditWorkspace = (workspace: Workspace, name: string, token?: string) => Response<Workspace>
export type SessionChange = { title: string } | { archived: boolean } | { remove: true }
export type ChangeSession = (
  workspace: string, session: string, change: SessionChange,
) => Response<SessionRow | { removed: boolean }>
export type Decision = 'allow' | 'deny' | 'always'

export interface FileCheckpoint {
  id: string
  label: string
  timestamp: number
}

export interface FileRewindPreview {
  preview_id: string
  checkpoint_id: string
  changes: { path: string; action: 'restore' | 'remove' }[]
}

export interface FileRewindResult {
  checkpoint_id: string
  paths: string[]
}

export interface SendRequest {
  request_id: string
  model_id: number
  model_key?: string
  reasoning_effort?: ReasoningEffort
  mode?: PermissionMode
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
  listModelProviders(): Response<ModelProviderCatalog>
  discoverProviderModels(input: DiscoverProviderModelsInput): Response<{ models: string[] }>
  addModelProvider(input: ModelProviderInput): Response<ModelProviderCatalog>
  updateModelProvider(id: string, input: ModelProviderInput): Response<ModelProviderCatalog>
  removeModelProvider(id: string): Response<ModelProviderCatalog>
  setDefaultModel(providerId: string, model: string): Response<ModelProviderCatalog>
  getWorkspace(wid: string): Response<Workspace>
  listWorkspaceFiles(wid: string, directory: string): Response<{ entries: WorkspaceFileEntry[]; truncated: boolean }>
  pickWorkspace(): Response<Workspace | null>
  pickWorkspaceDirectory(wid: string): Response<WorkspaceDirectoryChoice | null>
  replaceWorkspaceDirectory(wid: string, token: string): Response<Workspace>
  reloadWorkspace(wid: string): Response<Workspace>
  removeWorkspace: RemoveWorkspace
  openWorkspaceFolder(wid: string): Response<null>
  listSessions(wid: string, archived?: boolean): Response<SessionRow[]>
  renameSession(wid: string, sid: string, title: string): Response<SessionRow>
  setSessionArchived(wid: string, sid: string, archived: boolean): Response<SessionRow>
  deleteSession(wid: string, sid: string): Response<{ removed: boolean }>
  createSession(wid: string, key: string): Response<{ id: string }>
  getSession(wid: string, sid: string): Response<SessionDetail>
  listFileCheckpoints(wid: string, sid: string): Response<FileCheckpoint[]>
  previewFileRewind(wid: string, sid: string, checkpointId: string, mode: PermissionMode): Response<FileRewindPreview>
  applyFileRewind(wid: string, sid: string, previewId: string, mode: PermissionMode): Response<FileRewindResult>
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

export function newestSnapshot(current: Run, incoming: Run): Run {
  return current.id === incoming.id && current.last_seq > incoming.last_seq ? current : incoming
}

export function applyEvent(run: Run, event: TimelineEvent): void {
  if (event.seq <= run.last_seq) return
  run.last_seq = event.seq
  switch (event.type) {
    case 'run.started':
      run.elapsed_ms = event.elapsed_ms
      break
    case 'run.stopping':
      run.status = 'stopping'
      break
    case 'run.finished':
      run.status = 'finished'
      run.elapsed_ms = event.elapsed_ms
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
    case 'file.change': {
      const index = run.changes.findIndex(change => change.key === event.key)
      if (index === -1) {
        if (event.change) run.changes.push(event.change)
      } else if (event.change) {
        run.changes[index] = event.change
      } else {
        run.changes.splice(index, 1)
      }
      break
    }
    case 'file.coverage':
      run.changes_incomplete = event.incomplete ?? true
      break
    case 'reasoning.delta':
    case 'assistant.delta': {
      const last = run.timeline.at(-1)
      if (last?.type === event.type) last.text = (last.text ?? '') + (event.text ?? '')
      else run.timeline.push(event)
      break
    }
    case 'usage':
      break
    default:
      run.timeline.push(event)
  }
}
