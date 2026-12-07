<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import Icon from './Icon.vue'
import RunTraceTimeline from './RunTraceTimeline.vue'
import type { Run, RuntimeLogs, SessionDetail, ToolResult } from './protocol'
import { timeline } from './timeline'

const props = defineProps<{
  ready: boolean
  workspaceId: string
  detail: SessionDetail | null
  activity: Run | null
}>()
const body = ref<HTMLElement>()
const tab = ref<'timeline' | 'session' | 'requests'>('timeline')
const requestLabels = { success: '成功', failed: '失败', cancelled: '已取消', unknown: '—' } as const
type RequestStatus = keyof typeof requestLabels
const filter = ref<RequestStatus | 'all'>('all')
const logs = shallowRef<RuntimeLogs | null>(null)
const requestState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const canRead = computed(() => props.ready && !!props.workspaceId)
let readRevision = 0

function requestStatus(status: string | null): RequestStatus {
  if (status === 'success' || status === 'failed' || status === 'cancelled') return status
  return 'unknown'
}

const filteredLogs = computed(() => (logs.value?.entries ?? []).filter(entry =>
  filter.value === 'all' || requestStatus(entry.status) === filter.value,
))

async function refresh() {
  if (!canRead.value) return
  const workspaceId = props.workspaceId
  const revision = ++readRevision
  requestState.value = 'loading'
  try {
    const response = await window.zhisway.listRuntimeLogs(workspaceId)
    if (revision !== readRevision || workspaceId !== props.workspaceId || !canRead.value) return
    logs.value = response.ok ? response.value : null
    requestState.value = response.ok ? 'ready' : 'error'
  } catch {
    if (revision !== readRevision || workspaceId !== props.workspaceId || !canRead.value) return
    logs.value = null
    requestState.value = 'error'
  }
}

watch([() => props.workspaceId, () => props.ready], ([workspaceId], [previousWorkspaceId]) => {
  ++readRevision
  logs.value = null
  requestState.value = 'idle'
  if (workspaceId !== previousWorkspaceId) filter.value = 'all'
  if (tab.value === 'requests') void refresh()
})
watch(tab, value => {
  body.value?.scrollTo(0, 0)
  if (value === 'requests') void refresh()
})

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const numberFormat = new Intl.NumberFormat('zh-CN')
const purposes = new Map([
  ['chat', '对话'], ['compact', '压缩上下文'], ['extract', '提取记忆'], ['recall', '召回记忆'],
  ['skill_summary', '技能摘要'], ['skill_fork', '独立技能执行'], ['subagent', '子智能体'],
])
const errorStages = new Map([
  ['prepare', '准备请求'], ['waiting', '等待首段正文'], ['streaming', '接收正文'], ['response_validation', '校验响应'],
])

function formatTime(value: string | null) {
  const time = value ? Date.parse(value) : NaN
  return Number.isFinite(time) ? timeFormat.format(time) : '—'
}

function metric(value: number | null, unit = '') {
  return value == null ? '—' : `${numberFormat.format(value)}${unit}`
}

function readableLabel(value: string | null, labels: ReadonlyMap<string, string>) {
  return value ? labels.get(value) ?? value : '—'
}

const run = computed(() => {
  const current = props.activity ?? props.detail?.run
  return current?.workspace_id === props.workspaceId && current.session_id === props.detail?.id ? current : null
})
const elapsed = ref<number>()
const initialReading = shallowRef<{ runId: string; elapsedMs: number }>()
const activeRunId = computed(() => run.value?.status === 'finished' ? undefined : run.value?.id)

watch([activeRunId, () => props.ready], ([id, ready], _, onCleanup) => {
  const current = run.value
  if (!ready || !id || !current) return
  let obsolete = false
  onCleanup(() => { obsolete = true })
  void window.zhisway.getRun(current.workspace_id, current.session_id, id).then(response => {
    if (obsolete || id !== activeRunId.value || !response.ok || response.value.id !== id) return
    const sample = response.value.elapsed_ms
    if (sample != null) initialReading.value = { runId: id, elapsedMs: sample }
  }).catch(() => undefined)
}, { immediate: true })

