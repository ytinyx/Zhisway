const assert = require('node:assert/strict')
const { test } = require('node:test')

function running() {
  return { id: 'current', last_seq: 0, status: 'running', pending: [], timeline: [], changes: [] }
}

test('manual compaction shows one progress row and restores its token counts beside the archived text', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { groupProcess, timeline } = await import('../src/timeline.ts')
  const run = { ...running(), operation: 'compact' }
  const history = [
    { role: 'user', content: 'old question', tool_calls: [], tool_results: [] },
    { role: 'assistant', content: 'old answer', tool_calls: [], tool_results: [] },
  ]
  applyEvent(run, { seq: 1, type: 'run.started', elapsed_ms: 0 })
  applyEvent(run, { seq: 2, type: 'compact', detail: { trigger: 'manual', before_tokens: 2048, after_tokens: null, error: '' } })
  const before = groupProcess(timeline(history, run))
  assert.deepEqual(before.map(item => item.text), ['old question', 'old answer', '正在压缩上下文'])

  applyEvent(run, { seq: 3, type: 'compact', detail: { trigger: 'manual', before_tokens: 2048, after_tokens: 768, outcome: 'success', error: '' } })
  assert.equal(timeline(history, run).at(-1).text, '正在压缩上下文')
  applyEvent(run, { seq: 4, type: 'run.finished', elapsed_ms: 500, outcome: 'success', saved: true })
  const after = groupProcess(timeline(history, null, run))
  assert.deepEqual(after.slice(0, -1), before.slice(0, -1))
  assert.equal(after.at(-1).key, before.at(-1).key)
  assert.equal(after.at(-1).text, '已压缩上下文 · 估算 Token 2048 → 768')
})

test('manual compaction reports the actual failure or stopping and cancellation once', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { timeline } = await import('../src/timeline.ts')
  const failed = { ...running(), operation: 'compact' }
  const message = '没有足够历史进行压缩'
  applyEvent(failed, { seq: 1, type: 'compact', detail: { trigger: 'manual', before_tokens: 32, after_tokens: null, outcome: 'error', error: message } })
  applyEvent(failed, { seq: 2, type: 'notice', message })
  applyEvent(failed, { seq: 3, type: 'run.finished', outcome: 'error', message })
  assert.deepEqual(timeline([], failed).map(item => item.text), [message])

  const stopped = { ...running(), operation: 'compact' }
  applyEvent(stopped, { seq: 1, type: 'run.stopping' })
  assert.deepEqual(timeline([], stopped).map(item => item.text), ['正在停止压缩'])
  applyEvent(stopped, { seq: 2, type: 'compact', detail: { trigger: 'manual', before_tokens: 768, after_tokens: null, outcome: 'cancelled', error: '' } })
  applyEvent(stopped, { seq: 3, type: 'run.finished', outcome: 'cancelled' })
  assert.deepEqual(timeline([], stopped).map(item => item.text), ['已停止压缩'])
})

test('a manual compaction retains a separate archive warning alongside token counts', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { timeline } = await import('../src/timeline.ts')
  const run = { ...running(), operation: 'compact' }
  const warning = '上下文压缩已生效，但无法保存会话。'
  applyEvent(run, { seq: 1, type: 'compact', detail: { trigger: 'manual', before_tokens: 2048, after_tokens: 768, outcome: 'success', error: '' } })
  applyEvent(run, { seq: 2, type: 'notice', message: warning })
  applyEvent(run, { seq: 3, type: 'run.finished', outcome: 'success', message: warning, saved: false })
  assert.deepEqual(timeline([], run).map(item => [item.type, item.text]), [
    ['compact', '已压缩上下文 · 估算 Token 2048 → 768'], ['notice', warning],
  ])
})

test('archived compact summaries are distinct from messages and only a marked bridge is hidden', async () => {
  const { groupProcess, timeline } = await import('../src/timeline.ts')
  const entry = (role, content, kind) => ({ role, content, kind, tool_calls: [], tool_results: [] })
  const summary = '## 先前决定\n保留关于青禾的记录。'
  const bridge = '我会基于以上上下文继续。'
  const history = [
    entry('user', summary, 'compact_summary'), entry('assistant', bridge, 'compact_bridge'),
    entry('user', summary), entry('assistant', bridge),
  ]
  assert.deepEqual(groupProcess(timeline(history, null)).map(item => [item.type, item.text]), [
    ['compact-summary', summary], ['user', summary], ['assistant', bridge],
  ])
})

