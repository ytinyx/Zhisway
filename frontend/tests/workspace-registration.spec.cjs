const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const Module = require('node:module')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { pathToFileURL } = require('node:url')
const { runInThisContext } = require('node:vm')

async function host(t) {
  const data = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-registration-'))
  t.after(() => fs.rm(data, { recursive: true, force: true }))
  const first = path.join(data, 'first')
  const alias = path.join(data, 'alias')
  const second = path.join(data, 'second')
  const secondAlias = path.join(data, 'second-alias')
  const third = path.join(data, 'third')
  await Promise.all([first, alias, second, secondAlias, third].map(folder => fs.mkdir(folder)))
  const settings = path.join(data, 'workspaces.json')
  const initial = [{ path: first, root: first }, { path: alias, root: first }, { path: second, root: second }]
  await fs.writeFile(settings, JSON.stringify(initial))

  const runtime = { id: 'local', active: null, unsaved: false }
  const calls = []
  const controls = { failSave: false, rejectRegistration: false, canceled: false, picked: first, beforeStart: async () => {} }
  const frame = {}
  const webContents = { mainFrame: frame, setWindowOpenHandler() {}, on() {} }
  const handlers = new Map()
  const app = { requestSingleInstanceLock: () => true, whenReady: async () => {}, on() {}, getPath: () => data }
  let loaded
  const windowReady = new Promise(resolve => { loaded = resolve })
  const electron = {
    app,
    BrowserWindow: class {
      webContents = webContents
      on() {}
      async loadFile(file) {
        frame.url = pathToFileURL(file).href
        loaded()
      }
    },
    dialog: { showOpenDialog: async () => ({ canceled: controls.canceled, filePaths: controls.canceled ? [] : [controls.picked] }) },
    ipcMain: { handle: (name, callback) => handlers.set(name, callback) },
    shell: { openPath: async () => '' },
  }
  class Backend {
    async start() {}
    async request(route, body, method) {
      calls.push({ route, body, method })
      if (route === '/runtime') return { ok: true, value: { ...runtime } }
      if (route === '/workspaces' || route === '/workspaces/preview') {
        const root = [second, secondAlias].includes(body.path) ? second : body.path === third ? third : first
        if (route === '/workspaces/preview') return { ok: true, value: { path: root } }
        if (controls.rejectRegistration && body.expected_root) return { ok: false, code: 'path', message: '目录已变化。' }
        if (body.expected_root) assert.equal(body.expected_root, root)
        return { ok: true, value: { id: root === first ? 'a' : root === second ? 'b' : 'c', path: root, selected_path: body.path } }
      }
      if (route.endsWith('/runs')) {
        await controls.beforeStart()
        runtime.active = { workspace_id: 'a', session_id: 'saved', run_id: 'run' }
        return { ok: true, value: { run_id: 'run' } }
      }
      return { ok: true, value: [] }
    }
  }
  const mockedFs = { ...fs, rename: async (source, dest) => {
    if (controls.failSave) throw new Error('simulated preference write failure')
    return fs.rename(source, dest)
  } }
  const main = path.resolve(__dirname, '../electron/main.cjs')
  const source = await fs.readFile(main, 'utf8')
  const module = { exports: {} }
  runInThisContext(Module.wrap(source), { filename: main })(module.exports, name => {
    if (name === 'electron') return electron
    if (name === 'node:fs/promises') return mockedFs
    if (name === './backend.cjs') return { LocalBackend: Backend }
    return require(name)
  }, module, main, path.dirname(main))
  await windowReady
  async function send(name, ...args) {
    const handler = handlers.get('desktop:' + name)
    assert.ok(handler, `registered ${name} IPC`)
    return handler({ sender: webContents, senderFrame: frame }, ...args)
  }
  const readSettings = async () => JSON.parse(await fs.readFile(settings, 'utf8'))
  return { send, readSettings, first, alias, second, secondAlias, third, runtime, controls, calls }
}

