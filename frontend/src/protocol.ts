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

export interface ModelReasoning {
  reasoning_levels?: ReasoningEffort[]
  reasoning_source?: 'provider' | 'catalog' | 'manual'
  reasoning_default?: ReasoningEffort | null
}

export type ModelReasoningMode = 'auto' | 'disabled' | 'manual'

export interface WorkspaceModel extends ModelReasoning {
  id: number
  key: string
  name: string
  model: string
  provider: string
  reasoning: boolean
}

export interface CatalogModel extends ModelReasoning {
  model: string
  name: string
  context_window: number
  context_window_override?: number
  reasoning: boolean
  reasoning_mode?: ModelReasoningMode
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
  models: { model: string; name?: string; context_window?: number; reasoning?: boolean; reasoning_mode?: ModelReasoningMode }[]
}

export interface DiscoverProviderModelsInput extends Pick<ModelProviderInput, 'protocol' | 'base_url' | 'api_key'> {
  provider_id?: string
}

export interface ModelProviderCatalog {
  providers: DesktopModelProvider[]
  default_model: { provider_id: string; model: string } | null
}

export type ReasoningEffort = 'off' | 'on' | 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max'

export const reasoningEffortLabels: Record<ReasoningEffort | 'default', string> = {
  default: 'Default', off: 'Off', on: 'On', none: 'Off', minimal: 'Minimal',
  low: 'Low', medium: 'Medium', high: 'High', xhigh: 'XHigh', max: 'Max',
}

export function modelReasoningLevels(model?: ModelReasoning & { reasoning?: boolean }): ReasoningEffort[] {
  if (model?.reasoning_levels) {
    return [...new Set(model.reasoning_levels.filter(level => Object.hasOwn(reasoningEffortLabels, level)))]
  }
  return model?.reasoning ? ['low', 'medium', 'high'] : []
}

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
  kind?: 'compact_summary' | 'compact_bridge'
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
  task_id?: string
  disclosure?: string
}

export interface SubagentRole {
  name: string
  description: string
  source: 'builtin' | 'user' | 'project'
}

export interface SubagentLaunch {
  role: string
  text: string
  forkContext: boolean
}

export interface SideChat {
  id: string
  title: string
  role?: string | null
  model_id: number
  model_key?: string
}

export type CreateSideChat = Pick<SideChat, 'model_id' | 'model_key'> & { request_id: string; title?: string }

export interface SubagentTask {
  id: string
  name: string
  description: string
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  result: string
  error: string
  tool_count: number
  last_activity: string
}

export interface TeamSummary {
  id: string
  slug: string
  name: string
  status: string
  backend: string
}

export type TeamTaskStatus = 'pending' | 'in_progress' | 'completed' | 'blocked'
export interface TeamSnapshot {
  available?: boolean
  reason?: string
  team: TeamSummary | null
  teams: TeamSummary[]
  members: { id: string; name: string; role: string; status: string; branch: string; path: string;
    plan: { id?: string; state?: string; text?: string } }[]
  tasks: { id: string; title: string; description: string; status: TeamTaskStatus; assignee: string;
    blocked_by: string[]; is_ready: boolean }[]
  messages: { id: string; sender: string; kind: string; summary: string; content: string; created: number; delivered?: boolean }[]
  approvals: { id: string; member: string; name: string; args: Record<string, unknown>; disclosure: string; reason: string }[]
  roles: SubagentRole[]
  cleanup?: Record<string, string>
}

export type TeamAction = { mode?: PermissionMode } & (
  | { action: 'create' | 'resume'; name: string; model_key?: string }
  | { action: 'dispatch'; name: string; role: string; prompt: string; plan_required: boolean }
  | { action: 'message'; to: string; message: string }
  | { action: 'task_create'; subject: string; description: string }
  | { action: 'task_update'; task_id: string; status?: TeamTaskStatus; owner?: string }
  | { action: 'plan_decide'; member: string; request_id: string; approved: boolean; feedback?: string }
  | { action: 'approval'; id: string; decision: 'allow' | 'deny' }
  | { action: 'stop_member'; member: string }
  | { action: 'pause' }
  | { action: 'close'; force?: boolean; name?: string }
)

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

interface CompactEventDetail {
  trigger: 'auto' | 'manual' | 'emergency'
  before_tokens: number
  after_tokens: number | null
  error: string
  outcome?: 'success' | 'cancelled' | 'error' | 'binding_unavailable'
  replaced_tool_results?: number
}

export interface ConversationStats {
  completed_turns: number
  total_tokens: number | null
  input_tokens: number | null
  output_tokens: number | null
  cached_input_tokens: number | null
  uncached_input_tokens: number | null
  cache_hit_rate: number | null
  recorded_calls: number | null
  model_seconds: number | null
  tool_seconds: number | null
  average_first_token_seconds: number | null
  latest_reply_tokens_per_second: number | null
  latest_reply_input_tokens: number | null
  latest_reply_context_window_tokens: number | null
  latest_reply_context_usage_rate: number | null
  last_request_model: string | null
}

export interface TimelineEvent {
  seq: number
  type: string
  elapsed_ms?: number
  origin?: 'user' | 'team'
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
  detail?: CompactEventDetail
  approval?: Approval
  approval_id?: string
  decision?: string
  outcome?: string
  effects_possible?: boolean
  saved?: boolean
  task?: SubagentTask
  stats?: ConversationStats
}

