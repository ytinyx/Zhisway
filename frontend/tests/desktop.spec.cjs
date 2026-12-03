const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { execFile, spawn } = require('node:child_process')
const { promisify } = require('node:util')
const { _electron } = require('playwright')
const { modelFixture } = require('./model_fixture.cjs')

const python = path.resolve(__dirname, '../../.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const appFolder = path.resolve(__dirname, '..')
const wait = (page, value) => page.getByText(value, { exact: true }).first().waitFor()
const button = (page, name) => page.getByRole('button', { name, exact: true }).first()

async function pilot(profile) {
  const app = await _electron.launch({
    args: [appFolder, '--user-data-dir=' + profile],
    env: { ...process.env, HTTP_PROXY: '', HTTPS_PROXY: '', ALL_PROXY: '', NO_PROXY: '127.0.0.1,localhost', ELECTRON_ENABLE_LOGGING: '1' },
  })
  const page = await app.firstWindow()
  page.setDefaultTimeout(13000)
  await wait(page, '本机服务已连接')
  return { app, page }
}

async function fixtureWorkspace(root, port, models = 1) {
  await fs.mkdir(path.join(root, '.zhisway'), { recursive: true })
  await fs.writeFile(path.join(root, 'README.md'), '# 青禾工具\n\n这是测试工作区。\n')
  await fs.writeFile(path.join(root, 'other.txt'), '旁路文件')
  if (models) await fs.writeFile(path.join(root, '.zhisway/config.yaml'), 'providers:\n'
    + Array.from({ length: models }, (_, i) => `  - name: 青禾模型${i || ''}
    protocol: openai
    model: fixture-${i}
    api_key: fixture-token-secret
    base_url: http://127.0.0.1:${port}/v1
`).join(''))
}

async function pick(app, page, directory, cancel = false) {
  const pid = await app.evaluate(({ dialog }, directory) => {
    const original = dialog.__originalPicker ??= dialog.showOpenDialog
    dialog.__pickerResult = null
    dialog.showOpenDialog = async (owner, options) => {
      const result = await original(owner, { ...options, defaultPath: directory })
      dialog.__pickerResult = result
      return result
    }
    return process.pid
  }, directory)
  const selection = promisify(execFile)(python, [
    path.join(__dirname, 'native_picker.py'), String(pid), cancel ? '2' : '1',
  ], { windowsHide: true })
  await Promise.all([button(page, '打开工作区').click(), selection])
  let result
  for (let attempt = 0; attempt < 100 && !result; attempt++) {
    result = await app.evaluate(({ dialog }) => dialog.__pickerResult)
    if (!result) await new Promise(resolve => setTimeout(resolve, 40))
  }
  assert.equal(result?.canceled, cancel)
  if (!cancel) assert.equal(path.normalize(result.filePaths[0]), path.normalize(directory))
}

async function send(page, text) {
  await page.getByRole('textbox', { name: '输入消息' }).fill(text)
  await page.getByRole('textbox', { name: '输入消息' }).press('Enter')
}

async function state(page) {
  return page.evaluate(async () => {
    const boot = await window.zhisway.bootstrap()
    return boot.value
  })
}

test('Windows Electron selects, streams, audits, approves, stops, and resumes the same JSONL', {
  timeout: 110000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-s15-'))
  const profile = path.join(temp, 'profile')
  const workspace = path.join(temp, '一个', '青禾项目')
  const missingConfig = path.join(temp, '另一个', '青禾项目')
  const model = await modelFixture()
  let app, page
  try {
    await fixtureWorkspace(workspace, model.port, 2)
    await fixtureWorkspace(missingConfig, model.port, 0)
    const first = await pilot(profile)
    app = first.app
    page = first.page
    await pick(app, page, workspace, true)
    assert.equal(await page.locator('.active-heading').count(), 0)
    await pick(app, page, workspace)
    await page.getByRole('heading', { name: '知你所想 隧你所托' }).waitFor()
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1360, 820))
    if (process.env.ZHISWAY_DESKTOP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.ZHISWAY_DESKTOP_SCREENSHOTS, '新会话实机.png') })
    assert.equal(await page.locator('.workspace-sidebar').evaluate(node => node.getBoundingClientRect().width), 220)
    assert.equal(await page.locator('.hero-mark').evaluate(node => node.naturalWidth), 1254)

    const typed = page.getByRole('textbox', { name: '输入消息' })
    await button(page, '读一份文件').click()
    await page.getByRole('combobox', { name: '选择模型' }).selectOption('1')
    await typed.dispatchEvent('keydown', { key: 'Enter', isComposing: true, keyCode: 229 })
    await typed.press('Shift+Enter')
    assert.match(await typed.inputValue(), /\n/)
    assert.equal(model.requests.length, 0)
    await send(page, '检查 README 的标题')
    await wait(page, '当前标题是')
    await button(page, '停止本轮').waitFor()
    await wait(page, '当前标题是「青禾工具」。')
    await button(page, '发送消息').waitFor()
    assert.equal(model.requests[0].model, 'fixture-1')
    assert.deepEqual(model.requests[0].tools.map(item => item.function.name).sort(),
      ['bash', 'edit_file', 'glob', 'grep', 'read_file', 'write_file'])
    assert.equal(await page.locator('.tool[data-call-id]').count(), 2)
    assert.equal(new Set(await page.locator('.tool[data-call-id]').evaluateAll(nodes => nodes.map(node => node.dataset.callId))).size, 2)

    await send(page, '把 README.md 的标题替换成青禾项目')
    const review = button(page, '查看变更')
    await review.click()
    await wait(page, '− # 青禾工具')
    await wait(page, '+ # 青禾项目')
    if (process.env.ZHISWAY_DESKTOP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.ZHISWAY_DESKTOP_SCREENSHOTS, '文件审批实机.png') })
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾工具/)
    await page.keyboard.press('Escape')
    assert.equal(await review.evaluate(node => node === document.activeElement), true)
    await review.click()

    for (const [width, height] of [[1280, 800], [800, 600], [700, 600]]) {
      await app.evaluate(({ BrowserWindow }, [width, height]) => BrowserWindow.getAllWindows()[0].setContentSize(width, height), [width, height])
      await page.waitForFunction(width => innerWidth === width, width)
      assert.equal(await page.locator('.review').evaluate(node => node.classList.contains('overlay')), width < 1000)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    }

    await page.keyboard.press('Escape')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1280, 800))
    await page.waitForFunction(() => innerWidth === 1280)
    const boot = await state(page)
    const [project] = boot.workspaces
    const { run_id, session_id } = boot.runtime.active
    const args = [project.id, session_id, run_id]
    const snapshot = await page.evaluate(args => window.zhisway.getRun(...args), args)
    const approval = snapshot.value.pending[0].id
    assert.equal(await page.evaluate(async args => (await window.zhisway.getRun(args[0], 'other-session', args[2])).ok, args), false)
    await pick(app, page, missingConfig)
    await button(page, '重新读取').waitFor()
    assert.equal(await page.locator('.workspace-row').count(), 2)
    await fixtureWorkspace(missingConfig, model.port)
    await button(page, '重新读取').click()
    await button(page, '重新读取').waitFor({ state: 'hidden' })
    assert.equal(await page.getByRole('combobox', { name: '选择模型' }).inputValue(), '0')
    await page.getByRole('searchbox', { name: '搜索会话' }).fill('测试无匹配')
    assert.equal(await page.locator('.session-row').count(), 0)
    await page.getByRole('searchbox', { name: '搜索会话' }).clear()
    await button(page, '查看正在运行的会话').click()
    await review.click()
    await page.reload()
    await review.click()
    await button(page, '允许本次').click()
    assert.equal(await page.evaluate(async args => (await window.zhisway.approve(...args, 'allow')).ok, [...args, approval]), true)
    assert.equal(await page.evaluate(async args => (await window.zhisway.approve(...args, 'deny')).ok, [...args, approval]), false)
    await wait(page, '已处理 README.md。')
    await page.keyboard.press('Escape')
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾项目/)
    assert.equal(model.requests.filter(request => request.messages.some(message => message.role === 'tool' && message.tool_call_id?.startsWith('edit-'))).length, 1)

    await send(page, '慢速回复')
    await wait(page, '正在逐字输出')
    const slow = (await state(page)).runtime.active
    await button(page, '停止本轮').click()
    await wait(page, '已停止')
    assert.equal(await page.evaluate(async current => (await window.zhisway.stop(current.workspace_id, current.session_id, current.run_id)).value.outcome, slow), 'cancelled')

    const dir = path.join(workspace, '.zhisway', 'sessions', session_id)
    const archive = path.join(dir, 'conversation.jsonl')
    const before = await fs.readFile(archive, 'utf8')
    assert.ok(before.includes(run_id))
    assert.ok(!before.includes('这句不应保存'))
    assert.ok(!before.includes('正在逐字输出'))

    const close = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await close
    ;({ app, page } = await pilot(profile))
    await wait(page, '已处理 README.md。')
    await send(page, '现在的标题是什么')
    await wait(page, '当前标题是「青禾项目」。')
    assert.ok((await fs.readFile(archive, 'utf8')).length > before.length)

    await send(page, '返回敏感占位值')
    await wait(page, '占位值 [redacted] <img src=x onerror=alert(1)> 字符。')
    assert.equal(await page.locator('.assistant img').count(), 0)
    assert.equal(await page.locator('body').innerText().then(text => text.includes('fixture-token-secret')), false)
    await send(page, '慢速退出测试')
    await wait(page, '正在逐字输出')
    await app.evaluate(({ BrowserWindow, dialog }) => {
      dialog.showMessageBox = async () => ({ response: 0 })
      BrowserWindow.getAllWindows()[0].close()
    })
    await button(page, '停止本轮').waitFor()
    assert.ok((await state(page)).runtime.active)
    const stoppingExit = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow, dialog }) => {
      dialog.showMessageBox = async () => ({ response: 1 })
      BrowserWindow.getAllWindows()[0].close()
    })
    await stoppingExit
    ;({ app, page } = await pilot(profile))
    await fs.writeFile(path.join(workspace, 'README.md'), '# 青禾工具\n')
    await send(page, '替换 README 以等待强制中断')
    await button(page, '查看变更').waitFor()
    const interrupted = (await state(page)).runtime.active
    const killed = app.waitForEvent('close')
    await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    await killed
    ;({ app, page } = await pilot(profile))
    await wait(page, '上次运行已中断，请核对已保存的历史。')
    assert.equal(await button(page, '查看变更').count(), 0)
    assert.equal(await page.evaluate(async run => {
      const boot = await window.zhisway.bootstrap()
      const found = boot.value.workspaces.find(item => item.name === '青禾项目')
      return (await window.zhisway.getRun(found.id, run.session_id, run.run_id)).ok
    }, interrupted), false)
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾工具/)
    await send(page, '替换 README 演示长差异')
    await button(page, '查看变更').click()
    await button(page, '展开全部').click()
    assert.equal(await page.locator('.add-line').count(), 42)
    assert.equal(await page.locator('.diff-scroll').evaluate(element => element.scrollHeight > element.clientHeight), true)
    await button(page, '拒绝本次').click()
    await wait(page, '已保留原文件。')
    await page.keyboard.press('Escape')
    await send(page, '输出长内容')
    await page.locator('.assistant pre').waitFor()
    await button(page, '发送消息').waitFor()
    assert.equal(await page.locator('.assistant pre').evaluate(element => element.scrollWidth > element.clientWidth), true)
    const scroller = page.locator('.chat-scroll')
    await scroller.evaluate(element => { element.scrollTop = 160; element.dispatchEvent(new Event('scroll')) })
    await button(page, '回到最新').waitFor()
    await button(page, '在青禾项目新建会话').last().click()
    await page.getByRole('heading', { name: '知你所想 隧你所托' }).waitFor()
    await page.locator('.session-row').filter({ hasText: '检查 README 的标题' }).click()
    await page.waitForFunction(() => document.querySelector('.chat-scroll')?.scrollTop === 160)
    const logs = path.join(workspace, '.zhisway', 'logs')
    for (const log of await fs.readdir(logs)) {
      assert.ok(!(await fs.readFile(path.join(logs, log), 'utf8')).includes('fixture-token-secret'))
    }
  } catch (error) {
    if (page && !page.isClosed()) {
      console.error('窗口状态', await page.locator('body').innerText().catch(() => ''), '模拟请求次数', model.requests.length)
    }
    throw error
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('startup recovers after unavailable Python and rejects another window', {
  timeout: 50000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-host-'))
  let app
  try {
    const fakeRoot = path.join(temp, 'repo')
    const frontend = path.join(fakeRoot, 'frontend')
    const profile = path.join(temp, 'profile')
    await fs.mkdir(frontend, { recursive: true })
    for (const entry of ['package.json', 'dist', 'electron']) {
      await fs.cp(path.join(appFolder, entry), path.join(frontend, entry), { recursive: true })
    }
    await fs.cp(path.resolve(appFolder, '../backend'), path.join(fakeRoot, 'backend'), { recursive: true })
    app = await _electron.launch({ args: [frontend, '--user-data-dir=' + profile] })
    const page = await app.firstWindow()
    await button(page, '重新连接').waitFor()
    assert.match(await page.locator('[role="alert"]').innerText(), /Python/)
    await fs.symlink(path.resolve(appFolder, '../.venv'), path.join(fakeRoot, '.venv'), 'junction')
    await button(page, '重新连接').click()
    await wait(page, '本机服务已连接')

    const denied = await app.evaluate(async ({ BrowserWindow }, preload) => {
      const other = new BrowserWindow({ show: false, webPreferences: { preload, sandbox: true, contextIsolation: true } })
      try {
        await other.loadURL('data:text/html,<p>untrusted</p>')
        return await other.webContents.executeJavaScript('window.zhisway.runtime()')
      } finally {
        other.destroy()
      }
    }, path.join(frontend, 'electron/preload.cjs'))
    assert.equal(denied.ok, false)
    assert.match(denied.message, /无权/)

    const other = spawn(require('electron'), [frontend, '--user-data-dir=' + profile], { windowsHide: true, stdio: 'ignore' })
    assert.equal(await new Promise(resolve => other.once('exit', resolve)), 0)
    assert.equal(await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().length), 1)
    const closed = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await closed
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})
