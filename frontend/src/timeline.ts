import type { Approval, Message, Run, ToolResult } from './protocol'

export interface ToolItem {
  type: 'tool'
  key: string
  callId: string
  name: string
  args: string
  filePath?: string
  result?: ToolResult
  approval?: Approval
  decision?: string
}

export interface ThinkingItem {
  type: 'thinking'
  key: string
  text: string
  status: '正在处理' | '正在执行工具' | '等待审批' | '正在回答' | ''
  elapsedMs?: number
  clockRunning: boolean
}

export interface ReasoningStep {
  type: 'reasoning'
  key: string
  text: string
  status: 'streaming' | 'received' | 'interrupted'
}

export type TextItem = { type: 'user' | 'assistant' | 'notice' | 'compact' | 'compact-summary'; key: string; text: string }
export type Item = TextItem | ToolItem | ThinkingItem | ReasoningStep

export type ReadGroup = { type: 'read-group'; key: string; tools: ToolItem[] }
export type ProcessStep = ReasoningStep | ToolItem | ReadGroup

export interface ProcessItem {
  type: 'process'
  key: string
  steps: ProcessStep[]
  clock?: ThinkingItem
}

function isSuccessfulRead(item: ProcessStep | undefined): item is ToolItem {
  return item?.type === 'tool' && item.name === 'read_file' && !item.approval && !item.decision
    && !!item.result && !item.result.is_error && (item.result.status ?? 'succeeded') === 'succeeded'
}

export function groupProcess(items: Item[]): (TextItem | ProcessItem)[] {
  const groups: (TextItem | ProcessItem)[] = []
  let process: ProcessItem | undefined
  for (const item of items) {
    if (item.type !== 'tool' && item.type !== 'reasoning' && item.type !== 'thinking') {
      groups.push(item)
      process = undefined
      continue
    }
    if (!process) {
      process = { type: 'process', key: `process-${item.key}`, steps: [] }
      groups.push(process)
    }
    if (item.type === 'thinking') {
      process.clock = item
      continue
    }
    const steps = process.steps
    const previous = steps.at(-1)
    if (isSuccessfulRead(item) && previous?.type === 'read-group') {
      previous.tools.push(item)
    } else if (isSuccessfulRead(item) && isSuccessfulRead(previous)) {
      steps[steps.length - 1] = { type: 'read-group', key: `reads-${previous.key}`, tools: [previous, item] }
    } else {
      steps.push(item)
    }
  }
  return groups
}

function brief(input: string): string {
  try {
    const value = JSON.parse(input)
    return String(value.path ?? value.pattern ?? value.command ?? '')
  } catch { return input }
}

function runItems(run: Run, live: boolean): Item[] {
  const items: Item[] = []
  const tools = new Map<string, ToolItem>()
  const approvals = new Map<string, ToolItem>()
  const runningTools = new Set<string>()
  const toolFor = (callId: string, key: string, name: string, args: string) => {
    const existing = tools.get(callId)
    if (existing) return existing
    const tool: ToolItem = { type: 'tool', key, callId, name, args }
    tools.set(callId, tool)
    items.push(tool)
    return tool
  }

  const interrupted = run.status === 'stopping' || (run.status === 'finished' && run.outcome !== 'success' && run.outcome !== 'empty')
  let reasoning: ReasoningStep | undefined
  let answering = false
  for (const event of run.timeline) {
    const key = `${run.id}-${event.seq}`
    if (event.type === 'reasoning.delta') {
      if (!event.text) continue
      if (reasoning) reasoning.text += event.text
      else {
        reasoning = { type: 'reasoning', key, text: event.text, status: 'streaming' }
        items.push(reasoning)
      }
      answering = false
      continue
    }
    if (reasoning) {
      reasoning.status = interrupted && event.type === 'notice' && (event.text ?? event.message) === run.message
        ? 'interrupted' : 'received'
      reasoning = undefined
    }
    switch (event.type) {
      case 'user.message':
      case 'assistant.delta':
      case 'notice':
      case 'compact': {
        const type = event.type === 'user.message' && run.origin !== 'team' ? 'user'
          : event.type === 'assistant.delta' ? 'assistant' : 'notice'
        items.push({ type, key, text: event.text ?? event.message ?? '正在处理上下文' })
        if (type === 'assistant') answering = !!event.text
        if (event.type === 'compact') answering = false
        break
      }
      case 'tool.start':
      case 'tool.end': {
        const callId = event.call_id || key
        const tool = toolFor(callId, key, event.name ?? '', brief(event.args ?? ''))
        if (event.file_path) tool.filePath = event.file_path
        if (event.result) tool.result = event.result
        if (event.type === 'tool.start') runningTools.add(callId)
        else runningTools.delete(callId)
        answering = false
        break
      }
      case 'approval.requested': {
        if (!event.approval) break
        const approval = event.approval
        const tool = toolFor(approval.call_id || key, key, approval.name, brief(JSON.stringify(approval.args ?? {})))
        tool.approval = approval
        approvals.set(approval.id, tool)
        break
      }
      case 'approval.settled': {
        const tool = approvals.get(event.approval_id ?? '')
        if (tool) tool.decision = event.decision
        break
      }
    }
  }
  if (reasoning && run.status !== 'running') {
    reasoning.status = interrupted ? 'interrupted' : 'received'
  }

  let status: ThinkingItem['status'] = ''
  if (live && run.status === 'running') {
    if (run.pending.length) status = '等待审批'
    else if (runningTools.size) status = '正在执行工具'
    else status = answering ? '正在回答' : '正在处理'
  }
  if (status || run.elapsed_ms != null) {
    const clock: ThinkingItem = {
      type: 'thinking', key: `${run.id}-thinking`, text: '', status,
      elapsedMs: run.elapsed_ms, clockRunning: live && run.status !== 'finished',
    }
    const firstReply = items.findIndex(item => item.type !== 'user' && item.type !== 'notice'
      && (item.type !== 'reasoning' || item.text.trim()))
    items.splice(firstReply < 0 ? items.length : firstReply, 0, clock)
  }
  return items.filter(item => item.type !== 'reasoning' || item.text.trim())
}