export interface Run {
  id: string
  workspace_id: string
  session_id: string
  operation?: 'compact'
  status: 'running' | 'stopping' | 'finished'
  outcome: string | null
  message: string
  last_seq: number
  elapsed_ms?: number
  subagent?: SubagentTask | null
  model: string
  mode: PermissionMode
  origin?: 'user' | 'team'
  saved: boolean
  stats?: ConversationStats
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
  stats?: ConversationStats
  history: Message[]
  run: Run | null
  activity_run_id: string | null
}

export interface RuntimeLogEntry {
  id: string
  time: string | null
  provider: string | null
  model: string | null
  protocol: string | null
  purpose: string | null
  status: string | null
  latency_ms: number | null
  first_text_ms: number | null
  prompt_tokens: number | null
  completion_tokens: number | null
  error_type: string | null
  error_stage: string | null
  tool_names: string[]
}

export interface RuntimeLogs {
  entries: RuntimeLogEntry[]
  limited: boolean
}

export interface RunTraceSummary {
  run_id: string
  session_id: string
  started_at: string
  operation: string
  model: string | null
  status: string
  duration_ms: number | null
  error: string | null
}

export interface RunTraceStep {
  id: string
  kind: string
  name: string
  purpose: string | null
  target: string | null
  continuation: boolean
  offset_ms: number
  duration_ms: number | null
  status: string
  error: string | null
  error_stage: string | null
}

export interface RunTraceDetail extends RunTraceSummary {
  steps: RunTraceStep[]
}

export interface RunTracePage {
  runs: RunTraceSummary[]
  has_more: boolean
}

export type Active = { workspace_id: string; session_id: string; run_id: string; pending: boolean; main_session_id?: string }

export interface ToolSetting {
  name: string
  description: string
  category: 'read' | 'write' | 'command'
  enabled: boolean
}

export interface McpServerSetting {
  name: string
  transport: 'stdio' | 'http'
  source: 'desktop' | 'project' | 'user'
  enabled: boolean
  revision: string
  target: string
}

export type McpServerInput = Pick<McpServerSetting, 'name' | 'transport'> & {
  command?: string
  args?: string[]
  url?: string
}

export interface SkillSettingsCatalog {
  skills: {
    name: string; description: string; source: 'builtin' | 'project' | 'user';
    mode: 'inline' | 'fork'; context: 'none' | 'recent' | 'full'; allowed_tools: string[];
  }[]
  issues: { name: string; source: 'builtin' | 'project' | 'user'; message: string }[]
}

export interface SkillInstallPreview {
  id: string
  name: string
  description: string
  files: string[]
}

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
  subagent_type?: string
  fork_context?: boolean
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

type Runtime = {
  id: string
  active: Active | null
  side_active?: Active | null
  unsaved: boolean
}
interface Bridge {
  bootstrap(): Response<{ workspaces: Workspace[]; runtime: Runtime }>
  listModelProviders(): Response<ModelProviderCatalog>
  discoverProviderModels(input: DiscoverProviderModelsInput): Response<{ models: string[]; capabilities?: Record<string, ModelReasoning> }>
  addModelProvider(input: ModelProviderInput): Response<ModelProviderCatalog>
  updateModelProvider(id: string, input: ModelProviderInput): Response<ModelProviderCatalog>
  removeModelProvider(id: string): Response<ModelProviderCatalog>
  setDefaultModel(providerId: string, model: string): Response<ModelProviderCatalog>
  listToolSettings(): Response<ToolSetting[]>
  setToolEnabled(name: string, enabled: boolean): Response<ToolSetting[]>
  listMcpSettings(wid: string): Response<McpServerSetting[]>
  addMcpServer(wid: string, input: McpServerInput): Response<McpServerSetting[]>
  setMcpEnabled(wid: string, name: string, enabled: boolean, revision?: string): Response<McpServerSetting[]>
  listSkillSettings(wid: string): Response<SkillSettingsCatalog>
  listSubagents(wid: string): Response<SubagentRole[]>
  getTeam(wid: string, sid: string): Response<TeamSnapshot>
  teamAction(wid: string, sid: string, action: TeamAction): Response<TeamSnapshot>
  wakeTeam(wid: string, sid: string, selection: Pick<SendRequest, 'model_id' | 'model_key' | 'mode' | 'reasoning_effort'> & { allow_start?: boolean }): Response<{ session: SessionDetail | null; approvals: number }>
  previewSkill(wid: string): Response<SkillInstallPreview | null>
  installSkill(wid: string, id: string): Response<{ name: string }>
  discardSkillPreview(wid: string, id: string): Response<null>
  getWorkspace(wid: string): Response<Workspace>
  listWorkspaceFiles(wid: string, directory: string): Response<{ entries: WorkspaceFileEntry[]; truncated: boolean }>
  listRuntimeLogs(wid: string): Response<RuntimeLogs>
  listRunTraces(wid: string, sessionId?: string, offset?: number): Response<RunTracePage>
  getRunTrace(wid: string, runId: string): Response<RunTraceDetail>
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
  listSideChats(wid: string, sid: string): Response<SideChat[]>
  createSideChat(wid: string, sid: string, body: CreateSideChat): Response<SideChat>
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
      run.stats = event.stats ?? run.stats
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
    case 'subagent.state':
      run.subagent = event.task ?? null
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
