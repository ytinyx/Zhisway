const assert = require('node:assert/strict')
const { test } = require('node:test')

function changed(path, key = path) {
  return { key, path, call_id: key, kind: 'modified', added: 2, removed: 1, steps: 1, rows: [], preview: 'ready', truncated: false }
}

test('groups by the full parent even when writes are interleaved', async () => {
  const { groupChanges } = await import('../src/changeDirectories.ts')
  const readme = changed('README.md')
  const guide = changed('docs/guide.md')
  const theme = changed('assets/theme/default.css')
  const logging = changed('src/log10.py')
  const backup = changed('docs/backup.md')
  const license = changed('LICENSE')
  const logger = changed('src/log2.py')
  const icon = changed('assets/icons/check.svg')

  const result = groupChanges([readme, guide, theme, logging, backup, license, logger, icon])
  assert.deepEqual(result.rootFiles.map(row => [row.name, row.parent]), [['LICENSE', ''], ['README.md', '']])
  assert.deepEqual(result.folders.map(folder => [folder.path, folder.files.map(row => row.name)]), [
    ['docs', ['backup.md', 'guide.md']],
    ['src', ['log2.py', 'log10.py']],
  ])
  assert.deepEqual(result.singleFiles.map(row => [row.name, row.parent]), [
    ['check.svg', 'assets/icons'],
    ['default.css', 'assets/theme'],
  ])
  assert.equal(result.folders[0].files[1].file, guide)
  assert.equal(result.singleFiles[1].file, theme)
})

test('normalizes separators while preserving distinct displayed paths and identities', async () => {
  const { groupChanges } = await import('../src/changeDirectories.ts')
  const input = [
    changed('docs\\[redacted].md', 'b'),
    changed('Docs/中文 空格.md', 'c'),
    changed('docs/[redacted].md', 'a'),
  ]
  const forward = groupChanges(input)
  assert.deepEqual(groupChanges([...input].reverse()), forward)
  assert.deepEqual(forward.folders.map(folder => [folder.path, folder.files.map(row => [row.name, row.file.key])]), [
    ['docs', [['[redacted].md', 'a'], ['[redacted].md', 'b']]],
  ])
  assert.deepEqual(forward.singleFiles.map(row => [row.parent, row.name]), [['Docs', '中文 空格.md']])
})

test('a selected file uses the same breadcrumb as its directory row', async () => {
  const { describeChange, groupChanges } = await import('../src/changeDirectories.ts')
  const file = changed('assets\\主题\\样式.css')
  assert.deepEqual(describeChange(file), { file, parent: 'assets/主题', name: '样式.css' })
  assert.deepEqual(groupChanges([file]).singleFiles, [describeChange(file)])
})
