const assert = require('node:assert/strict')
const { test } = require('node:test')

function catalog(names) {
  return {
    ok: true,
    value: {
      skills: names.map(name => ({
        name, description: `${name} description`, source: 'project', mode: 'inline',
        context: 'none', allowed_tools: [],
      })),
      issues: [],
    },
  }
}

test('skill matches use the starting slash token, with exact selection and escape scoped to the draft', async () => {
  const { effectScope, nextTick, ref, shallowRef } = await import('vue')
  const { useComposerSkills } = await import('../src/composerSkills.ts')
  const owner = effectScope()
  try {
    const draft = ref('/REV')
    const workspace = shallowRef({ workspaceId: 'a', viewKey: 'a/new', path: 'a' })
    const picker = owner.run(() => useComposerSkills(draft, workspace,
      async () => catalog(['commit', 'readme', 'review-docs', 'review'])))
    picker.focused.value = true
    await nextTick()
    await nextTick()
    assert.deepEqual(picker.options.value.map(item => item.name), ['review-docs', 'review'])
    draft.value = '/review'
    assert.equal(picker.active.value?.name, 'review')
    picker.move(1)
    assert.equal(picker.active.value?.name, 'review-docs')
    picker.dismiss()
    assert.deepEqual(picker.options.value, [])
    assert.equal(draft.value, '/review')
    draft.value = '/review-'
    assert.equal(picker.active.value?.name, 'review-docs')
    for (const text of ['/review ', '/review file.py', '/review\n', 'open /review', '/review/main.py', '\n/review']) {
      draft.value = text
      assert.deepEqual(picker.options.value, [], text)
    }
    draft.value = '/c'
    assert.deepEqual(picker.options.value.map(({ name, kind }) => [name, kind]),
      [['compact', 'command'], ['clear', 'command'], ['commit', 'skill']])
    assert.equal(picker.active.value?.name, 'compact')
    picker.move(-1)
    assert.equal(picker.active.value?.name, 'commit')
  } finally {
    owner.stop()
  }
})

test('a late catalog from the previous workspace cannot replace the visible skill choices', async () => {
  const { effectScope, nextTick, ref, shallowRef } = await import('vue')
  const { useComposerSkills } = await import('../src/composerSkills.ts')
  const owner = effectScope()
  try {
    const workspace = shallowRef({ workspaceId: 'a', viewKey: 'a/new', path: 'a' })
    const pending = new Map()
    const picker = owner.run(() => useComposerSkills(ref('/'), workspace,
      id => new Promise(resolve => pending.set(id, resolve))))
    picker.focused.value = true
    await nextTick()
    workspace.value = { workspaceId: 'b', viewKey: 'b/42', path: 'b' }
    await nextTick()
    pending.get('b')(catalog(['workspace-b']))
    await nextTick()
    assert.deepEqual(picker.options.value.map(item => item.name), ['compact', 'clear', 'status', 'resume', 'workspace-b'])
    pending.get('a')(catalog(['workspace-a']))
    await nextTick()
    assert.deepEqual(picker.options.value.map(item => item.name), ['compact', 'clear', 'status', 'resume', 'workspace-b'])
  } finally {
    owner.stop()
  }
})

test('the compact command is available while the catalog is unavailable and matches its alias', async () => {
  const { effectScope, nextTick, ref, shallowRef } = await import('vue')
  const { useComposerSkills } = await import('../src/composerSkills.ts')
  const owner = effectScope()
  try {
    const draft = ref('/')
    const workspace = shallowRef({ workspaceId: 'a', viewKey: 'a/new', path: 'a' })
    const picker = owner.run(() => useComposerSkills(draft, workspace,
      async () => ({ ok: false, message: '目录不可用' })))
    picker.focused.value = true
    assert.equal(picker.active.value?.name, 'compact')
    await nextTick()
    await nextTick()
    draft.value = '/c'
    assert.equal(picker.active.value?.name, 'compact')
    draft.value = '/compact '
    assert.deepEqual(picker.options.value, [])
  } finally {
    owner.stop()
  }
})

test('the status alias selects the built-in and reserved names do not duplicate menu options', async () => {
  const { effectScope, nextTick, ref, shallowRef } = await import('vue')
  const { useComposerSkills } = await import('../src/composerSkills.ts')
  const owner = effectScope()
  try {
    const draft = ref('/')
    const workspace = shallowRef({ workspaceId: 'a', viewKey: 'a/new', path: 'a' })
    const picker = owner.run(() => useComposerSkills(draft, workspace,
      async () => catalog(['clear', 'status', 'resume', 's', 'status-report'])))
    picker.focused.value = true
    await nextTick()
    await nextTick()

    draft.value = '/S'
    assert.deepEqual(picker.options.value.map(({ name, kind }) => [name, kind]),
      [['status', 'command'], ['status-report', 'skill']])
    assert.equal(picker.active.value?.name, 'status')
    draft.value = '/re'
    assert.deepEqual(picker.options.value.map(item => item.name), ['resume'])
  } finally {
    owner.stop()
  }
})

test('composer command parsing keeps parameters distinguishable from path and prefix lookalikes', async () => {
  const { parseComposerCommand } = await import('../src/composerSkills.ts')
  for (const [text, name, hasArguments] of [
    [' /CLEAR \n', 'clear', false], ['/STATUS', 'status', false], ['/s', 'status', false],
    ['/resume', 'resume', false], ['/c ', 'compact', false], ['/c file', 'compact', true],
    ['/clear all', 'clear', true], ['/resume\nold title', 'resume', true], ['/s report', 'status', true],
  ]) {
    assert.deepEqual(parseComposerCommand(text), { name, hasArguments }, text)
  }
  for (const text of ['//status', '/stat', '/resume-log', '/clear/readme.md', '/status.txt', 'check /status']) {
    assert.equal(parseComposerCommand(text), undefined, text)
  }
})
