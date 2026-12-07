<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowReactive, shallowRef, watch } from 'vue'
import Icon from './Icon.vue'
import type { Run, RunTraceDetail, RunTraceSummary } from './protocol'

const props = defineProps<{
  ready: boolean
  workspaceId: string
  sessionId?: string
  activity?: Run | null
}>()

type PageMode = 'initial' | 'refresh' | 'more'
type DetailMode = 'open' | 'refresh' | 'live'
type DetailState = { loading: boolean; silent?: boolean; failed?: boolean; value?: RunTraceDetail }

const body = ref<HTMLElement>()
const workspaceScope = ref(false)
const scope = computed({
  get: () => props.sessionId && !workspaceScope.value ? 'session' : 'workspace',
  set: value => { workspaceScope.value = value === 'workspace' },
})
const sessionFilter = computed(() => scope.value === 'session' ? props.sessionId : undefined)
const canRead = computed(() => props.ready && !!props.workspaceId)
const runs = shallowRef<RunTraceSummary[]>([])
const pageMode = ref<PageMode | null>(null)
const pageError = ref<PageMode | null>(null)
const hasMore = ref(false)
const details = shallowReactive(new Map<string, DetailState>())
const expanded = new Set<string>()
const displayedRuns = computed(() => runs.value.map(run => ({ run, detail: details.get(run.run_id) })))
let nextOffset = 0
let revision = 0
let loadedMore = false
let refreshAfterRead = false

function isCurrent(requestRevision: number, workspaceId: string, sessionId?: string) {
  return revision === requestRevision && canRead.value
    && props.workspaceId === workspaceId && sessionFilter.value === sessionId
}

async function readDetail(runId: string, mode: DetailMode = 'open') {
  const previous = details.get(runId)
  if (!canRead.value || (previous?.loading && mode !== 'refresh')) return
  const workspaceId = props.workspaceId
  const sessionId = sessionFilter.value
  const requestRevision = revision
  const request: DetailState = { ...previous, loading: true, silent: mode === 'live' && !!previous?.value }
  details.set(runId, request)
  let value: RunTraceDetail | undefined
  try {
    const response = await window.zhisway.getRunTrace(workspaceId, runId)
    if (response.ok && response.value.run_id === runId && (!sessionId || response.value.session_id === sessionId)) {
      value = response.value
    }
  } catch {
    // The service may disconnect while a read is in progress.
  }
  if (isCurrent(requestRevision, workspaceId, sessionId) && details.get(runId) === request) {
    if (value) {
      details.set(runId, { loading: false, value })
      const row = runs.value.find(run => run.run_id === runId)
      const { status, duration_ms, error } = value
      if (row && (status !== row.status || duration_ms !== row.duration_ms || error !== row.error)) {
        runs.value = runs.value.map(run => run.run_id === runId ? { ...run, status, duration_ms, error } : run)
      }
    } else {
      details.set(runId, { loading: false, failed: !request.silent || request.failed, value: request.value })
    }
  }
}

async function readPage(mode: PageMode) {
  if (!canRead.value || pageMode.value || (mode === 'more' && !hasMore.value)) return
  const workspaceId = props.workspaceId
  const sessionId = sessionFilter.value
  const requestRevision = revision
  const offset = mode === 'more' ? nextOffset : 0
  pageMode.value = mode
  pageError.value = null
  try {
    const response = await window.zhisway.listRunTraces(workspaceId, sessionId, offset)
    if (!isCurrent(requestRevision, workspaceId, sessionId)) return
    if (!response.ok) {
      pageError.value = mode
      return
    }
    const page = response.value
    const rows = new Map((mode === 'more' ? runs.value : []).map(run => [run.run_id, run]))
    for (const run of page.runs) {
      if (!sessionId || run.session_id === sessionId) rows.set(run.run_id, run)
    }
    runs.value = [...rows.values()]
    nextOffset = offset + page.runs.length
    hasMore.value = page.has_more && page.runs.length > 0
    loadedMore = mode === 'more'
    for (const runId of details.keys()) {
      if (rows.has(runId)) continue
      details.delete(runId)
      expanded.delete(runId)
    }
    if (mode === 'refresh') {
      for (const runId of expanded) void readDetail(runId, 'refresh')
    }
  } catch {
    if (isCurrent(requestRevision, workspaceId, sessionId)) pageError.value = mode
  } finally {
    if (isCurrent(requestRevision, workspaceId, sessionId)) {
      pageMode.value = null
      if (refreshAfterRead) {
        refreshAfterRead = false
        void readPage('refresh')
      }
    }
  }
}