const elapsedSample = computed(() => {
  const current = run.value
  const reading = initialReading.value
  return reading && current && reading.runId === activeRunId.value
    ? Math.max(current.elapsed_ms ?? 0, reading.elapsedMs) : current?.elapsed_ms
})

watch([() => run.value?.id, () => run.value?.status, elapsedSample, () => props.ready], ([id, status, sample, ready], previous, onCleanup) => {
  elapsed.value = sample == null || status === 'finished' || id !== previous?.[0]
    ? sample : Math.max(sample, elapsed.value ?? 0)
  if (!ready || elapsed.value == null || status === 'finished') return
  const startedAt = performance.now()
  const initial = elapsed.value
  const timer = window.setInterval(() => { elapsed.value = initial + performance.now() - startedAt }, 100)
  onCleanup(() => window.clearInterval(timer))
}, { immediate: true })

const runOutcomes = new Map([
  ['success', '已完成'], ['cancelled', '已取消'], ['truncated', '输出被截断'], ['empty', '无正文'],
  ['limit', '达到上限'], ['error', '执行失败'], ['handed_off', '已转交'], ['blocked', '已阻止'],
  ['binding_unavailable', '会话目录不可用'],
])
const runStatus = computed(() => {
  if (!run.value) return '—'
  if (!props.ready && run.value.status !== 'finished') return '连接已中断'
  if (run.value.status === 'stopping') return '正在停止'
  if (run.value.status === 'running') return run.value.pending.length ? '等待审批' : '运行中'
  return runOutcomes.get(run.value.outcome ?? '') ?? '已结束'
})

function formatElapsed(value: number | undefined) {
  if (value == null) return '—'
  const tenths = Math.floor(value / 100)
  const minutes = Math.floor(tenths / 600)
  return `${minutes ? `${minutes} 分 ` : ''}${((tenths % 600) / 10).toFixed(1)} 秒`
}

type ResultSummary = Pick<ToolResult, 'is_error' | 'status' | 'exit_code'>
type ToolSummary = {
  key: string
  callId: string
  name: string
  filePath?: string
  fromRun?: boolean
  started?: boolean
  approval?: string
  result?: ResultSummary
}

const fileTools = new Set(['read_file', 'write_file', 'edit_file'])

function fileTarget(value: unknown) {
  return typeof value === 'string' && value.length > 0 && value.length <= 4096 && !/[\x00-\x1f\x7f]/.test(value)
    ? value : undefined
}

function archivedToolTarget(input: string) {
  try { return fileTarget(JSON.parse(input)?.path) }
  catch { return undefined }
}