test('automatic compaction still uses its ordinary response notice', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { timeline } = await import('../src/timeline.ts')
  const run = running()
  applyEvent(run, { seq: 1, type: 'compact', detail: { trigger: 'auto', before_tokens: 2048, after_tokens: 768, error: '' } })
  assert.equal(timeline([], run)[0].type, 'notice')
  assert.equal(timeline([], run)[0].text, '正在处理上下文')
})

test('stale snapshots and duplicate events cannot reopen settled approval or duplicate changes', async () => {
  const { applyEvent, newestSnapshot } = await import('../src/protocol.ts')
  const current = running()
  const request = { seq: 1, type: 'approval.requested', approval: { id: 'auth' } }
  applyEvent(current, request)
  const stale = structuredClone(current)
  applyEvent(current, { seq: 2, type: 'approval.settled', approval_id: 'auth', decision: 'allow' })
  applyEvent(current, request)
  const confirmation = { seq: 3, type: 'file.change', key: 'file', change: { key: 'file' } }
  applyEvent(current, confirmation)
  applyEvent(current, confirmation)
  assert.equal(newestSnapshot(current, stale), current)
  assert.deepEqual(current.pending, [])
  assert.deepEqual(current.changes, [{ key: 'file' }])
  applyEvent(current, { seq: 4, type: 'file.change', key: 'file', change: null })
  assert.deepEqual(current.changes, [])
})

test('archived and live receipts with the same call identifier have separate rows', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const history = [
    { role: 'assistant', content: '', tool_calls: [{ id: 'tool', name: 'read_file', input: '{"path":"old"}' }], tool_results: [] },
    { role: 'tool', content: '', tool_calls: [], tool_results: [{ tool_call_id: 'tool', content: 'old result', is_error: false }] },
  ]
  const current = running()
  current.timeline = [
    { seq: 1, type: 'user.message', text: 'new' },
    { seq: 2, type: 'tool.start', call_id: 'tool', name: 'edit_file', args: 'new' },
    { seq: 3, type: 'approval.requested', approval: { id: 'a', call_id: 'tool', name: 'edit_file' } },
  ]
  const [archived, user, thinking, live] = timeline(history, current)
  assert.equal(archived.result.text, 'old result')
  assert.equal(user.text, 'new')
  assert.equal(thinking.type, 'thinking')
  assert.equal(live.approval.id, 'a')
  assert.notEqual(archived.key, live.key)
})

test('reasoning deltas extend one step with a stable key until a tool starts', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { timeline } = await import('../src/timeline.ts')
  const run = running()
  applyEvent(run, { seq: 1, type: 'user.message', text: 'check two files' })
  applyEvent(run, { seq: 2, type: 'reasoning.delta', text: 'Review' })
  const first = timeline([], run).find(item => item.type === 'reasoning')
  assert.equal(first?.status, 'streaming')

  applyEvent(run, { seq: 3, type: 'reasoning.delta', text: ' both files.' })
  const items = timeline([], run)
  assert.deepEqual(items.filter(item => item.type === 'reasoning'), [
    { type: 'reasoning', key: first.key, text: 'Review both files.', status: 'streaming' },
  ])

  applyEvent(run, { seq: 4, type: 'tool.start', call_id: 'r1', name: 'read_file' })
  applyEvent(run, { seq: 5, type: 'tool.end', call_id: 'r1', result: { text: 'found', is_error: false } })
  applyEvent(run, { seq: 6, type: 'reasoning.delta', text: 'Check the result.' })
  assert.deepEqual(timeline([], run).slice(2).map(item => [item.type, item.status]), [
    ['reasoning', 'received'], ['tool', undefined], ['reasoning', 'streaming'],
  ])
  applyEvent(run, { seq: 7, type: 'notice', message: 'stopped' })
  applyEvent(run, { seq: 8, type: 'run.finished', outcome: 'cancelled', message: 'stopped', elapsed_ms: 300 })
  assert.deepEqual(timeline([], run).filter(item => item.type === 'reasoning').map(item => item.status), [
    'received', 'interrupted',
  ])
})