function toggleRun(runId: string, event: Event) {
  const row = event.currentTarget as HTMLDetailsElement
  if (!runs.value.some(run => run.run_id === runId)) return
  if (row.open) {
    expanded.add(runId)
    void readDetail(runId)
  } else {
    expanded.delete(runId)
  }
}

watch([() => props.workspaceId, sessionFilter, () => props.ready], () => {
  ++revision
  pageMode.value = null
  pageError.value = null
  runs.value = []
  nextOffset = 0
  loadedMore = false
  refreshAfterRead = false
  hasMore.value = false
  details.clear()
  expanded.clear()
  body.value?.scrollTo(0, 0)
  void readPage('initial')
}, { immediate: true })

const currentActivity = computed(() => {
  const run = props.activity
  if (run?.workspace_id === props.workspaceId && (!sessionFilter.value || run.session_id === sessionFilter.value)) return run
})
watch([() => currentActivity.value?.id, () => currentActivity.value?.status, canRead], ([id, phase, ready], previous, onCleanup) => {
  if (!id || !ready) return
  if (previous[2] && (phase !== 'finished' || previous[0] === id)) {
    if (loadedMore || pageMode.value === 'more') {
      // Update an already visible round without resetting the user's loaded pages.
      if (runs.value.some(run => run.run_id === id)) void readDetail(id, 'refresh')
    } else if (pageMode.value) refreshAfterRead = true
    else void readPage('refresh')
  }
  if (phase === 'finished') return
  const timer = window.setInterval(() => {
    if (expanded.has(id)) void readDetail(id, 'live')
  }, 1_250)
  onCleanup(() => window.clearInterval(timer))
}, { immediate: true })

onBeforeUnmount(() => { ++revision })

const statuses: Record<string, { label: string; tone: string }> = {
  running: { label: '进行中', tone: 'waiting' },
  stopping: { label: '正在停止', tone: 'waiting' },
  pending: { label: '等待审批', tone: 'waiting' },
  success: { label: '已完成', tone: 'success' },
  failed: { label: '失败', tone: 'failed' },
  error: { label: '执行失败', tone: 'failed' },
  cancelled: { label: '已取消', tone: 'waiting' },
  interrupted: { label: '已中断', tone: 'waiting' },
  denied: { label: '已拒绝', tone: 'failed' },
  deny: { label: '已拒绝', tone: 'failed' },
  allow: { label: '允许本次', tone: 'success' },
  approved: { label: '已允许', tone: 'success' },
  always: { label: '始终允许', tone: 'success' },
  blocked: { label: '已阻止', tone: 'failed' },
  settled: { label: '已处理', tone: 'neutral' },
  truncated: { label: '输出被截断', tone: 'failed' },
  empty: { label: '无正文', tone: 'failed' },
  limit: { label: '达到上限', tone: 'failed' },
  handed_off: { label: '已转交', tone: 'neutral' },
  binding_unavailable: { label: '会话目录不可用', tone: 'failed' },
}
const purposes = new Map([
  ['chat', '对话'], ['compact', '压缩上下文'], ['extract', '提取记忆'], ['recall', '召回记忆'],
  ['skill_summary', '技能摘要'], ['skill_fork', '独立技能执行'], ['subagent', '子智能体'],
])
const operations = new Map([['compact', '上下文压缩'], ['subagent', '子智能体回合']])
const errorStages = new Map([
  ['prepare', '准备请求'], ['waiting', '等待首段正文'], ['streaming', '接收正文'], ['response_validation', '校验响应'],
])
const modelErrors = new Map([
  ['request', '请求失败'], ['auth', '鉴权失败'], ['rate_limit', '请求受限流'],
  ['model_or_endpoint', '模型或端点不可用'], ['network', '连接中断或超时'],
  ['protocol', '模型响应格式异常'], ['prompt_too_long', '超出上下文窗口'],
  ['reasoning_history', '历史消息与推理模式不兼容'], ['reasoning_effort', '模型不支持当前推理设置'],
])
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const numberFormat = new Intl.NumberFormat('zh-CN')

function formatTime(value: string) {
  const timestamp = Date.parse(value)
  return Number.isFinite(timestamp) ? dateFormat.format(timestamp) : '—'
}

function duration(value: number | null) {
  return value == null ? '—' : `${numberFormat.format(value)} ms`
}

function status(value: string, kind?: string) {
  if (kind === 'approval' && value === 'running') return statuses.pending
  if (kind === 'approval' && value === 'success') return statuses.approved
  return Object.hasOwn(statuses, value) ? statuses[value] : { label: value || '—', tone: 'neutral' }
}
</script>

