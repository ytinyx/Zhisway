const assert = require('node:assert/strict')
const { test } = require('node:test')

test('line diff keeps shared context and groups replacements next to one another', async () => {
  const { buildFileDiff } = await import('../src/fileDiff.ts')
  const diff = buildFileDiff('标题\n旧设置\n间隔\n旧说明\n结尾\n', '标题\n新设置\n间隔\n新说明\n结尾\n')

  assert.equal(diff.added, 2)
  assert.equal(diff.removed, 2)
  assert.equal(diff.alignmentLimited, false)
  assert.deepEqual(diff.rows.map(row => [row.kind, row.oldLine, row.newLine, row.text, row.startsChange]), [
    ['context', 1, 1, '标题', false],
    ['remove', 2, null, '旧设置', true],
    ['add', null, 2, '新设置', false],
    ['context', 3, 3, '间隔', false],
    ['remove', 4, null, '旧说明', true],
    ['add', null, 4, '新说明', false],
    ['context', 5, 5, '结尾', false],
  ])
})

test('line diff preserves physical blank lines and changes to the final line ending', async () => {
  const { buildFileDiff } = await import('../src/fileDiff.ts')
  const created = buildFileDiff(null, '配置\r\n\r\n')
  assert.equal(created.added, 2)
  assert.deepEqual(created.rows.map(row => [row.text, row.ending]), [['配置', '\r\n'], ['', '\r\n']])

  const ending = buildFileDiff('配置\n', '配置')
  assert.deepEqual(ending.rows.map(row => [row.kind, row.text, row.ending]), [
    ['remove', '配置', '\n'], ['add', '配置', ''],
  ])
  assert.deepEqual(buildFileDiff('', '').rows, [])
})

test('oversized comparisons retain both full versions and identify limited alignment', async () => {
  const { buildFileDiff } = await import('../src/fileDiff.ts')
  const old = ['开头', ...Array.from({ length: 2100 }, (_, i) => `旧行 ${i}`), '结尾']
  const next = ['开头', ...Array.from({ length: 2200 }, (_, i) => `新行 ${i}`), '结尾']
  const diff = buildFileDiff(old.join('\n'), next.join('\n'))

  assert.equal(diff.alignmentLimited, true)
  assert.deepEqual(diff.rows.filter(row => row.oldLine !== null).map(row => row.text), old)
  assert.deepEqual(diff.rows.filter(row => row.newLine !== null).map(row => row.text), next)
  assert.equal(diff.rows[0].kind, 'context')
  assert.equal(diff.rows.at(-1).kind, 'context')
})
