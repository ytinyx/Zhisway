import type { Approval, Message, Run } from './protocol'

export type Item =
  | { type: 'user' | 'assistant' | 'notice'; key: string; text: string }
  | { type: 'tool'; key: string; name: string; args: string; result?: { text: string; is_error: boolean } }
  | { type: 'approval'; key: string; approval: Approval; decision?: string }

function brief(input: string): string {
  try {
    const value = JSON.parse(input)
    return String(value.path ?? value.pattern ?? value.command ?? '')
  } catch { return input }
}

export function timeline(history: Message[], run: Run | null): Item[] {
  const items: Item[] = []
  const tools = new Map<string, Extract<Item, { type: 'tool' }>>()
  for (const [index, message] of history.entries()) {
    if (message.role !== 'tool' && message.content)
      items.push({ type: message.role, key: 'history-' + index, text: message.content })
    for (const call of message.tool_calls) {
      const tool = { type: 'tool' as const, key: call.id, name: call.name, args: brief(call.input) }
      tools.set(call.id, tool)
      items.push(tool)
    }
    for (const result of message.tool_results) {
      const item = tools.get(result.tool_call_id)
      if (item) item.result = { text: result.content, is_error: result.is_error }
    }
  }
  if (!run) return items
  const approvals = new Map<string, Extract<Item, { type: 'approval' }>>()
  const approvalsByCall = new Map<string, string>()
  for (const event of run.timeline) {
    const key = run.id + '-' + event.seq
    if (event.type === 'user.message' || event.type === 'assistant.delta' || event.type === 'notice' || event.type === 'compact') {
      const type = event.type === 'user.message' ? 'user' : event.type === 'assistant.delta' ? 'assistant' : 'notice'
      items.push({ type, key, text: event.text ?? event.message ?? '正在处理上下文' })
    } else if (event.type === 'tool.start' || event.type === 'tool.end') {
      const id = event.call_id || key
      let tool = tools.get(id)
      if (!tool) {
        tool = { type: 'tool', key: id, name: event.name ?? '', args: brief(event.args ?? '') }
        tools.set(id, tool)
        items.push(tool)
      }
      if (event.result) tool.result = event.result
    } else if (event.type === 'approval.requested' && event.approval) {
      const approval = event.approval
      const item = { type: 'approval' as const, key: approval.id, approval }
      const position = items.findIndex(entry => entry.key === approval.call_id)
      if (position >= 0) items.splice(position, 1)
      items.push(item)
      approvals.set(approval.id, item)
      approvalsByCall.set(approval.call_id, approval.id)
    } else if (event.type === 'approval.settled') {
      const item = approvals.get(event.approval_id ?? '')
      if (item) item.decision = event.decision
    }
  }
  for (const [id] of approvalsByCall) {
    const tool = tools.get(id)
    if (tool?.result) items.push({ ...tool, key: 'result-' + id })
  }
  return items
}

export function pathname(approval: Approval): string {
  const value = approval.args.path
  if (typeof value !== 'string') return ''
  return value.split(/[\\/]/).at(-1) ?? value
}

export function replacement(approval: Approval | null) {
  if (approval?.name !== 'edit_file') return null
  const old = approval.args.old_string
  const next = approval.args.new_string
  if (typeof next !== 'string' || typeof old !== 'string') return null
  const lines = (value: unknown) => typeof value === 'string' && value ? value.replace(/\n$/, '').split('\n') : []
  return { removed: lines(old), added: lines(next) }
}