function turnSignature(items: Item[]): string {
  const sequence: (string | [string, string])[] = []
  for (const item of items) {
    if (item.type === 'tool') sequence.push([item.callId, item.name])
    if (item.type === 'assistant') {
      const previous = sequence.at(-1)
      if (typeof previous === 'string') sequence[sequence.length - 1] = previous + item.text
      else sequence.push(item.text)
    }
  }
  return JSON.stringify(sequence)
}

function joinAssistantBody(items: Item[]): Item[] {
  const result: Item[] = []
  let body: TextItem | undefined
  for (const item of items) {
    if (item.type === 'assistant') {
      if (body) body.text += item.text
      else body = item
      continue
    }
    if (body && item.type !== 'reasoning' && item.type !== 'thinking') {
      result.push(body)
      body = undefined
    }
    result.push(item)
  }
  if (body) result.push(body)
  return result
}

function restoreSavedEnding(projected: Item[], savedTurn: Item[], run: Run): Item[] | null {
  const ending = savedTurn.at(-1)
  if (ending?.type !== 'assistant') return null
  const preceding = savedTurn.at(-2)
  const lastTool = projected.filter(item => item.type === 'tool').at(-1)
  const lastToolIndex = lastTool ? projected.lastIndexOf(lastTool) : -1
  const terminal = run.timeline.filter(event => event.type !== 'approval.settled' && event.type !== 'assistant.delta').at(-1)
  const terminalNotice = (run.outcome === 'cancelled' || run.outcome === 'limit') && terminal?.type === 'notice'
    && (terminal.text ?? terminal.message) === ending.text && run.message === ending.text
  const failedAfterTools = run.outcome === 'error' && preceding?.type === 'tool' && !!preceding.result && lastToolIndex >= 0
  // The agent emits a fallback after any streamed whitespace, but only saves the fallback.
  const syntheticAnswer = (run.outcome === 'empty' || run.outcome === 'truncated')
    && (ending.text === '模型未返回正文' || ending.text === '本轮工具已执行，可以继续提问')
    && projected.slice(lastToolIndex + 1).map(item => item.type === 'assistant' ? item.text : '').join('').trimStart() === ending.text
  if (!terminalNotice && !failedAfterTools && !syntheticAnswer) return null

  const noticeKey = terminalNotice ? `${run.id}-${terminal.seq}` : undefined
  const replay = projected.filter((item, index) => item.key !== noticeKey && (item.type !== 'assistant' || index <= lastToolIndex))
  replay.push(ending)
  const signature = turnSignature(savedTurn)
  if (turnSignature(replay) === signature) return replay
  if (run.outcome !== 'cancelled' || !terminalNotice || !lastTool) return null

  // On cancellation the archive also records calls from the batch that never started.
  const lastSavedToolIndex = savedTurn.findIndex(item => item.type === 'tool' && item.callId === lastTool.callId && item.name === lastTool.name)
  if (lastSavedToolIndex < 0) return null
  const unstarted = savedTurn.slice(lastSavedToolIndex + 1, -1)
  if (!unstarted.length || !unstarted.every(item => item.type === 'tool' && item.result?.is_error && item.result.text === ending.text)) return null
  replay.splice(replay.indexOf(lastTool) + 1, 0, ...unstarted)
  if (turnSignature(replay) !== signature) return null
  for (const item of unstarted) {
    if (item.type === 'tool' && item.result) item.result.status = 'cancelled'
  }
  return replay
}

