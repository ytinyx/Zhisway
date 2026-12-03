const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron')
const { randomUUID } = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { LocalBackend } = require('./backend.cjs')

const root = path.resolve(__dirname, '../..')
const page = path.join(__dirname, '../dist/index.html')
const pageUrl = pathToFileURL(page).href
const selectedPaths = new Map()
let window, backend, stream, quitting, closing
let recent = []
let workspaceQueue = Promise.resolve()

function frameAllowed(event) {
  return window && event.sender === window.webContents
    && event.senderFrame === window.webContents.mainFrame
    && event.senderFrame.url === pageUrl
}

function handle(name, operation) {
  ipcMain.handle('desktop:' + name, async (event, ...args) => {
    if (!frameAllowed(event)) return { ok: false, message: '此页面无权调用桌面宿主。' }
    try {
      return await operation(...args)
    } catch {
      return { ok: false, message: '本机服务操作失败，请检查连接或重试。' }
    }
  })
}

const identifier = value => {
  if (typeof value !== 'string' || !/^[\w-]{1,128}$/.test(value)) throw Error('Invalid identifier')
  return value
}
const ws = value => {
  const id = identifier(value)
  if (!selectedPaths.has(id)) throw Error('Workspace is not registered')
  return '/workspaces/' + id
}
const session = (wid, sid) => ws(wid) + '/sessions/' + identifier(sid)
const run = (wid, sid, rid) => session(wid, sid) + '/runs/' + identifier(rid)

function publish(value) {
  if (window && !window.isDestroyed() && window.webContents.getURL() === pageUrl)
    window.webContents.send('desktop:event', value)
}

function workspaceOperation(operation) {
  const result = workspaceQueue.then(operation)
  workspaceQueue = result.catch(() => {})
  return result
}

function matchesWorkspace(item, id, selection) {
  if (typeof item.root !== 'string' || !item.root) return item.path === selection.path || item.id === id
  return item.root === selection.root || (process.platform === 'win32' && item.root.toLowerCase() === selection.root.toLowerCase())
}

async function writeRecent(entries) {
  const file = path.join(app.getPath('userData'), 'workspaces.json')
  const scratch = file + '.' + randomUUID() + '.tmp'
  try {
    await fs.writeFile(scratch, JSON.stringify(entries), { flag: 'wx' })
    await fs.rename(scratch, file)
  } finally {
    await fs.unlink(scratch).catch(() => {})
  }
}

async function register(directory) {
  const result = await backend.request('/workspaces', { path: directory })
  if (result.ok) {
    const { id, path: root } = result.value
    const selection = { path: directory, root }
    selectedPaths.set(id, selection)
    recent = [selection, ...recent.filter(item => !matchesWorkspace(item, id, selection))].slice(0, 20)
    await writeRecent(recent).catch(() => {})
  }
  return result
}

async function removeWorkspace(value) {
  const id = identifier(value)
  const selection = selectedPaths.get(id)
  if (!selection) return { ok: false, code: 'workspace', message: '工作区未登记。' }

  const runtime = await backend.request('/runtime')
  if (!runtime.ok) return runtime
  if (runtime.value.active?.workspace_id === id) {
    return { ok: false, code: 'busy', message: '该工作区仍有回合正在运行。' }
  }
  const unsavedOwner = runtime.value.unsaved_workspace_id
  if (runtime.value.unsaved && (!unsavedOwner || unsavedOwner === id)) {
    return { ok: false, code: 'unsaved', message: '有未保存的会话内容。' }
  }

  const remaining = recent.filter(item => !matchesWorkspace(item, id, selection))
  try {
    await writeRecent(remaining)
  } catch {
    return { ok: false, code: 'workspace_preferences', message: '无法保存工作区列表，请重试。' }
  }
  recent = remaining
  selectedPaths.delete(id)
  return { ok: true, value: null }
}

function unsubscribe() {
  stream?.abort()
  stream = null
  return { ok: true, value: null }
}