<template>
  <section class="trace-panel" aria-label="回合时间线">
    <div class="trace-toolbar">
      <label>查看范围
        <select v-model="scope" :disabled="!canRead">
          <option value="session" :disabled="!sessionId">本会话</option>
          <option value="workspace">整个工作区</option>
        </select>
      </label>
      <button type="button" :disabled="!canRead || !!pageMode" @click="readPage('refresh')">刷新</button>
    </div>
    <div ref="body" class="trace-body" tabindex="0" aria-label="回合时间线内容">
      <p v-if="!workspaceId" class="trace-message" role="status">当前没有选中的工作区。</p>
      <p v-else-if="!ready" class="trace-message" role="status">等待本机服务连接。</p>
      <template v-else>
        <p v-if="pageMode === 'initial'" class="trace-message" role="status">正在读取回合时间线…</p>
        <p v-else-if="pageMode === 'refresh'" class="trace-message" role="status">正在更新回合时间线…</p>
        <p v-else-if="pageError" class="trace-message trace-error" role="alert">
          {{ pageError === 'more' ? '无法加载更多回合，请重试。' : '无法读取回合时间线，请刷新重试。' }}
        </p>
        <p v-else-if="!runs.length" class="trace-message" role="status">
          {{ scope === 'session' ? '暂无本会话的回合记录。' : '暂无工作区的回合记录。' }}
          时间线从升级后的新回合开始记录。
        </p>
        <ul v-if="runs.length" class="trace-runs" role="list" aria-label="回合列表" :aria-busy="pageMode === 'more'">
          <li v-for="{ run, detail } in displayedRuns" :key="run.run_id">
            <details class="trace-run" :data-run-id="run.run_id" @toggle="toggleRun(run.run_id, $event)">
              <summary class="trace-summary">
                <span class="trace-summary-main">
                  <strong>{{ operations.get(run.operation) ?? '对话回合' }}</strong>
                  <span v-if="run.model" class="trace-model">{{ run.model }}</span>
                </span>
                <span class="trace-summary-side">
                  <span class="trace-status" :data-tone="status(run.status).tone">{{ status(run.status).label }}</span>
                  <span class="trace-duration">总耗时 {{ duration(run.duration_ms) }}</span>
                </span>
                <span class="trace-meta">
                  <time :datetime="run.started_at">{{ formatTime(run.started_at) }}</time>
                  <span>run_id <code>{{ run.run_id }}</code></span>
                </span>
                <span v-if="run.error" class="trace-error trace-round-error">{{ run.error }}</span>
                <Icon name="right" class="trace-chevron" />
              </summary>
              <div class="trace-detail">
                <p v-if="scope === 'workspace'" class="trace-session">会话 ID <code>{{ run.session_id }}</code></p>
                <p v-if="!detail || (detail.loading && !detail.silent)" class="trace-message" role="status">
                  {{ detail?.value ? '正在更新执行步骤…' : '正在读取执行步骤…' }}
                </p>
                <p v-else-if="detail.failed" class="trace-message trace-error" role="alert">
                  无法读取执行步骤。
                  <button type="button" @click="readDetail(run.run_id)">重试</button>
                </p>
                <ol v-if="detail?.value?.steps.length" role="list" aria-label="执行步骤" class="trace-steps">
                  <li v-for="step in detail.value.steps" :key="step.id" class="trace-step">
                    <div class="trace-step-head">
                      <div class="trace-step-title">
                        <strong v-if="step.kind === 'model'">{{ step.continuation ? '模型续答' : '模型请求' }}</strong>
                        <strong v-else>{{ step.kind === 'approval' ? '工具审批' : '工具调用' }}</strong>
                        <code v-if="step.name">{{ step.name }}</code>
                      </div>
                      <span class="trace-status" :data-tone="status(step.status, step.kind).tone">{{ status(step.status, step.kind).label }}</span>
                    </div>
                    <div class="trace-step-meta">
                      <span>开始于 +{{ duration(step.offset_ms) }}</span>
                      <span>耗时 {{ duration(step.duration_ms) }}</span>
                      <span v-if="step.purpose && step.purpose !== 'chat'">{{ purposes.get(step.purpose) ?? step.purpose }}</span>
                    </div>
                    <p v-if="step.target" class="trace-target">目标 <code>{{ step.target }}</code></p>
                    <p v-if="step.error" class="trace-error">
                      {{ step.kind === 'model' && modelErrors.has(step.error) ? `${modelErrors.get(step.error)}（${step.error}）` : step.error }}
                    </p>
                    <p v-if="step.error_stage" class="trace-error">错误阶段 <span>{{ errorStages.get(step.error_stage) ?? step.error_stage }}</span></p>
                  </li>
                </ol>
                <p v-else-if="detail?.value && !detail.failed && (!detail.loading || detail.silent)" class="trace-message" role="status">该回合暂无执行步骤。</p>
              </div>
            </details>
          </li>
        </ul>
        <p v-if="hasMore" class="trace-more">
          <button type="button" :disabled="!!pageMode" @click="readPage('more')">
            {{ pageMode === 'more' ? '正在加载…' : '加载更多' }}
          </button>
        </p>
      </template>
    </div>
  </section>