function compactStatus(run: Run): TextItem {
  const key = `${run.id}-compact`
  let text: string
  if (run.status === 'running') text = '正在压缩上下文'
  else if (run.status === 'stopping') text = '正在停止压缩'
  else if (run.outcome === 'cancelled') text = run.message || '已停止压缩'
  else {
    const result = run.timeline.find(event => event.type === 'compact'
      && event.detail?.trigger === 'manual' && event.detail.outcome)?.detail
    if (run.outcome === 'success') {
      text = result && result.after_tokens !== null
        ? `已压缩上下文 · 估算 Token ${result.before_tokens} → ${result.after_tokens}` : '已压缩上下文'
    } else text = result?.error || run.message || '上下文压缩未完成'
  }
  return { type: 'compact', key, text }
}

export function timeline(history: Message[], run: Run | null, retained: Run | null = null): Item[] {
  const items: Item[] = []
  const historyBatch = new Map<string, ToolItem>()
  let lastQuestionIndex = -1
  for (const [index, message] of history.entries()) {
    if (message.kind === 'compact_bridge') continue
    if (message.role !== 'tool' && message.content) {
      const type = message.kind === 'compact_summary' ? 'compact-summary' : message.role
      if (type === 'user') lastQuestionIndex = items.length
      items.push({ type, key: 'history-' + index, text: message.content })
    }
    for (const call of message.tool_calls) {
      const item: ToolItem = {
        type: 'tool', key: `history-tool-${index}-${call.id}`, callId: call.id, name: call.name, args: brief(call.input),
      }
      items.push(item)
      historyBatch.set(call.id, item)
    }
    for (const result of message.tool_results) {
      const item = historyBatch.get(result.tool_call_id)
      if (item) {
        item.result = { text: result.content, is_error: result.is_error }
        historyBatch.delete(result.tool_call_id)
      }
    }
  }
  const shownRun = run ?? retained
  if (shownRun?.operation === 'compact') {
    const status = compactStatus(shownRun)
    items.push(status)
    for (const event of shownRun.timeline) {
      if (event.type !== 'notice') continue
      const text = event.text ?? event.message
      if (text && text !== status.text) items.push({ type: 'notice', key: `${shownRun.id}-${event.seq}`, text })
    }
    return items
  }
  if (run) return items.concat(joinAssistantBody(runItems(run, true)))
  if (!retained?.saved || retained.status !== 'finished' || lastQuestionIndex < 0) return items
  const savedQuestion = items[lastQuestionIndex]
  const question = retained.timeline.find(event => event.type === 'user.message')?.text
  if (savedQuestion.type !== 'user' || savedQuestion.text !== question) return items

  const savedTurn = items.slice(lastQuestionIndex + 1)
  const projected = runItems(retained, false)
  const savedTools = new Map<string, ToolItem>()
  for (const item of savedTurn) {
    if (item.type === 'tool' && item.result) savedTools.set(item.callId, item)
  }
  for (const item of projected) {
    if (item.type !== 'tool') continue
    const saved = savedTools.get(item.callId)
    if (saved?.result && saved.name === item.name) {
      saved.filePath = item.filePath
      saved.approval = item.approval
      saved.decision = item.decision
      if (item.result) {
        saved.result.status = item.result.status
        saved.result.exit_code = item.result.exit_code
      }
    }
  }

  // A rolled back stream can repeat the preceding question and emit identical text.
  // Tool calls identify persisted work. Without them, require a committed answer.
  const committedAnswer = ['success', 'truncated', 'empty'].includes(retained.outcome ?? '')
    && projected.some(item => item.type === 'assistant' && item.text)
  const exactMatch = (committedAnswer || savedTools.size) && turnSignature(projected) === turnSignature(savedTurn)
  const replay = exactMatch ? projected : restoreSavedEnding(projected, savedTurn, retained)
  if (!replay) return items

  return items.slice(0, lastQuestionIndex).concat(joinAssistantBody(replay).map(item => (
    item.type === 'tool' ? savedTools.get(item.callId) ?? item : item
  )))
}