async function forward(route, cursor, signal, subscription) {
  const response = await backend.fetch(route + '/events', {
    signal, headers: { 'Last-Event-ID': String(cursor) },
  })
  if (!response.ok) {
    publish({ subscription, reset: true, expired: response.status === 410 })
    return
  }
  const decoder = new TextDecoder()
  let buffer = ''
  let finished = false
  for await (const chunk of response.body) {
    if (signal.aborted) return
    buffer += decoder.decode(chunk, { stream: true })
    let boundary
    while ((boundary = buffer.indexOf('\n\n')) !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      if (block.startsWith('event: reset')) {
        publish({ subscription, reset: true })
        return
      }
      const data = block.split('\n').find(line => line.startsWith('data: '))
      if (!data) continue
      const event = JSON.parse(data.slice(6))
      finished ||= event.type === 'run.finished'
      publish({ subscription, event })
    }
  }
  if (!signal.aborted && !finished) publish({ subscription, disconnected: true })
}

function handlers() {
  handle('bootstrap', () => workspaceOperation(async () => {
    try { await backend.start() } catch (error) { return { ok: false, message: error.message } }
    const workspaces = new Map()
    for (const item of [...recent].reverse()) {
      const registered = await register(item.path)
      if (registered.ok) {
        workspaces.delete(registered.value.id)
        workspaces.set(registered.value.id, registered.value)
      }
    }
    const runtime = await backend.request('/runtime')
    return runtime.ok ? { ok: true, value: { workspaces: [...workspaces.values()].reverse(), runtime: runtime.value } } : runtime
  }))
  handle('pickWorkspace', async () => {
    const picked = await dialog.showOpenDialog(window, { title: '打开工作区', properties: ['openDirectory'] })
    return picked.canceled ? { ok: true, value: null } : workspaceOperation(() => register(picked.filePaths[0]))
  })
  handle('reloadWorkspace', id => workspaceOperation(() => {
    const selection = selectedPaths.get(identifier(id))
    return selection ? register(selection.path) : { ok: false, message: '工作区未登记。' }
  }))
  handle('removeWorkspace', id => workspaceOperation(() => removeWorkspace(id)))
  handle('openWorkspaceFolder', async id => {
    const selection = selectedPaths.get(identifier(id))
    if (!selection) return { ok: false, message: '工作区未登记。' }
    const directory = selection.path
    const entry = await fs.stat(directory).catch(() => null)
    if (!entry?.isDirectory()) return { ok: false, message: '工作区文件夹不可用。' }
    const failure = await shell.openPath(directory)
    return failure ? { ok: false, message: '无法打开工作区文件夹。' } : { ok: true, value: null }
  })
  handle('listSessions', (wid, archived = false) => {
    if (typeof archived !== 'boolean') throw Error('Invalid archive filter')
    return backend.request(ws(wid) + '/sessions' + (archived ? '?archived=true' : ''))
  })
  handle('createSession', (wid, requestId) =>
    backend.request(ws(wid) + '/sessions', { request_id: identifier(requestId) }))
  handle('getSession', (wid, sid) => backend.request(session(wid, sid)))
  handle('renameSession', (wid, sid, title) => {
    if (typeof title !== 'string') throw Error('Invalid title')
    return backend.request(session(wid, sid), { title }, 'PATCH')
  })
  handle('setSessionArchived', (wid, sid, archived) => {
    if (typeof archived !== 'boolean') throw Error('Invalid archive state')
    return backend.request(session(wid, sid), { archived }, 'PATCH')
  })
  handle('deleteSession', (wid, sid) => backend.request(session(wid, sid), undefined, 'DELETE'))
  handle('startRun', (wid, sid, data) => workspaceOperation(() => {
    if (typeof data?.text !== 'string' || !Number.isInteger(data.model_id)) throw Error('Invalid input')
    return backend.request(session(wid, sid) + '/runs', {
      request_id: identifier(data.request_id), model_id: data.model_id,
      text: data.text, use_original: data.use_original === true, discard_unsaved: data.discard_unsaved === true,
    })
  }))
  handle('getRun', (wid, sid, rid) => backend.request(run(wid, sid, rid)))
  handle('subscribe', (wid, sid, rid, cursor, subscription) => {
    identifier(subscription)
    if (!Number.isSafeInteger(cursor) || cursor < 0) throw Error('Invalid cursor')
    const route = run(wid, sid, rid)
    unsubscribe()
    const controller = new AbortController()
    stream = controller
    forward(route, cursor, controller.signal, subscription).catch(() => {
      if (!controller.signal.aborted) publish({ subscription, disconnected: true })
    })
    return { ok: true, value: null }
  })
  handle('unsubscribe', unsubscribe)
  handle('approve', (wid, sid, rid, aid, decision) => {
    if (!['allow', 'deny', 'always'].includes(decision)) throw Error('Invalid decision')
    return backend.request(run(wid, sid, rid) + '/approvals/' + identifier(aid), { decision })
  })
  handle('stop', (wid, sid, rid) => backend.request(run(wid, sid, rid) + '/stop', {}))
  handle('runtime', () => backend.request('/runtime'))
}

