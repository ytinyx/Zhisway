const assert = require('node:assert/strict')
const { test } = require('node:test')

function running() {
  return { id: 'current', last_seq: 0, status: 'running', pending: [], timeline: [], changes: [] }
}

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