test('removing a workspace forgets its canonical registration and keeps its folder', async t => {
  const { send, readSettings, first, second, calls, runtime } = await host(t)
  const boot = await send('bootstrap')
  assert.deepEqual(boot.value.workspaces.map(item => item.id), ['a', 'b'])
  runtime.unsaved = true
  runtime.unsaved_workspace_id = 'b'
  const removing = send('removeWorkspace', 'a')
  const reloading = send('reloadWorkspace', 'a')
  assert.deepEqual(await removing, { ok: true, value: null })
  assert.equal((await reloading).ok, false)
  assert.deepEqual(await readSettings(), [{ path: second, root: second }])
  assert.ok((await fs.stat(first)).isDirectory())
  for (const name of ['reloadWorkspace', 'openWorkspaceFolder', 'listSessions']) {
    assert.equal((await send(name, 'a')).ok, false)
  }
  assert.deepEqual((await send('bootstrap')).value.workspaces.map(item => item.id), ['b'])
  assert.equal((await send('pickWorkspace')).value.id, 'a')
  assert.equal(calls.some(item => item.method === 'DELETE'), false)
})

test('failed preference writes and ongoing work leave workspace registration intact', async t => {
  const { send, readSettings, runtime, controls } = await host(t)
  await send('bootstrap')
  const before = await readSettings()
  runtime.active = { workspace_id: 'a', session_id: 'saved', run_id: 'run' }
  assert.equal((await send('removeWorkspace', 'a')).ok, false)
  runtime.active = null
  runtime.unsaved = true
  assert.equal((await send('removeWorkspace', 'a')).ok, false)
  runtime.unsaved = false
  controls.failSave = true
  assert.equal((await send('removeWorkspace', 'a')).ok, false)
  assert.equal((await send('openWorkspaceFolder', 'a')).ok, true)
  assert.deepEqual(await readSettings(), before)
})

test('a run accepted during a removal request still protects its workspace', async t => {
  const { send, controls } = await host(t)
  await send('bootstrap')
  let entered, release
  const started = new Promise(resolve => { entered = resolve })
  const blocked = new Promise(resolve => { release = resolve })
  controls.beforeStart = async () => { entered(); await blocked }
  const run = send('startRun', 'a', 'saved', { text: 'still working', model_id: 0, request_id: 'request' })
  await started
  const removed = send('removeWorkspace', 'a')
  release()
  assert.equal((await run).ok, true)
  assert.equal((await removed).ok, false)
  assert.equal((await send('openWorkspaceFolder', 'a')).ok, true)
})

test('a side run and unsaved side changes protect their workspace independently', async t => {
  const { send, readSettings, second, runtime } = await host(t)
  await send('bootstrap')
  runtime.active = { workspace_id: 'b', session_id: 'main', run_id: 'main-run' }
  runtime.side_active = { workspace_id: 'a', session_id: 'branch', main_session_id: 'parent', run_id: 'side-run' }
  assert.equal((await send('removeWorkspace', 'a')).code, 'busy')

  runtime.side_active = null
  runtime.side_unsaved = true
  runtime.side_unsaved_workspace_id = 'a'
  assert.equal((await send('removeWorkspace', 'a')).code, 'unsaved')

  runtime.side_unsaved = false
  assert.equal((await send('removeWorkspace', 'a')).ok, true)
  assert.deepEqual(await readSettings(), [{ path: second, root: second }])
})