async function createWindow() {
  let width = 1360, height = 820
  try {
    const data = JSON.parse(await fs.readFile(path.join(app.getPath('userData'), 'window.json'), 'utf8'))
    if (Number.isInteger(data.width) && Number.isInteger(data.height)) {
      width = Math.min(3840, Math.max(650, data.width))
      height = Math.min(2160, Math.max(500, data.height))
    }
  } catch { /* First launch. */ }
  window = new BrowserWindow({
    width, height, minWidth: 650, minHeight: 500, backgroundColor: '#1a1a1a',
    autoHideMenuBar: true, title: '知隧',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'), nodeIntegration: false,
      contextIsolation: true, sandbox: true, webviewTag: false,
    },
  })
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  window.webContents.on('will-navigate', (event, url) => { if (url !== pageUrl) event.preventDefault() })
  window.webContents.on('will-attach-webview', event => event.preventDefault())
  window.on('close', event => {
    if (quitting) return
    event.preventDefault()
    if (!closing) {
      closing = exitWindow().finally(() => { closing = null })
    }
  })
  await window.loadFile(page)
}

async function exitWindow() {
  let runtime
  try { runtime = (await backend.request('/runtime')).value } catch { /* service already gone */ }
  if (runtime?.active || runtime?.unsaved) {
    const choice = await dialog.showMessageBox(window, {
      type: 'warning', title: '退出知隧',
      message: runtime.unsaved ? '本次还有未保存的会话内容。' : '当前回合仍在运行。',
      buttons: ['返回', runtime.active ? '停止并退出' : '放弃未保存部分并退出'],
      defaultId: 0, cancelId: 0,
    })
    if (choice.response !== 1) return
  }
  unsubscribe()
  await backend.close()
  const { width, height } = window.getBounds()
  await fs.writeFile(path.join(app.getPath('userData'), 'window.json'), JSON.stringify({ width, height })).catch(() => {})
  quitting = true
  app.quit()
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!window || window.isDestroyed()) return
    if (window.isMinimized()) window.restore()
    window.show()
    window.focus()
  })
  app.whenReady().then(async () => {
    try {
      const data = JSON.parse(await fs.readFile(path.join(app.getPath('userData'), 'workspaces.json'), 'utf8'))
      if (Array.isArray(data)) recent = data.filter(item => typeof item?.path === 'string' && path.isAbsolute(item.path))
    } catch { /* First launch. */ }
    backend = new LocalBackend(root, () => {
      selectedPaths.clear()
      unsubscribe()
      publish({ backendLost: true })
    })
    handlers()
    await createWindow()
  }).catch(() => app.exit(1))
}