test('a process groups consecutive successful reads within chronological message boundaries', async () => {
  const { groupProcess, timeline } = await import('../src/timeline.ts')
  assert.equal(typeof groupProcess, 'function')
  const run = running()
  const read = (seq, callId) => [
    { seq, type: 'tool.start', call_id: callId, name: 'read_file' },
    { seq: seq + 1, type: 'tool.end', call_id: callId, result: { text: callId, is_error: false } },
  ]
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'check files' },
    { seq: 2, type: 'notice', message: 'starting' },
    { seq: 3, type: 'reasoning.delta', text: 'plan' },
    ...read(4, 'one'), ...read(6, 'two'),
    { seq: 8, type: 'reasoning.delta', text: 'check' },
    ...read(9, 'three'),
    { seq: 11, type: 'assistant.delta', text: 'intermediate answer' },
    ...read(12, 'four'),
    { seq: 14, type: 'notice', message: 'progress' },
    ...read(15, 'five'),
    { seq: 17, type: 'approval.requested', approval: { id: 'read-auth', call_id: 'five', name: 'read_file', args: {} } },
    ...read(18, 'six'),
  ]
  const beforeTool = { ...run, timeline: run.timeline.slice(0, 2) }
  const items = groupProcess(timeline([], run))
  assert.deepEqual(items.map(item => item.type), ['user', 'notice', 'process', 'assistant', 'process', 'notice', 'process'])
  assert.equal(items[2].key, groupProcess(timeline([], beforeTool)).at(-1).key)
  assert.deepEqual(items[2].steps.map(step => step.type), ['reasoning', 'read-group', 'reasoning', 'tool'])
  assert.deepEqual(items[2].steps[1].tools.map(tool => tool.callId), ['one', 'two'])
  assert.equal(items[2].clock?.status, '正在处理')
  assert.equal(items.filter(item => item.clock).length, 1)
  assert.equal(items[4].steps[0].callId, 'four')
  assert.deepEqual(items[6].steps.map(step => step.callId), ['five', 'six'])
  assert.equal(items[6].steps[0].approval.id, 'read-auth')
})

test('a retained run restores reasoning positions around archived receipts and assistant text', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const history = [
    { role: 'user', content: 'change file', tool_calls: [], tool_results: [] },
    { role: 'assistant', content: 'checking now', tool_calls: [{ id: 'edit', name: 'edit_file', input: '{"path":"file"}' }], tool_results: [] },
    { role: 'tool', content: '', tool_calls: [], tool_results: [{ tool_call_id: 'edit', content: 'not approved', is_error: true }] },
    { role: 'assistant', content: 'finished', tool_calls: [], tool_results: [] },
  ]
  const run = { ...running(), status: 'finished', outcome: 'success', saved: true, elapsed_ms: 2500 }
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'change file' },
    { seq: 2, type: 'reasoning.delta', text: 'plan' },
    { seq: 3, type: 'assistant.delta', text: 'checking ' },
    { seq: 4, type: 'reasoning.delta', text: 'check again' },
    { seq: 5, type: 'assistant.delta', text: 'now' },
    { seq: 6, type: 'tool.start', call_id: 'edit', name: 'edit_file' },
    { seq: 7, type: 'approval.requested', approval: { id: 'edit-auth', call_id: 'edit', name: 'edit_file', args: { path: 'file' } } },
    { seq: 8, type: 'approval.settled', approval_id: 'edit-auth', decision: 'deny' },
    { seq: 9, type: 'tool.end', call_id: 'edit', result: { text: 'not approved', is_error: true, status: 'denied' } },
    { seq: 10, type: 'reasoning.delta', text: 'summarize' },
    { seq: 11, type: 'assistant.delta', text: 'finished' },
  ]
  const items = timeline(history, null, run)
  assert.deepEqual(items.map(item => item.type), [
    'user', 'thinking', 'reasoning', 'reasoning', 'assistant', 'tool', 'reasoning', 'assistant',
  ])
  assert.equal(items[1].elapsedMs, 2500)
  assert.equal(items[1].clockRunning, false)
  assert.equal(items[4].text, 'checking now')
  assert.equal(items[5].decision, 'deny')
  assert.equal(items[5].approval.id, 'edit-auth')
  assert.equal(items[5].result.status, 'denied')

  const otherTurn = structuredClone(history)
  otherTurn[1].tool_calls[0].id = 'older-edit'
  otherTurn[2].tool_results[0].tool_call_id = 'older-edit'
  const rewound = timeline(otherTurn, null, run)
  assert.deepEqual(rewound.map(item => item.type), ['user', 'assistant', 'tool', 'assistant'])
  assert.equal(rewound[2].approval, undefined)
})