const savedTimeline = computed(() => {
  const history = props.detail?.history ?? []
  const filePaths = new Map<string, string>()
  for (const [index, message] of history.entries()) {
    for (const call of message.tool_calls) {
      if (!fileTools.has(call.name)) continue
      const path = archivedToolTarget(call.input)
      if (path) filePaths.set(`history-tool-${index}-${call.id}`, path)
    }
  }
  return { items: timeline(history, null), filePaths }
})
const toolRows = computed(() => {
  const detail = props.detail
  if (!detail) return []
  const currentRun = run.value
  const current = new Map<string, ToolSummary>()
  const approvals = new Map<string, ToolSummary>()
  function toolFor(callId: string, name: string) {
    let item = current.get(callId)
    if (!item) {
      item = { key: `run-${currentRun?.id}-${callId}`, callId, name, fromRun: true }
      current.set(callId, item)
    } else if (!item.name) item.name = name
    return item
  }

  for (const event of currentRun?.timeline ?? []) {
    if (event.type === 'tool.start' || event.type === 'tool.end') {
      const item = toolFor(event.call_id || `event-${event.seq}`, event.name ?? '')
      if (event.type === 'tool.start') item.started = true
      if (fileTools.has(item.name)) item.filePath ??= fileTarget(event.file_path)
      if (event.result) {
        const { is_error, status, exit_code } = event.result
        item.result = { is_error, status, exit_code }
      }
    } else if (event.type === 'approval.requested' && event.approval) {
      const approval = event.approval
      const item = toolFor(approval.call_id || approval.id, approval.name)
      item.approval = 'pending'
      approvals.set(approval.id, item)
    } else if (event.type === 'approval.settled') {
      const item = approvals.get(event.approval_id ?? '')
      if (item) item.approval = event.decision ?? 'settled'
    }
  }
  for (const approval of currentRun?.pending ?? []) {
    toolFor(approval.call_id || approval.id, approval.name).approval = 'pending'
  }

  // While attached to a run, detail.history is its pre-turn snapshot. A retained
  // run can overlap the latest archived turn after the session has been reopened.
  const { items: savedItems, filePaths } = savedTimeline.value
  let latestTurnStart = savedItems.length - 1
  while (latestTurnStart >= 0 && savedItems[latestTurnStart].type !== 'user') latestTurnStart--
  const latestQuestion = savedItems[latestTurnStart]
  const savedByRun = currentRun?.status === 'finished' && currentRun.saved && !detail.run
    && detail.activity_run_id === currentRun.id && currentRun.operation !== 'compact'
    && latestQuestion?.type === 'user' && currentRun.timeline.some(event => event.type === 'user.message' && event.text === latestQuestion.text)
  const archived: ToolSummary[] = []
  for (const [index, item] of savedItems.entries()) {
    if (item.type !== 'tool') continue
    const result = item.result && { is_error: item.result.is_error }
    const filePath = filePaths.get(item.key)
    const match = savedByRun && index > latestTurnStart ? current.get(item.callId) : undefined
    if (match?.name === item.name) {
      match.filePath ??= filePath
      match.result ??= result
    } else archived.push({ key: item.key, callId: item.callId, name: item.name, filePath, result })
  }
  return [...current.values()].reverse().concat(archived.reverse()).map(item => ({ ...item, status: toolStatus(item) }))
})

function toolStatus(item: ToolSummary) {
  const status = item.result?.status
  if (status === 'denied' || item.approval === 'deny') return { label: '已拒绝', tone: 'failed' }
  if (status === 'cancelled' || item.approval === 'cancelled') return { label: '已取消', tone: 'cancelled' }
  if (status === 'failed' || item.result?.is_error) return { label: '执行失败', tone: 'failed' }
  if (item.result) return { label: '已完成', tone: 'success' }
  if (!props.ready && item.fromRun && run.value?.status !== 'finished') return { label: '状态待确认', tone: 'unknown' }
  if (item.approval === 'pending') return { label: '待审批', tone: 'waiting' }
  if (run.value && run.value.status !== 'finished' && item.fromRun) {
    return { label: item.started ? '执行中' : '等待执行', tone: 'waiting' }
  }
  return { label: '未记录结果', tone: 'unknown' }
}

const approvalLabels = new Map([
  ['allow', '允许本次'], ['always', '始终允许'], ['deny', '拒绝'], ['cancelled', '已取消'], ['settled', '已处理'],
])

onBeforeUnmount(() => { ++readRevision })
</script>

