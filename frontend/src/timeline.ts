import type { Approval, Message, Run, ToolResult } from './protocol'

export interface ToolItem {
  type: 'tool'
  key: string
  callId: string
  name: string
  args: string
  result?: ToolResult
  approval?: Approval
  decision?: string
}

export type Item = { type: 'user' | 'assistant' | 'notice'; key: string; text: string } | ToolItem

function brief(input: string): string {
  try {
    const value = JSON.parse(input)
    return String(value.path ?? value.pattern ?? value.command ?? '')
  } catch { return input }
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
  for (const [index, message] of history.entries()) {
    if (message.role !== 'tool' && message.content)
      items.push({ type: message.role, key: 'history-' + index, text: message.content })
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
  for (const event of source.timeline) {
    const key = source.id + '-' + event.seq
    if (event.type === 'user.message' || event.type === 'assistant.delta' || event.type === 'notice' || event.type === 'compact') {
      if (!run) continue
      const type = event.type === 'user.message' ? 'user' : event.type === 'assistant.delta' ? 'assistant' : 'notice'
      items.push({ type, key, text: event.text ?? event.message ?? '正在处理上下文' })
    } else if (event.type === 'tool.start' || event.type === 'tool.end') {
      const tool = run ? toolFor(event.call_id || key, event.name ?? '', brief(event.args ?? ''))
        : applied.get(event.call_id ?? '')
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
  return items
}

export function pathname(approval: Approval): string {
  const value = approval.args.path
  if (typeof value !== 'string') return ''
  return value.split(/[\\/]/).at(-1) ?? value
}

export function replacement(approval: Approval | null | undefined) {
  if (approval?.name !== 'edit_file') return null
  const old = approval.args.old_string
  const next = approval.args.new_string
  if (typeof next !== 'string' || typeof old !== 'string') return null
  const lines = (value: string) => value ? value.replace(/\r?\n$/, '').split(/\r?\n/) : []
  return { removed: lines(old), added: lines(next) }
}