</template>

<style scoped>
.trace-panel { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.trace-toolbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 8px; padding: 11px 20px 0;
}
.trace-toolbar label { display: flex; align-items: center; gap: 8px; color: var(--logs-muted); }
:is(select, button) {
  min-height: 33px; padding: 5px 10px; background: var(--logs-panel); border: 1px solid var(--logs-line);
  border-radius: 7px; color: var(--logs-main);
}
button:not(:disabled):hover, .trace-summary:hover { background: var(--logs-hover); }
:focus-visible { outline-color: var(--logs-accent); }
.trace-body { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 14px 20px 18px; scrollbar-width: thin; }
.trace-body:focus-visible { outline-offset: -4px; }
p, ul, ol { margin: 0; }
.trace-message { color: var(--logs-muted); padding: 8px 0; }
.trace-message button { min-height: 27px; padding-block: 2px; }
.trace-error, .trace-status[data-tone='failed'] { color: var(--logs-error); }
.trace-status[data-tone='success'] { color: var(--logs-ok); }
.trace-status[data-tone='waiting'] { color: var(--logs-warning); }
.trace-runs, .trace-steps { list-style: none; padding: 0; }
.trace-runs { display: grid; gap: 7px; }
.trace-run { background: var(--logs-panel); border: 1px solid var(--logs-line); border-radius: 8px; }
.trace-summary {
  cursor: pointer; list-style: none; display: grid;
  grid-template-columns: minmax(0, 1fr) auto 14px; align-items: start;
  gap: 5px 10px; padding: 10px 11px; border-radius: 7px;
}
.trace-summary::-webkit-details-marker { display: none; }
.trace-summary:focus-visible { outline-offset: -2px; }
.trace-run[open] .trace-summary { border-radius: 7px 7px 0 0; }
.trace-summary-main, .trace-summary-side, .trace-step-title { display: flex; flex-wrap: wrap; gap: 3px 9px; align-items: baseline; }
.trace-summary-side { justify-content: flex-end; }
.trace-summary strong, .trace-step strong { font-weight: 600; }
.trace-model, .trace-step-title, .trace-target, .trace-session, .trace-error { overflow-wrap: anywhere; }
.trace-meta, .trace-step-meta {
  display: flex; gap: 3px 12px; flex-wrap: wrap; color: var(--logs-muted);
  font-size: 12px; font-variant-numeric: tabular-nums;
}
.trace-meta, .trace-round-error { grid-column: 1 / span 2; overflow-wrap: anywhere; }
.trace-chevron { grid-area: 1 / 3; align-self: center; width: 14px; height: 14px; color: var(--logs-muted); }
.trace-run[open] .trace-chevron { transform: rotate(90deg); }
.trace-status, .trace-duration { color: var(--logs-muted); font-size: 12px; white-space: nowrap; }
.trace-duration { font-variant-numeric: tabular-nums; }
.trace-status { display: inline-flex; align-items: center; gap: 5px; }
.trace-status::before { content: ''; width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.trace-detail { padding: 10px 12px 12px; border-top: 1px solid var(--logs-line); }
.trace-session { color: var(--logs-muted); font-size: 12px; margin-bottom: 8px; }
.trace-steps { margin-left: 4px; border-left: 1px solid var(--logs-line); }
.trace-step { position: relative; display: grid; gap: 4px; padding: 0 0 13px 12px; min-width: 0; }
.trace-step:last-child { padding-bottom: 0; }
.trace-step::before {
  content: ''; position: absolute; inset: 6px auto auto -4px; width: 7px; height: 7px;
  border-radius: 50%; background: var(--logs-accent);
}
.trace-step-head { display: flex; flex-wrap: wrap; justify-content: space-between; column-gap: 8px; align-items: baseline; }
.trace-step-title { min-width: 0; }
.trace-target { color: var(--logs-muted); font-size: 12px; }
.trace-step .trace-error, .trace-round-error { font-size: 12px; }
.trace-more { margin-top: 10px; text-align: center; }

@media (max-width: 490px) {
  .trace-toolbar, .trace-body { padding-inline: 13px; }
  .trace-summary { grid-template-columns: minmax(0, 1fr) 14px; }
  .trace-summary-side, .trace-meta, .trace-round-error { grid-column: 1; justify-content: flex-start; }
  .trace-chevron { grid-area: 1 / 2; }
}
</style>