<template>
  <div class="runtime-logs-pane">
    <nav class="logs-tabs" aria-label="日志视图">
      <button type="button" :aria-pressed="tab === 'timeline'" aria-controls="runtime-logs-content"
              @click="tab = 'timeline'">回合时间线</button>
      <button type="button" :aria-pressed="tab === 'session'" aria-controls="runtime-logs-content"
              @click="tab = 'session'">本会话</button>
      <button type="button" :aria-pressed="tab === 'requests'" aria-controls="runtime-logs-content"
              @click="tab = 'requests'">模型请求</button>
    </nav>

    <div v-if="tab === 'requests'" class="logs-toolbar">
      <label>请求状态
        <select v-model="filter" :disabled="!canRead">
          <option value="all">全部</option>
          <option value="success">成功</option>
          <option value="failed">失败</option>
          <option value="cancelled">已取消</option>
          <option value="unknown">未知</option>
        </select>
      </label>
      <button type="button" :disabled="!canRead || requestState === 'loading'" @click="refresh">刷新</button>
    </div>

    <RunTraceTimeline v-if="tab === 'timeline'" id="runtime-logs-content" :ready="ready" :workspace-id="workspaceId"
                      :session-id="detail?.id" :activity="activity ?? detail?.run" />
    <div v-else id="runtime-logs-content" ref="body" class="logs-body" tabindex="0" :aria-label="tab === 'session' ? '本会话日志' : '模型请求日志'">
      <template v-if="tab === 'session'">
        <section v-if="run" class="run-summary" aria-labelledby="runtime-round-title">
          <div class="run-heading">
            <h3 id="runtime-round-title">{{ run.operation === 'compact' ? '上下文压缩' : run.status === 'finished' ? '最近回合' : '当前回合' }}</h3>
            <span class="log-status" :data-tone="run.status !== 'finished' ? 'waiting' : run.outcome === 'error' ? 'failed' : run.outcome">
              {{ runStatus }}
            </span>
          </div>
          <dl class="run-metrics log-fields">
            <div><dt>模型</dt><dd>{{ run.model || '—' }}</dd></div>
            <div><dt>回合耗时</dt><dd>{{ formatElapsed(elapsed) }}</dd></div>
          </dl>
        </section>
        <p v-if="!detail" class="logs-message">当前没有打开的会话。</p>
        <p v-else-if="!run && !toolRows.length" class="logs-message">暂无本会话的运行记录。</p>
        <section v-if="toolRows.length" class="tool-records" aria-labelledby="runtime-tools-title">
          <h3 id="runtime-tools-title">工具记录</h3>
          <ul aria-labelledby="runtime-tools-title">
            <li v-for="item in toolRows" :key="item.key" class="tool-log-row">
              <div class="tool-log-name">
                <div class="tool-log-target">
                  <code>{{ item.name || '—' }}</code>
                  <span v-if="item.filePath" class="tool-log-path" :title="item.filePath">{{ item.filePath }}</span>
                </div>
                <small v-if="item.approval || item.result?.exit_code != null" class="tool-log-details">
                  <span v-if="item.approval">申请审批<span v-if="item.approval !== 'pending'"> · {{ approvalLabels.get(item.approval) ?? '已处理' }}</span></span>
                  <span v-if="item.result?.exit_code != null">退出码 {{ item.result.exit_code }}</span>
                </small>
              </div>
              <span class="log-status" :data-tone="item.status.tone">{{ item.status.label }}</span>
            </li>
          </ul>
        </section>
      </template>

      <template v-else>
        <p v-if="!workspaceId" class="logs-message" role="status">当前没有选中的工作区。</p>
        <p v-else-if="!ready" class="logs-message" role="status">等待本机服务连接。</p>
        <p v-else-if="requestState === 'loading' || requestState === 'idle'" class="logs-message" role="status">正在读取模型请求日志…</p>
        <p v-else-if="requestState === 'error'" class="logs-message logs-error" role="alert">无法读取模型请求日志，请刷新重试。</p>
        <template v-else>
          <p v-if="logs?.limited" class="logs-limited" role="status">仅显示近期可读取的记录。</p>
          <p v-if="!logs?.entries.length" class="logs-message" role="status">暂无模型请求记录。</p>
          <p v-else-if="!filteredLogs.length" class="logs-message" role="status">没有符合所选状态的模型请求。</p>
          <ul v-else class="request-list" aria-label="模型请求记录">
            <li v-for="entry in filteredLogs" :key="entry.id">
              <details class="request-row">
                <summary>
                  <strong class="request-model">{{ entry.model || '—' }}</strong>
                  <time class="request-time" :datetime="entry.time ?? undefined">{{ formatTime(entry.time) }}</time>
                  <span class="log-status" :data-tone="requestStatus(entry.status)">{{ requestLabels[requestStatus(entry.status)] }}</span>
                  <Icon class="request-chevron" name="right" />
                </summary>
                <dl class="request-fields log-fields">
                  <div><dt>提供方</dt><dd>{{ entry.provider || '—' }}</dd></div>
                  <div><dt>协议</dt><dd>{{ entry.protocol || '—' }}</dd></div>
                  <div><dt>用途</dt><dd>{{ readableLabel(entry.purpose, purposes) }}</dd></div>
                  <div><dt>总耗时</dt><dd>{{ metric(entry.latency_ms, ' ms') }}</dd></div>
                  <div><dt>首段正文</dt><dd>{{ metric(entry.first_text_ms, ' ms') }}</dd></div>
                  <div><dt>输入 Token</dt><dd>{{ metric(entry.prompt_tokens) }}</dd></div>
                  <div><dt>输出 Token</dt><dd>{{ metric(entry.completion_tokens) }}</dd></div>
                  <div v-if="entry.error_type || entry.status === 'failed'"><dt>错误类型</dt><dd>{{ entry.error_type || '—' }}</dd></div>
                  <div v-if="entry.error_stage || entry.status === 'failed'"><dt>错误阶段</dt><dd>{{ readableLabel(entry.error_stage, errorStages) }}</dd></div>
                  <div v-if="entry.tool_names.length" class="request-tools"><dt>工具</dt><dd>{{ entry.tool_names.join('、') }}</dd></div>
                </dl>
              </details>
            </li>
          </ul>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