test('reasoning between streamed answer deltas preserves one complete Markdown fence', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const run = running()
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'show code' },
    { seq: 2, type: 'assistant.delta', text: '```js\nconst n = ' },
    { seq: 3, type: 'reasoning.delta', text: 'Use a number.' },
    { seq: 4, type: 'assistant.delta', text: '1\n```' },
  ]
  const first = timeline([], { ...run, timeline: run.timeline.slice(0, 2) }).at(-1)
  const items = timeline([], run)
  assert.deepEqual(items.map(item => item.type), ['user', 'thinking', 'reasoning', 'assistant'])
  assert.equal(items[3].text, '```js\nconst n = 1\n```')
  assert.equal(items[3].key, first.key)
})

test('a retained empty response restores the saved fallback after streamed whitespace', async () => {
  const { applyEvent } = await import('../src/protocol.ts')
  const { timeline } = await import('../src/timeline.ts')
  const question = 'show code'
  const fallback = '模型未返回正文'
  const history = [
    { role: 'user', content: question, tool_calls: [], tool_results: [] },
    { role: 'assistant', content: fallback, tool_calls: [], tool_results: [] },
  ]
  for (const outcome of ['empty', 'truncated']) {
    const run = running()
    applyEvent(run, { seq: 1, type: 'user.message', text: question })
    applyEvent(run, { seq: 2, type: 'assistant.delta', text: '\n' })
    applyEvent(run, { seq: 3, type: 'reasoning.delta', text: 'Need more time.' })
    applyEvent(run, { seq: 4, type: 'assistant.delta', text: '    ' })
    applyEvent(run, { seq: 5, type: 'assistant.delta', text: fallback })
    applyEvent(run, { seq: 6, type: 'run.finished', outcome, saved: true, elapsed_ms: 2500 })

    const items = timeline(history, null, run)
    assert.deepEqual(items.map(item => item.type), ['user', 'thinking', 'reasoning', 'assistant'])
    assert.equal(items[1].elapsedMs, 2500)
    assert.equal(items[2].text, 'Need more time.')
    assert.equal(items[3].text, fallback)
  }
})

test('a retained cancellation preserves the archived marker in place of unsaved partial output', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const cancelled = '（已取消。）'
  const history = [
    { role: 'user', content: 'show code', tool_calls: [], tool_results: [] },
    { role: 'assistant', content: cancelled, tool_calls: [], tool_results: [] },
  ]
  const run = { ...running(), status: 'finished', outcome: 'cancelled', saved: true, message: cancelled, elapsed_ms: 2500 }
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'show code' },
    { seq: 2, type: 'assistant.delta', text: 'Incomplete' },
    { seq: 3, type: 'reasoning.delta', text: 'Need more time.' },
    { seq: 4, type: 'notice', message: cancelled },
  ]
  const items = timeline(history, null, run)
  assert.deepEqual(items.map(item => item.type), ['user', 'thinking', 'reasoning', 'assistant'])
  assert.equal(items[2].status, 'interrupted')
  assert.equal(items[3].text, cancelled)
  assert.deepEqual(timeline(history, null, { ...run, timeline: run.timeline.slice(0, 3) }).map(item => item.type), [
    'user', 'assistant',
  ])
})

