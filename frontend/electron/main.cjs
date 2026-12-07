const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron')
const { randomUUID } = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { LocalBackend } = require('./backend.cjs')

const root = path.resolve(__dirname, '../..')
const page = path.join(__dirname, '../dist/index.html')
const pageUrl = pathToFileURL(page).href
const skillPackageLimit = 8 * 1024 * 1024
const selectedPaths = new Map()
let window, backend, stream, quitting, closing
let recent = []
let workspaceQueue = Promise.resolve()
let directoryChoice, directoryPickerRevision = 0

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

async function previewSkill(wid) {
  const route = ws(wid) + '/skill-settings/preview'
  const picked = await dialog.showOpenDialog(window, {
    title: '导入 Skill', properties: ['openFile'],
    filters: [{ name: 'Skill 清单或压缩包', extensions: ['md', 'zip'] }],
  })
  if (picked.canceled) return { ok: true, value: null }
  const filename = picked.filePaths[0]
  const file = await fs.open(filename, 'r')
  let data
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size < 1 || info.size > skillPackageLimit)
      return { ok: false, message: '请选择小于或等于 8 MB 的 Skill 文件。' }
    const buffer = Buffer.alloc(info.size + 1)
    let size = 0
    while (size < buffer.length) {
      const { bytesRead } = await file.read(buffer, size, buffer.length - size, size)
      if (!bytesRead) break
      size += bytesRead
    }
    if (size !== info.size) return { ok: false, message: 'Skill 文件已变化，请重新选择。' }
    data = buffer.subarray(0, size).toString('base64')
  } finally {
    await file.close()
  }
  return backend.request(route, { filename: path.basename(filename), data })
}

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
    const previous = selectedPaths.get(id)
    if (!previous || previous.path !== directory || previous.root !== root) {
      selectedPaths.set(id, selection)
      if (directoryChoice?.id === id) directoryChoice = null
    }
    recent = [selection, ...recent.filter(item => !matchesWorkspace(item, id, selection))].slice(0, 20)
    await writeRecent(recent).catch(() => {})
  }
  return result
}

async function workspaceIdle(id) {
  const runtime = await backend.request('/runtime')
  if (!runtime.ok) return runtime
  const { active, side_active, unsaved, unsaved_workspace_id, side_unsaved, side_unsaved_workspace_id } = runtime.value
  if (active?.workspace_id === id || side_active?.workspace_id === id) {
    return { ok: false, code: 'busy', message: '该工作区仍有回合正在运行。' }
  }
  if ((unsaved && (!unsaved_workspace_id || unsaved_workspace_id === id)) ||
      (side_unsaved && (!side_unsaved_workspace_id || side_unsaved_workspace_id === id))) {
    return { ok: false, code: 'unsaved', message: '有未保存的会话内容。' }
  }
  return { ok: true, value: null }
}

async function removeWorkspace(value) {
  const id = identifier(value)
  const selection = selectedPaths.get(id)
  if (!selection) return { ok: false, code: 'workspace', message: '工作区未登记。' }
  const idle = await workspaceIdle(id)
  if (!idle.ok) return idle

  const remaining = recent.filter(item => !matchesWorkspace(item, id, selection))
  try {
    await writeRecent(remaining)
  } catch {
    return { ok: false, code: 'workspace_preferences', message: '无法保存工作区列表，请重试。' }
  }
  recent = remaining
  selectedPaths.delete(id)
  if (directoryChoice?.id === id) directoryChoice = null
  return { ok: true, value: null }
}

