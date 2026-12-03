const assert = require('node:assert/strict')
const { test } = require('node:test')

const model = () => import('../src/paneWidths.ts')

test('desktop panes retain their existing defaults before a drag', async () => {
  const { resolvePaneWidths } = await model()
  const layout = resolvePaneWidths({ viewport: 1360, sidebarVisible: true, reviewVisible: true })
  assert.equal(layout.narrow, false)
  assert.equal(layout.overlay, false)
  assert.equal(layout.sidebar.width, 220)
  assert.equal(layout.review.width, 598.4)
  assert.equal(layout.sidebar.defaultWidth, 220)
  assert.equal(layout.review.defaultWidth, 598.4)
})

test('both splitters can change size without shrinking the opposite pane or the chat below its floor', async () => {
  const { resolvePaneWidths } = await model()
  const initial = { viewport: 1280, sidebarVisible: true, reviewVisible: true, sidebarWidth: 230, reviewWidth: 550 }
  const first = resolvePaneWidths(initial)
  assert.equal(first.sidebar.max, 380)
  assert.equal(first.review.max, 700)
  const draggedLeft = resolvePaneWidths({ ...initial, sidebarWidth: first.sidebar.max })
  assert.equal(draggedLeft.sidebar.width, 380)
  assert.equal(draggedLeft.review.width, 550)
  const draggedRight = resolvePaneWidths({ ...initial, reviewWidth: first.review.max })
  assert.equal(draggedRight.review.width, 700)
  assert.equal(draggedRight.sidebar.width, 230)
  assert.equal(initial.viewport - draggedRight.sidebar.width - draggedRight.review.width, 350)
})

test('oversized saved widths are reconciled on a smaller docked window', async () => {
  const { resolvePaneWidths } = await model()
  const layout = resolvePaneWidths({
    viewport: 1060, sidebarVisible: true, reviewVisible: true, sidebarWidth: 500, reviewWidth: 800,
  })
  assert.equal(layout.overlay, false)
  assert.equal(layout.sidebar.width, 380)
  assert.equal(layout.review.width, 330)
  assert.equal(layout.sidebar.max, 380)
  assert.equal(layout.review.max, 330)
})

test('drawer and review overlay limits are independent of the opposite panel width', async () => {
  const { resolvePaneWidths } = await model()
  const narrow = resolvePaneWidths({ viewport: 700, sidebarVisible: true, reviewVisible: true })
  assert.equal(narrow.narrow, true)
  assert.equal(narrow.overlay, true)
  assert.equal(narrow.review.width, 520)
  const outside = resolvePaneWidths({
    viewport: 700, sidebarVisible: true, reviewVisible: true, sidebarWidth: 900, reviewWidth: 900,
  })
  assert.equal(outside.sidebar.width, 520)
  assert.equal(outside.review.width, 616)
  const minimum = resolvePaneWidths({ viewport: 200, sidebarVisible: true, reviewVisible: true, sidebarWidth: 900 })
  assert.equal(minimum.sidebar.width, 176)
  assert.equal(minimum.review.min, 176)
  assert.equal(minimum.review.width, 176)
})

test('hidden panes reserve no width, and invalid saved values use defaults', async () => {
  const { resolvePaneWidths } = await model()
  const hidden = resolvePaneWidths({ viewport: 1100, sidebarVisible: false, reviewVisible: true, sidebarWidth: 500, reviewWidth: 900 })
  assert.equal(hidden.review.width, 750)
  const invalid = resolvePaneWidths({ viewport: 1280, sidebarVisible: true, reviewVisible: false, sidebarWidth: NaN, reviewWidth: Infinity })
  assert.equal(invalid.sidebar.width, 220)
  assert.equal(invalid.review.width, 563.2)
})