test('a retained cancellation preserves archived tools that never started', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const cancelled = '（已取消。）'
  const history = [
    { role: 'user', content: 'write two files', tool_calls: [], tool_results: [] },
    { role: 'assistant', content: 'I will write both.', tool_calls: [
      { id: 'first', name: 'write_file', input: '{"path":"first"}' },
      { id: 'second', name: 'write_file', input: '{"path":"second"}' },
    ], tool_results: [] },
    { role: 'tool', content: '', tool_calls: [], tool_results: [
      { tool_call_id: 'first', content: cancelled, is_error: true },
      { tool_call_id: 'second', content: cancelled, is_error: true },
    ] },
    { role: 'assistant', content: cancelled, tool_calls: [], tool_results: [] },
  ]
  const run = { ...running(), status: 'finished', outcome: 'cancelled', saved: true, message: cancelled, elapsed_ms: 2500 }
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'write two files' },
    { seq: 2, type: 'reasoning.delta', text: 'Plan both writes.' },
    { seq: 3, type: 'assistant.delta', text: 'I will write both.' },
    { seq: 4, type: 'tool.start', call_id: 'first', name: 'write_file' },
    { seq: 5, type: 'approval.requested', approval: { id: 'first-auth', call_id: 'first', name: 'write_file' } },
    { seq: 6, type: 'approval.settled', approval_id: 'first-auth', decision: 'cancelled' },
    { seq: 8, type: 'tool.end', call_id: 'first', name: 'write_file', result: { text: cancelled, is_error: true, status: 'cancelled' } },
    { seq: 9, type: 'notice', message: cancelled },
  ]

  const items = timeline(history, null, run)
  assert.deepEqual(items.map(item => item.type), ['user', 'thinking', 'reasoning', 'assistant', 'tool', 'tool', 'assistant'])
  assert.equal(items[1].elapsedMs, 2500)
  assert.deepEqual(items.filter(item => item.type === 'tool').map(item => [item.callId, item.result.status]), [
    ['first', 'cancelled'], ['second', 'cancelled'],
  ])
  assert.equal(items[4].approval.id, 'first-auth')
  assert.equal(items[6].text, cancelled)

  const mismatchedHistory = structuredClone(history)
  mismatchedHistory[2].tool_results[1].content = 'Other error'
  assert.equal(timeline(mismatchedHistory, null, run).some(item => item.type === 'reasoning'), false)
})

test('a failed retained run restores reasoning only with a confirmed archived tool batch', async () => {
  const { timeline } = await import('../src/timeline.ts')
  const marker = '（请求出错，本轮已中断。）'
  const history = [
    { role: 'user', content: 'check file', tool_calls: [], tool_results: [] },
    { role: 'assistant', content: '', tool_calls: [{ id: 'read', name: 'read_file', input: '{}' }], tool_results: [] },
    { role: 'tool', content: '', tool_calls: [], tool_results: [{ tool_call_id: 'read', content: 'file', is_error: false }] },
    { role: 'assistant', content: marker, tool_calls: [], tool_results: [] },
  ]
  const run = { ...running(), status: 'finished', outcome: 'error', saved: true, message: 'Provider disconnected', elapsed_ms: 2500 }
  run.timeline = [
    { seq: 1, type: 'user.message', text: 'check file' },
    { seq: 2, type: 'reasoning.delta', text: 'Start with a read' },
    { seq: 3, type: 'tool.start', call_id: 'read', name: 'read_file' },
    { seq: 4, type: 'tool.end', call_id: 'read', result: { text: 'file', is_error: false } },
    { seq: 5, type: 'reasoning.delta', text: 'Still working' },
  ]
  const items = timeline(history, null, run)
  assert.deepEqual(items.map(item => item.type), ['user', 'thinking', 'reasoning', 'tool', 'reasoning', 'assistant'])
  assert.equal(items[4].status, 'interrupted')
  assert.equal(items[5].text, marker)
  const oldHistory = history.filter(message => !message.tool_calls.length && !message.tool_results.length)
  const failedWithoutTools = { ...run, timeline: run.timeline.filter(event => !event.type.startsWith('tool.')) }
  assert.deepEqual(timeline(oldHistory, null, failedWithoutTools).map(item => item.type), ['user', 'assistant'])
})