async function pickWorkspaceDirectory(value) {
  const id = identifier(value)
  const original = selectedPaths.get(id)
  if (!original) return { ok: false, code: 'workspace', message: '工作区未登记。' }
  const revision = ++directoryPickerRevision
  const picked = await dialog.showOpenDialog(window, {
    title: '更换工作区目录', defaultPath: original.path, properties: ['openDirectory'],
  })
  if (picked.canceled) return { ok: true, value: null }
  return workspaceOperation(() => {
    if (revision !== directoryPickerRevision || selectedPaths.get(id) !== original) {
      return { ok: false, code: 'directory_choice', message: '工作区已变化，请重新选择目录。' }
    }
    const [directory] = picked.filePaths
    if (typeof directory !== 'string' || !path.isAbsolute(directory)) {
      return { ok: false, code: 'directory_choice', message: '请选择有效的本机目录。' }
    }
    const token = randomUUID()
    directoryChoice = { id, original, path: directory, token }
    return { ok: true, value: { path: directory, token } }
  })
}

async function replaceWorkspaceDirectory(value, choiceToken) {
  const id = identifier(value)
  const token = identifier(choiceToken)
  const choice = directoryChoice
  const original = selectedPaths.get(id)
  if (!choice || choice.id !== id || choice.token !== token || !original || choice.original !== original) {
    return { ok: false, code: 'directory_choice', message: '请重新选择工作区目录。' }
  }
  const idle = await workspaceIdle(id)
  if (!idle.ok) return idle
  const preview = await backend.request('/workspaces/preview', { path: choice.path })
  if (!preview.ok) return preview
  const replacement = { path: choice.path, root: preview.value.path }
  const isOriginal = entry => matchesWorkspace(entry, id, original)
  const duplicate = [...selectedPaths].some(([otherId, selection]) => (
    otherId !== id && matchesWorkspace(selection, otherId, replacement)
  )) || recent.some(entry => !isOriginal(entry) && matchesWorkspace(entry, id, replacement))
  if (duplicate) return { ok: false, code: 'duplicate_workspace', message: '该目录已登记为另一个工作区。' }

  const index = recent.findIndex(isOriginal)
  const updated = recent.filter(entry => !isOriginal(entry))
  updated.splice(Math.max(index, 0), 0, replacement)
  if (updated.length > 20) updated.pop()
  try {
    await writeRecent(updated)
  } catch {
    return { ok: false, code: 'workspace_preferences', message: '无法保存工作区列表，请重试。' }
  }

  let registered
  try {
    registered = await backend.request('/workspaces', { path: replacement.path, expected_root: replacement.root })
  } catch {
    registered = { ok: false, message: '无法连接本机服务，请重试。' }
  }
  if (!registered.ok) {
    try {
      await writeRecent(recent)
    } catch {
      return { ok: false, code: 'workspace_preferences', message: '无法恢复原工作区列表，请重试。' }
    }
    return registered
  }

  recent = updated
  selectedPaths.delete(id)
  selectedPaths.set(registered.value.id, replacement)
  directoryChoice = null
  return registered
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
  handle('listModelProviders', () => backend.request('/model-providers'))
  handle('discoverProviderModels', input => backend.request('/model-providers/discover', input))
  handle('addModelProvider', input => workspaceOperation(() => backend.request('/model-providers', input)))
  handle('updateModelProvider', (id, input) => workspaceOperation(() =>
    backend.request('/model-providers/' + identifier(id), input, 'PATCH')))
  handle('removeModelProvider', id => workspaceOperation(() =>
    backend.request('/model-providers/' + identifier(id), undefined, 'DELETE')))
  handle('setDefaultModel', (providerId, model) => workspaceOperation(() =>
    backend.request('/model-providers/default', { provider_id: identifier(providerId), model }, 'PUT')))
  handle('listToolSettings', () => backend.request('/tool-settings'))
  handle('setToolEnabled', (name, enabled) =>
    backend.request('/tool-settings/' + identifier(name), { enabled }, 'PUT'))
  handle('listMcpSettings', wid => backend.request(ws(wid) + '/mcp-settings'))
  handle('addMcpServer', (wid, input) => backend.request(ws(wid) + '/mcp-settings', input))
  handle('setMcpEnabled', (wid, name, enabled, revision) =>
    backend.request(ws(wid) + '/mcp-settings/' + identifier(name), { enabled, revision }, 'PUT'))
  handle('listSkillSettings', wid => backend.request(ws(wid) + '/skill-settings'))
  handle('listSubagents', wid => backend.request(ws(wid) + '/subagents'))
  handle('getTeam', (wid, sid) => backend.request(session(wid, sid) + '/team'))
  handle('teamAction', (wid, sid, action) =>
    backend.request(session(wid, sid) + '/team', action))
  handle('wakeTeam', (wid, sid, selection) =>
    backend.request(session(wid, sid) + '/team/wake', selection))
  handle('previewSkill', previewSkill)
  handle('installSkill', (wid, id) =>
    backend.request(ws(wid) + '/skill-settings/preview/' + identifier(id), undefined, 'POST'))
  handle('discardSkillPreview', (wid, id) =>
    backend.request(ws(wid) + '/skill-settings/preview/' + identifier(id), undefined, 'DELETE'))
  handle('getWorkspace', id => backend.request(ws(id)))
  handle('listRuntimeLogs', wid => backend.request(ws(wid) + '/runtime-logs'))
  handle('listRunTraces', (wid, sessionId, offset = 0) => {
    if (!Number.isSafeInteger(offset) || offset < 0) throw Error('Invalid trace offset')
    const query = new URLSearchParams({ offset: String(offset) })
    if (sessionId !== undefined) query.set('session_id', identifier(sessionId))
    return backend.request(ws(wid) + '/run-traces?' + query)
  })
  handle('getRunTrace', (wid, runId) => backend.request(ws(wid) + '/run-traces/' + identifier(runId)))
  handle('listWorkspaceFiles', (wid, directory = '') => {
    if (typeof directory !== 'string') throw Error('Invalid directory')
    return backend.request(ws(wid) + '/files?' + new URLSearchParams({ directory }))
  })
  handle('pickWorkspaceDirectory', pickWorkspaceDirectory)
  handle('replaceWorkspaceDirectory', (id, token) => workspaceOperation(() => replaceWorkspaceDirectory(id, token)))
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
  handle('listSideChats', (wid, sid) => backend.request(session(wid, sid) + '/side-chats'))
  handle('createSideChat', (wid, sid, data) => workspaceOperation(() => {
    if (!Number.isInteger(data?.model_id)) throw Error('Invalid branch input')
    return backend.request(session(wid, sid) + '/side-chats', {
      request_id: identifier(data.request_id), model_id: data.model_id, model_key: data.model_key,
      title: data.title,
    })
  }))
  handle('listFileCheckpoints', (wid, sid) => backend.request(session(wid, sid) + '/checkpoints'))
  handle('previewFileRewind', (wid, sid, checkpointId, mode) =>
    backend.request(session(wid, sid) + '/file-rewind/preview', { checkpoint_id: identifier(checkpointId), mode }))
  handle('applyFileRewind', (wid, sid, previewId, mode) => workspaceOperation(() =>
    backend.request(session(wid, sid) + '/file-rewind', { preview_id: identifier(previewId), mode })))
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
      model_key: data.model_key, reasoning_effort: data.reasoning_effort, mode: data.mode,
      subagent_type: data.subagent_type,
      fork_context: data.fork_context === true,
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
  let width = 1100, height = 780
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
    icon: path.join(__dirname, 'assets', 'zhisway-silver-v1.ico'),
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
  const running = runtime?.active || runtime?.side_active
  const unsaved = runtime?.unsaved || runtime?.side_unsaved
  if (running || unsaved) {
    const choice = await dialog.showMessageBox(window, {
      type: 'warning', title: '退出知隧',
      message: unsaved ? '本次还有未保存的会话内容。' : '当前回合仍在运行。',
      buttons: ['返回', running ? '停止并退出' : '放弃未保存部分并退出'],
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
      directoryChoice = null
      unsubscribe()
      publish({ backendLost: true })
    }, app.getPath('userData'))
    handlers()
    await createWindow()
  }).catch(() => app.exit(1))
}