.runtime-logs-pane {
  --logs-panel: light-dark(#f1f3f6, #232426);
  --logs-hover: light-dark(#e9edf2, #37393f);
  --logs-line: light-dark(#d7dce4, #41434a);
  --logs-main: light-dark(#20252d, #edf0f5);
  --logs-muted: light-dark(#4e5b6c, #bec5d0);
  --logs-accent: light-dark(#23518a, #b7cef2);
  --logs-ok: light-dark(#226443, #9ed3ad);
  --logs-error: light-dark(#943722, #ffc0a7);
  --logs-warning: light-dark(#74520a, #ebc784);
  --logs-inline: 26px;
  display: flex; flex: 1; flex-direction: column; min-height: 0; min-width: 0;
  overflow: hidden; color: var(--logs-main); container-type: inline-size;
}
h3, p, ul, dl { margin: 0; }
h3 { font-size: 14px; font-weight: 600; }
.logs-tabs { display: flex; flex-wrap: wrap; gap: 4px; padding-inline: var(--logs-inline); border-bottom: 1px solid var(--logs-line); }
.logs-tabs button {
  min-height: 36px; padding: 5px 12px; border: 0; border-bottom: 2px solid transparent;
  border-radius: 5px 5px 0 0; color: var(--logs-muted); font-size: 13px;
}
.logs-tabs button[aria-pressed='true'] { border-bottom-color: var(--logs-accent); color: var(--logs-main); font-weight: 600; }
.logs-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; padding: 11px var(--logs-inline) 0; }
.logs-toolbar label { display: flex; align-items: center; gap: 8px; color: var(--logs-muted); }
.logs-toolbar :is(select, button) {
  min-height: 33px; padding: 5px 10px; background: var(--logs-panel); border: 1px solid var(--logs-line);
  border-radius: 7px; color: var(--logs-main);
}
.runtime-logs-pane button:not(:disabled):hover, .request-row summary:hover { background: var(--logs-hover); }
.runtime-logs-pane :focus-visible { outline-color: var(--logs-accent); }
.logs-body { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 14px var(--logs-inline) 18px; scrollbar-width: thin; }
.runtime-logs-pane :deep(.trace-toolbar), .runtime-logs-pane :deep(.trace-body) { padding-inline: var(--logs-inline); }
.logs-body:focus-visible { outline-offset: -4px; }
.logs-message { color: var(--logs-muted); padding: 18px 0; }
.logs-error { color: var(--logs-error); }
.logs-limited { margin-bottom: 10px; color: var(--logs-muted); font-size: 12px; }
.run-summary, .tool-records ul, .request-row {
  background: var(--logs-panel); border: 1px solid var(--logs-line); border-radius: 8px;
}
.run-summary { padding: 12px; }
.run-heading { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.log-fields { display: grid; gap: 10px 15px; font-size: 12px; }
.log-fields > div { min-width: 0; }
.log-fields dt { color: var(--logs-muted); }
.log-fields dd { margin: 3px 0 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.run-metrics { margin-top: 10px; grid-template-columns: minmax(0, 1fr) minmax(90px, 1fr); }
.tool-records h3 { margin-bottom: 8px; }
.run-summary + .tool-records { margin-top: 16px; }
.tool-records ul, .request-list { list-style: none; padding: 0; }
.tool-log-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 10px 12px; }
.tool-log-row + .tool-log-row { border-top: 1px solid var(--logs-line); }
.tool-log-name { min-width: 0; overflow-wrap: anywhere; }
.tool-log-target { display: flex; align-items: baseline; gap: 3px 9px; flex-wrap: wrap; }
.tool-log-path { min-width: 0; color: var(--logs-muted); font-size: 12px; }
.tool-log-details { display: flex; gap: 4px 10px; flex-wrap: wrap; margin-top: 4px; color: var(--logs-muted); }
.log-status {
  width: fit-content; flex: none; color: var(--logs-muted); font-size: 12px; white-space: nowrap;
  display: inline-flex; align-items: center; gap: 5px;
}
.log-status::before { content: ''; width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.log-status[data-tone='success'] { color: var(--logs-ok); }
.log-status[data-tone='failed'] { color: var(--logs-error); }
.log-status:is([data-tone='waiting'], [data-tone='cancelled']) { color: var(--logs-warning); }
.request-list { display: grid; gap: 7px; }
.request-row summary {
  list-style: none; cursor: pointer; min-height: 44px; padding: 9px 11px; border-radius: 7px;
  display: grid; align-items: center; gap: 8px 12px;
  grid-template-columns: minmax(0, 1fr) max-content minmax(60px, max-content) 15px;
  grid-template-areas: 'model time status chevron';
}
.request-row summary::-webkit-details-marker { display: none; }
.request-row summary:focus-visible { outline-offset: -2px; }
.request-row[open] summary { border-radius: 7px 7px 0 0; }
.request-model { grid-area: model; font-weight: 600; overflow-wrap: anywhere; }
.request-time { grid-area: time; color: var(--logs-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.request-row .log-status { grid-area: status; }
.request-chevron { grid-area: chevron; width: 14px; height: 14px; color: var(--logs-muted); }
.request-row[open] .request-chevron { transform: rotate(90deg); }
.request-fields { padding: 11px; border-top: 1px solid var(--logs-line); grid-template-columns: repeat(3, minmax(0, 1fr)); }
.request-tools { grid-column: 1 / -1; }
@media (max-width: 600px) {
  .runtime-logs-pane { --logs-inline: 14px; }
}
@container (max-width: 490px) {
  .request-row summary {
    grid-template-columns: minmax(0, 1fr) minmax(42px, max-content) 14px;
    grid-template-areas: 'model status chevron' 'time status chevron'; row-gap: 2px;
  }
  .request-fields { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
