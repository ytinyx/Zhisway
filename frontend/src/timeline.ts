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

export type Item = { type: 'user' | 'assistant' | 'notice'; key: string; text: string } | ToolItem | ThinkingItem

type ReadGroup = { type: 'read-group'; key: string; tools: ToolItem[] }

function isSuccessfulRead(item: Item | ReadGroup | undefined): item is ToolItem {
  return item?.type === 'tool' && item.name === 'read_file' && !item.approval && !item.decision
    && !!item.result && !item.result.is_error && (item.result.status ?? 'succeeded') === 'succeeded'
}

export function groupReadReceipts(items: Item[]): (Item | ReadGroup)[] {
  const groups: (Item | ReadGroup)[] = []
  for (const item of items) {
    const previous = groups.at(-1)
    if (isSuccessfulRead(item) && previous?.type === 'read-group') {
      previous.tools.push(item)
    } else if (isSuccessfulRead(item) && isSuccessfulRead(previous)) {
      groups[groups.length - 1] = { type: 'read-group', key: `reads-${previous.key}`, tools: [previous, item] }
    } else {
      groups.push(item)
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

function thinkingItem(run: Run, live: boolean): ThinkingItem | null {
  const segments: string[] = []
  const runningTools = new Set<string>()
  let previousType = ''
  let answering = false
  for (const event of run.timeline) {
    if (event.type === 'reasoning.delta' && event.text) {
      if (segments.length && previousType !== event.type) segments.push('\n\n')
      segments.push(event.text)
      answering = false
    } else if (event.type === 'assistant.delta' && event.text) {
      answering = true
    } else if (event.type === 'tool.start' && event.call_id) {
      runningTools.add(event.call_id)
      answering = false
    } else if (event.type === 'tool.end' && event.call_id) {
      runningTools.delete(event.call_id)
      answering = false
    } else if (event.type === 'compact') {
      answering = false
    }
    previousType = event.type
  }

  let status: ThinkingItem['status'] = ''
  if (live && run.status === 'running') {
    if (run.pending.length) status = '等待审批'
    else if (runningTools.size) status = '正在执行工具'
    else status = answering ? '正在回答' : '正在处理'
  }
  const text = segments.join('').trim()
  const elapsedMs = run.elapsed_ms
  const clockRunning = live && run.status !== 'finished'
  return text || status || elapsedMs != null
    ? { type: 'thinking', key: `${run.id}-thinking`, text, status, elapsedMs, clockRunning }
    : null
}

function matchesSavedTurn(items: Item[], turnStart: number, run: Run): boolean {
  const user = items[turnStart - 1]
  const question = run.timeline.find(event => event.type === 'user.message')?.text
  if (user?.type !== 'user' || user.text !== question) return false
  const answer = run.timeline.filter(event => event.type === 'assistant.delta').map(event => event.text).join('')
  const saved = items.slice(turnStart).map(item => item.type === 'assistant' ? item.text : '').join('')
  return !!answer && answer === saved
}

export function timeline(history: Message[], run: Run | null, retained: Run | null = null): Item[] {
  const items: Item[] = []
  const tools = new Map<string, ToolItem>()
  const approvals = new Map<string, ToolItem>()
  const toolFor = (key: string, name: string, args: string) => {
    const existing = tools.get(key)
    if (existing) return existing
    const tool: ToolItem = { type: 'tool', key, callId: key, name, args }
    tools.set(key, tool)
    items.push(tool)
    return tool
  }
  const historyBatch = new Map<string, ToolItem>()
  const applied = new Map<string, ToolItem>()
  let turnStart = 0
  for (const [index, message] of history.entries()) {
    if (message.role !== 'tool' && message.content) {
      items.push({ type: message.role, key: 'history-' + index, text: message.content })
      if (message.role === 'user') turnStart = items.length
    }
    for (const call of message.tool_calls) {
      const item = toolFor('history-tool-' + index + '-' + call.id, call.name, brief(call.input))
      item.callId = call.id
      historyBatch.set(call.id, item)
    }
    for (const result of message.tool_results) {
      const item = historyBatch.get(result.tool_call_id)
      if (item) {
        item.result = { text: result.content, is_error: result.is_error }
        applied.set(result.tool_call_id, item)
        historyBatch.delete(result.tool_call_id)
      }
    }
  }
  const source = run ?? retained
  if (!source) return items
  if (run) turnStart = items.length
  for (const event of source.timeline) {
    const key = source.id + '-' + event.seq
    if (event.type === 'user.message' || event.type === 'assistant.delta' || event.type === 'notice' || event.type === 'compact') {
      if (!run) continue
      const type = event.type === 'user.message' ? 'user' : event.type === 'assistant.delta' ? 'assistant' : 'notice'
      items.push({ type, key, text: event.text ?? event.message ?? '正在处理上下文' })
      if (type === 'user') turnStart = items.length
    } else if (event.type === 'tool.start' || event.type === 'tool.end') {
      const tool = run ? toolFor(event.call_id || key, event.name ?? '', brief(event.args ?? ''))
        : applied.get(event.call_id ?? '')
      if (tool && event.file_path) tool.filePath = event.file_path
      if (tool && event.result) tool.result = event.result
    } else if (event.type === 'approval.requested' && event.approval) {
      const approval = event.approval
      const tool = run ? toolFor(approval.call_id || key, approval.name, brief(JSON.stringify(approval.args)))
        : applied.get(approval.call_id)
      if (tool) {
        tool.approval = approval
        approvals.set(approval.id, tool)
      }
    } else if (event.type === 'approval.settled') {
      const tool = approvals.get(event.approval_id ?? '')
      if (tool) tool.decision = event.decision
    }
  }
  const thinking = thinkingItem(source, !!run)
  if (thinking && (run || matchesSavedTurn(items, turnStart, source))) items.splice(turnStart, 0, thinking)
  return items
}