test('staging is read-only, native cancellation keeps an earlier choice and a new pick replaces it', async t => {
  const { send, readSettings, third, controls, calls } = await host(t)
  await send('bootstrap')
  const before = await readSettings()
  const requests = calls.length
  controls.picked = third
  const staged = await send('pickWorkspaceDirectory', 'a')
  assert.equal(staged.value.path, third)
  assert.ok(staged.value.token)
  assert.deepEqual(await readSettings(), before)
  assert.equal(calls.length, requests)
  assert.equal((await send('replaceWorkspaceDirectory', 'b', staged.value.token)).ok, false)
  controls.canceled = true
  assert.deepEqual(await send('pickWorkspaceDirectory', 'a'), { ok: true, value: null })
  assert.deepEqual(await readSettings(), before)
  const saved = await send('replaceWorkspaceDirectory', 'a', staged.value.token)
  assert.equal(saved.value.id, 'c')
  assert.equal((await send('replaceWorkspaceDirectory', 'a', staged.value.token)).ok, false)
  controls.canceled = false
  const first = (await send('pickWorkspaceDirectory', 'c')).value
  const next = (await send('pickWorkspaceDirectory', 'c')).value
  assert.notEqual(first.token, next.token)
  assert.equal((await send('replaceWorkspaceDirectory', 'c', first.token)).ok, false)
  assert.equal((await send('removeWorkspace', 'c')).ok, true)
  assert.equal((await send('pickWorkspace')).value.id, 'c')
  assert.equal((await send('replaceWorkspaceDirectory', 'c', next.token)).ok, false)
})

test('duplicate, protected, and failed directory saves preserve the registered folders', async t => {
  const { send, readSettings, secondAlias, third, runtime, controls, calls } = await host(t)
  await send('bootstrap')
  const before = await readSettings()
  controls.picked = secondAlias
  const duplicate = (await send('pickWorkspaceDirectory', 'a')).value
  assert.equal((await send('replaceWorkspaceDirectory', 'a', duplicate.token)).ok, false)
  assert.equal(calls.some(call => call.route === '/workspaces' && call.body.path === secondAlias), false)
  controls.picked = third
  const staged = (await send('pickWorkspaceDirectory', 'a')).value
  runtime.active = { workspace_id: 'a', session_id: 'saved', run_id: 'run' }
  assert.equal((await send('replaceWorkspaceDirectory', 'a', staged.token)).code, 'busy')
  runtime.active = null
  runtime.unsaved = true
  runtime.unsaved_workspace_id = 'a'
  assert.equal((await send('replaceWorkspaceDirectory', 'a', staged.token)).code, 'unsaved')
  runtime.unsaved = false
  controls.failSave = true
  assert.equal((await send('replaceWorkspaceDirectory', 'a', staged.token)).ok, false)
  assert.equal(calls.some(call => call.route === '/workspaces' && call.body.path === third), false)
  controls.failSave = false
  controls.rejectRegistration = true
  assert.equal((await send('replaceWorkspaceDirectory', 'a', staged.token)).ok, false)
  assert.deepEqual(await readSettings(), before)
  assert.equal((await send('openWorkspaceFolder', 'a')).ok, true)
  assert.equal((await send('openWorkspaceFolder', 'c')).ok, false)
})

test('directory replacement preserves recent order, accepts the same root and leaves source files', async t => {
  const { send, readSettings, first, alias, second, third, controls } = await host(t)
  await send('bootstrap')
  controls.picked = alias
  let choice = (await send('pickWorkspaceDirectory', 'a')).value
  const aliasResult = await send('replaceWorkspaceDirectory', 'a', choice.token)
  assert.equal(aliasResult.value.id, 'a')
  assert.equal(aliasResult.value.selected_path, alias)
  assert.deepEqual(await readSettings(), [{ path: alias, root: first }, { path: second, root: second }])
  assert.equal((await send('replaceWorkspaceDirectory', 'a', choice.token)).ok, false)

  controls.picked = third
  choice = (await send('pickWorkspaceDirectory', 'b')).value
  assert.equal((await send('replaceWorkspaceDirectory', 'b', choice.token)).value.id, 'c')
  assert.deepEqual(await readSettings(), [{ path: alias, root: first }, { path: third, root: third }])
  assert.equal((await send('reloadWorkspace', 'b')).ok, false)
  assert.equal((await send('openWorkspaceFolder', 'b')).ok, false)
  assert.ok((await fs.stat(second)).isDirectory())
  assert.deepEqual((await send('bootstrap')).value.workspaces.map(item => item.id), ['a', 'c'])
})
