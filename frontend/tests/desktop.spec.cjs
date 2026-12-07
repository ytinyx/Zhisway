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

async function pilot(profile, environment = {}) {
  const app = await _electron.launch({
    args: [appFolder, '--user-data-dir=' + profile],
    env: { ...process.env, HTTP_PROXY: '', HTTPS_PROXY: '', ALL_PROXY: '', NO_PROXY: '127.0.0.1,localhost', ELECTRON_ENABLE_LOGGING: '1', ...environment },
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

async function openChanges(page) {
  await page.locator('.right-pane-toggle').waitFor()
  const openSidebar = button(page, '打开右侧栏')
  if (await openSidebar.isVisible()) await openSidebar.click()
  const tabs = page.getByRole('tablist', { name: '右侧标签页' })
  await tabs.waitFor()
  const changesTab = tabs.getByRole('tab', { name: '变更', exact: true }).first()
  if (await changesTab.isVisible()) {
    await changesTab.click()
    return
  }
  const launchChanges = button(page.getByRole('tabpanel', { name: '新标签页' }), '变更')
  if (!await launchChanges.isVisible()) await button(page, '新建右侧标签页').click()
  await launchChanges.click()
}

async function send(page, text) {
  await page.getByRole('textbox', { name: '输入消息' }).fill(text)
  await page.getByRole('textbox', { name: '输入消息' }).press('Enter')
}

const modelSettings = page => page.getByRole('dialog', { name: '模型设置', exact: true })

async function openModelSettings(page) {
  await button(page, '模型设置').click()
  const panel = modelSettings(page)
  assert.equal(await panel.isVisible(), true, 'the model trigger opens its summary panel')
  return panel
}

async function openModelChooser(page) {
  const panel = await openModelSettings(page)
  await button(panel, '选择模型').click()
  return panel.getByRole('group', { name: '可用模型', exact: true })
}

async function dragSeparator(page, separator, dx, dy) {
  const bounds = await separator.boundingBox()
  assert.ok(bounds, 'the separator is visible before dragging')
  const x = bounds.x + bounds.width / 2
  const y = bounds.y + bounds.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + dx, y + dy, { steps: 6 })
  await page.mouse.up()
}

function gripOpacity(handle) {
  return handle.evaluate(node => Number(getComputedStyle(node, '::after').opacity))
}

async function waitForGrip(page, handle, visible) {
  const element = await handle.elementHandle()
  try {
    await page.waitForFunction(({ element, visible }) => {
      const opacity = Number(getComputedStyle(element, '::after').opacity)
      return visible ? opacity > 0.99 : opacity < 0.01
    }, { element, visible })
  } finally {
    await element.dispose()
  }
}

async function state(page) {
  return page.evaluate(async () => {
    const boot = await window.zhisway.bootstrap()
    return boot.value
  })
}

test('Windows Electron configures and uses custom model providers', {
  timeout: 65000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-provider-'))
  const profile = path.join(temp, 'profile')
  const desktopWorkspace = path.join(temp, '桌面模型项目')
  const yamlWorkspace = path.join(temp, '配置文件项目')
  const providerName = '自定义测试供应商'
  const apiKey = 'desktop-model-fixture-key'
  const screenshots = process.env.ZHISWAY_DESKTOP_SCREENSHOTS
  const fixture = await modelFixture({
    modelMetadata: {
      'desktop-deep': {
        capabilities: { reasoning: { supported: true, parameter: 'reasoning_effort', effort: ['low', 'high', 'max'], default: 'low' } },
      },
    },
  })
  let app, page
  try {
    await fixtureWorkspace(desktopWorkspace, fixture.port, 0)
    await fixtureWorkspace(yamlWorkspace, fixture.port)
    ;({ app, page } = await pilot(profile))
    await button(page, '设置').click()
    let settings = page.getByRole('dialog', { name: '设置', exact: true })
    await settings.waitFor()
    assert.equal(await button(settings, '模型').count(), 1, 'settings exposes model provider management')
    await button(settings, '添加供应商').click()
    const addForm = settings.getByRole('form', { name: '添加供应商', exact: true })
    await addForm.getByLabel('供应商名称', { exact: true }).fill(providerName)
    await addForm.getByRole('combobox', { name: '协议', exact: true }).selectOption('openai')
    await addForm.getByLabel('API Base URL', { exact: true }).fill('http://127.0.0.1:' + fixture.port + '/v1')
    await addForm.getByLabel('API 密钥', { exact: true }).fill(apiKey)
    const identifier = addForm.getByLabel('模型 ID', { exact: true })
    const identifiers = ['desktop-light', 'desktop-deep']
    await identifier.fill(identifiers[0])
    await button(addForm, '添加模型').click()
    const discover = button(addForm, '获取可用模型')
    assert.equal(await discover.count(), 1, 'settings offers model discovery')
    await discover.click()
    const availableModels = form => form.getByRole('combobox', { name: '可用模型', exact: true })
    await availableModels(addForm).selectOption('desktop-deep')
    assert.deepEqual(fixture.modelLists, [{ path: '/v1/models', authorization: 'Bearer ' + apiKey }])
    assert.equal(await availableModels(addForm).getByRole('option', { name: 'desktop-light', exact: true }).count(), 0)
    await button(addForm, '添加所选模型').click()
    const unsavedCatalog = await page.evaluate(() => window.zhisway.listModelProviders())
    assert.equal(unsavedCatalog.ok, true)
    assert.equal(unsavedCatalog.value.providers.length, 0, 'discovering and selecting a model leave the draft unsaved')
    const configuredModels = form => form.getByRole('list', { name: '已添加的模型', exact: true }).getByRole('listitem')
    const addedModel = (form, model) => configuredModels(form).filter({ has: page.getByText(model, { exact: true }) })
    const manualModel = addedModel(addForm, 'desktop-light')
    await button(manualModel, '选项').click()
    assert.equal(await manualModel.getByRole('combobox', { name: '推理设置', exact: true }).count(), 1,
      'a model with no metadata can use a manual override')
    await manualModel.getByRole('combobox', { name: '推理设置', exact: true }).selectOption('manual')
    await button(addForm, '保存供应商').click()
    await wait(settings, '已添加供应商。')
    await wait(settings, '密钥已保存')
    const providerCatalog = await page.evaluate(() => window.zhisway.listModelProviders())
    assert.equal(providerCatalog.ok, true)
    assert.equal(JSON.stringify(providerCatalog).includes(apiKey), false, 'renderer does not receive saved keys')
    const savedModels = providerCatalog.value.providers[0].models
    assert.deepEqual(savedModels.find(item => item.model === 'desktop-deep').reasoning_levels, ['low', 'high', 'max'])
    assert.deepEqual(savedModels.find(item => item.model === 'desktop-light').reasoning_levels, ['low', 'medium', 'high'])

    await settings.getByRole('combobox', { name: '供应商', exact: true }).selectOption({ label: providerName })
    await settings.getByRole('combobox', { name: '模型', exact: true }).selectOption({ label: 'desktop-deep' })
    await button(settings, '设为默认').click()
    await wait(settings, '已更新默认模型。')
    if (screenshots) await page.screenshot({ path: path.join(screenshots, '模型供应商设置.png') })

    const closed = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await closed
    ;({ app, page } = await pilot(profile))
    await button(page, '设置').click()
    settings = page.getByRole('dialog', { name: '设置', exact: true })
    await wait(settings, providerName + ' · desktop-deep')
    const edit = button(settings, '编辑 ' + providerName)
    await edit.click()
    const editForm = settings.getByRole('form').filter({ has: page.getByLabel('供应商名称', { exact: true }) })
    assert.equal(await editForm.getByLabel('API 密钥', { exact: true }).inputValue(), '')
    assert.equal(await configuredModels(editForm).count(), identifiers.length)
    for (const model of identifiers) await addedModel(editForm, model).waitFor()
    assert.equal(await button(settings, '设为默认').isVisible(), false)
    await button(editForm, '获取可用模型').click()
    await availableModels(editForm).getByRole('option', { name: 'desktop-next', exact: true }).waitFor({ state: 'attached' })
    assert.deepEqual(fixture.modelLists.at(-1), { path: '/v1/models', authorization: 'Bearer ' + apiKey })
    assert.equal(fixture.modelLists.length, 2)
    const editUrl = editForm.getByLabel('API Base URL', { exact: true })
    const savedUrl = await editUrl.inputValue()
    await editUrl.fill(savedUrl + '/different')
    await availableModels(editForm).waitFor({ state: 'hidden' })
    await editUrl.fill(savedUrl)
    await editForm.getByLabel('供应商名称', { exact: true }).fill('改名后' + providerName)
    await button(editForm, '保存供应商').click()
    await wait(settings, '已更新供应商。')
    await button(settings, '关闭设置').click()

    await pick(app, page, desktopWorkspace)
    await assert.rejects(fs.stat(path.join(desktopWorkspace, '.zhisway', 'config.yaml')), { code: 'ENOENT' })
    const desktopModels = await openModelChooser(page)
    const defaultModel = button(desktopModels, 'desktop-deep · 改名后' + providerName)
    assert.equal(await defaultModel.getAttribute('aria-pressed'), 'true')
    const panel = modelSettings(page)
    await button(panel, '返回模型设置').click()
    await button(panel, '选择推理等级').click()
    const efforts = panel.getByRole('group', { name: '推理等级', exact: true })
    assert.equal(await button(efforts, 'Default').getAttribute('aria-pressed', { timeout: 5000 }), 'true')
    assert.equal(await button(efforts, 'Low').count(), 1)
    assert.equal(await button(efforts, 'High').count(), 1)
    assert.equal(await button(efforts, 'Medium').count(), 0, 'the composer only shows levels reported by the connection')
    await button(efforts, 'Max').click()
    await panel.waitFor({ state: 'hidden' })
    const modelTrigger = button(page, '模型设置')
    assert.equal(await modelTrigger.evaluate(node => node === document.activeElement), true)
    assert.equal(await modelTrigger.getByText('Max', { exact: true }).count(), 1)
    if (screenshots) {
      await openModelSettings(page)
      await page.screenshot({ path: path.join(screenshots, '聊天模型设置.png') })
      await page.keyboard.press('Escape')
      await panel.waitFor({ state: 'hidden' })
    }
    await send(page, '验证新工作区的默认模型')
    await page.locator('.assistant').getByText('收到。 可以继续。', { exact: true }).waitFor()
    await button(page, '发送消息').waitFor()
    assert.equal(fixture.requests.at(-1).model, 'desktop-deep')
    assert.equal(fixture.requests.at(-1).reasoning_effort, 'max')
    assert.equal(fixture.authorization.at(-1), 'Bearer ' + apiKey)

    await pick(app, page, yamlWorkspace)
    const configured = await openModelChooser(page)
    await button(configured, '青禾模型 · 青禾模型').click()
    await panel.waitFor({ state: 'hidden' })
    assert.equal(await modelTrigger.evaluate(node => node === document.activeElement), true)
    await openModelSettings(page)
    assert.equal(await button(panel, '选择推理等级').count(), 0)
    await page.keyboard.press('Escape')
    await panel.waitFor({ state: 'hidden' })
    await send(page, '验证项目配置的模型仍能使用')
    await page.locator('.assistant').getByText('收到。 可以继续。', { exact: true }).waitFor()
    await button(page, '发送消息').waitFor()
    assert.equal(fixture.requests.at(-1).model, 'fixture-0')
    assert.equal(fixture.authorization.at(-1), 'Bearer fixture-token-secret')

    await button(page, '设置').click()
    const remove = button(settings, '删除 改名后' + providerName)
    await remove.click()
    await wait(settings, '删除「改名后' + providerName + '」？')
    await button(settings, '取消').click()
    assert.equal(await remove.count(), 1)
    await remove.click()
    await button(settings, '删除供应商').click()
    await wait(settings, '已删除供应商。')
    assert.equal(await remove.count(), 0)
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    fixture.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron applies the four composer permission modes to the next run', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-permission-mode-'))
  const workspace = path.join(temp, '权限样例')
  const otherWorkspace = path.join(temp, '另一个权限样例')
  const model = await modelFixture()
  let app
  try {
    await fixtureWorkspace(workspace, model.port)
    await fixtureWorkspace(otherWorkspace, model.port)
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1200, 760))
    await pick(app, page, workspace)
    await page.getByRole('form', { name: '输入区' }).waitFor()

    const trigger = page.getByRole('button', { name: /权限模式$/ })
    const menu = page.getByRole('menu', { name: '下一轮权限' })
    const option = name => menu.getByRole('menuitemradio', { name, exact: true })
    const modes = ['默认权限', '接受编辑', '计划模式', '跳过常规确认']
    const approval = page.getByRole('region', { name: '当前审批' })
    const file = path.join(workspace, 'permission-mode.txt')
    let replies = 0
    async function finishTurn() {
      const repliesInView = page.locator('.assistant').getByText('权限样例完成。', { exact: true })
      await repliesInView.nth(replies++).waitFor()
      await button(page, '发送消息').waitFor()
    }
    async function choose(name) {
      await trigger.click()
      await option(name).click()
      await menu.waitFor({ state: 'hidden' })
      assert.equal(await trigger.innerText(), name)
      assert.equal(await trigger.getAttribute('aria-label'), name + '，下一轮权限模式')
    }

    assert.equal(await trigger.count(), 1, 'the composer permission label opens a menu')
    assert.equal(await trigger.getAttribute('aria-label'), '默认权限，下一轮权限模式')
    await trigger.press('Enter')
    await menu.waitFor()
    assert.equal(await menu.getByRole('menuitemradio').count(), modes.length)
    for (const name of modes) await option(name).waitFor()
    assert.equal(await option(modes[0]).getAttribute('aria-checked'), 'true')
    const triggerBox = await trigger.boundingBox()
    const openMenuBox = await menu.boundingBox()
    assert.ok(openMenuBox.y + openMenuBox.height <= triggerBox.y, 'the menu opens above the input toolbar')
    await option(modes[0]).press('ArrowDown')
    assert.equal(await option(modes[1]).evaluate(node => node === document.activeElement), true)
    await option(modes[1]).press('Escape')
    await menu.waitFor({ state: 'hidden' })
    assert.equal(await trigger.evaluate(node => node === document.activeElement), true)
    await trigger.press('Enter')
    await option(modes[0]).press('Shift+Tab')
    await menu.waitFor({ state: 'hidden' })
    assert.equal(await trigger.evaluate(node => node === document.activeElement), true)

    await send(page, '权限验证 默认权限')
    await approval.getByText('写入 permission-mode.txt', { exact: true }).waitFor()
    await choose('接受编辑')
    await assert.rejects(fs.access(file), { code: 'ENOENT' })
    await button(approval, '拒绝本次').click()
    await finishTurn()

    await send(page, '权限验证 接受编辑')
    await approval.getByText('运行命令 · echo permission-mode-fixture', { exact: true }).waitFor()
    assert.equal(await fs.readFile(file, 'utf8'), '权限验证 接受编辑')
    await button(approval, '拒绝本次').click()
    await finishTurn()

    await choose('计划模式')
    const planStart = model.requests.length
    await send(page, '权限验证 计划模式')
    await finishTurn()
    assert.equal(await fs.readFile(file, 'utf8'), '权限验证 接受编辑')
    assert.deepEqual(model.requests[planStart].tools.map(item => item.function.name).sort(),
      ['agent', 'glob', 'grep', 'load_skill', 'read_file'])

    await choose('跳过常规确认')
    await send(page, '权限验证 跳过常规确认')
    await finishTurn()
    assert.equal(await fs.readFile(path.join(workspace, 'permission-bypass.txt'), 'utf8'), '权限验证 跳过常规确认')
    const commandResult = model.requests.at(-1).messages.findLast(message => message.role === 'tool')
    assert.match(commandResult.content, /permission-mode-fixture/)

    await pick(app, page, otherWorkspace)
    await page.locator('.active-heading').filter({ hasText: '另一个权限样例' }).waitFor()
    assert.equal(await trigger.innerText(), '默认权限', 'a different workspace starts with default permissions')
    await button(page, '权限样例').click()
    await button(page, '权限验证 默认权限').click()
    assert.equal(await trigger.innerText(), '跳过常规确认')
    await page.reload()
    await trigger.waitFor()
    assert.equal(await trigger.innerText(), '默认权限', 'reloading resets the next permission selection')

    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(650, 620))
    await page.waitForFunction(() => innerWidth === 650)
    await trigger.click()
    await menu.waitFor()
    const narrowBox = await menu.boundingBox()
    assert.ok(narrowBox.x >= 0 && narrowBox.x + narrowBox.width <= 650 && narrowBox.y >= 0)
    if (process.env.ZHISWAY_DESKTOP_SCREENSHOTS) {
      await page.screenshot({ path: path.join(process.env.ZHISWAY_DESKTOP_SCREENSHOTS, '权限选择.png') })
    }
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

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
    await button(await openModelChooser(page), '青禾模型1 · 青禾模型1').click()
    await modelSettings(page).waitFor({ state: 'hidden' })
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
      ['agent', 'bash', 'edit_file', 'glob', 'grep', 'install_skill', 'load_skill', 'read_file', 'write_file'])
    assert.equal(await page.locator('.tool[data-call-id]').count(), 2)
    assert.equal(new Set(await page.locator('.tool[data-call-id]').evaluateAll(nodes => nodes.map(node => node.dataset.callId))).size, 2)

    await pick(app, page, missingConfig)
    await button(page, '配置模型').waitFor()
    assert.equal(await page.getByText(/配置文件不存在/).count(), 0)
    assert.equal(await page.locator('.workspace-row').count(), 2)
    await fs.writeFile(path.join(missingConfig, '.zhisway', 'config.yaml'), 'providers: [\n')
    await pick(app, page, missingConfig)
    await page.getByText(/YAML 格式或值有误/).waitFor()
    await fixtureWorkspace(missingConfig, model.port)
    await button(page, '重新读取').click()
    await button(page, '重新读取').waitFor({ state: 'hidden' })
    const reloadedModels = await openModelChooser(page)
    assert.equal(await button(reloadedModels, '青禾模型 · 青禾模型').getAttribute('aria-pressed'), 'true')
    await page.keyboard.press('Escape')
    await modelSettings(page).waitFor({ state: 'hidden' })
    await send(page, 'B 会话验证')
    await page.locator('.assistant').getByText('收到。 可以继续。', { exact: true }).waitFor()
    const projectToggle = async directory => {
      const { workspaces } = await state(page)
      const { id } = workspaces.find(item => path.normalize(item.path) === directory)
      return page.locator(`.project[aria-controls="workspace-sessions-${id}"]`)
    }
    const projectA = await projectToggle(workspace)
    const projectB = await projectToggle(missingConfig)
    const sessionA = page.locator('.session-row').filter({ hasText: '检查 README 的标题' })
    const sessionB = page.locator('.session-row').filter({ hasText: 'B 会话验证' })
    async function chooseListedSession(toggle, row) {
      if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click()
      await row.click()
    }
    await chooseListedSession(projectA, sessionA)
    await send(page, '输出长内容作为审批前的历史')
    await page.locator('.assistant pre').waitFor()
    await button(page, '发送消息').waitFor()
    await send(page, '把 README.md 的标题替换成青禾项目，缓慢结束')
    await button(page, '停止本轮').waitFor()
    const liveHistory = page.locator('.chat-scroll')
    await liveHistory.evaluate(element => { element.scrollTop = 100; element.dispatchEvent(new Event('scroll')) })
    await typed.fill('A 的后续草稿')
    await page.locator('.approval-card .verdict').waitFor({ timeout: 3500 })
    assert.equal(await typed.inputValue(), 'A 的后续草稿')
    assert.equal(await typed.evaluate(node => node === document.activeElement), true)
    assert.equal(await liveHistory.evaluate(element => element.scrollTop), 100)
    await button(page, '回到最新').click()
    const review = button(page, '查看差异')
    await review.click()
    assert.match(await page.locator('.review .remove-line').innerText(), /# 青禾工具/)
    assert.match(await page.locator('.review .add-line').innerText(), /# 青禾项目/)
    if (process.env.ZHISWAY_DESKTOP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.ZHISWAY_DESKTOP_SCREENSHOTS, '文件审批实机.png') })
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾工具/)
    await page.keyboard.press('Escape')
    assert.equal(await review.evaluate(node => node === document.activeElement), true)
    await review.click()

    for (const [width, height] of [[1280, 800], [800, 600], [700, 600]]) {
      await app.evaluate(({ BrowserWindow }, [width, height]) => BrowserWindow.getAllWindows()[0].setContentSize(width, height), [width, height])
      await page.waitForFunction(width => innerWidth === width, width)
      await page.waitForFunction(overlay => document.querySelector('.review')?.classList.contains('overlay') === overlay, width < 1000)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    }

    await page.keyboard.press('Escape')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1280, 800))
    await page.waitForFunction(() => innerWidth === 1280)
    const boot = await state(page)
    const project = boot.workspaces.find(item => path.normalize(item.path) === path.normalize(workspace))
    const { run_id, session_id } = boot.runtime.active
    const args = [project.id, session_id, run_id]
    const snapshot = await page.evaluate(args => window.zhisway.getRun(...args), args)
    const approval = snapshot.value.pending[0].id
    assert.equal(await page.evaluate(async args => (await window.zhisway.getRun(args[0], 'other-session', args[2])).ok, args), false)
    assert.equal(snapshot.value.changes.length, 0)
    assert.equal(await page.getByRole('button', { name: '允许本次', exact: true }).count(), 1)
    await chooseListedSession(projectB, sessionB)
    await typed.fill('B 的独立草稿')
    await button(page, '查看正在运行的会话').click()
    await chooseListedSession(projectB, sessionB)
    assert.equal(await typed.inputValue(), 'B 的独立草稿')
    assert.equal(await page.locator('.approval-card').count(), 0)
    await page.reload()
    await page.locator('.active-heading').filter({ hasText: 'B 会话验证' }).waitFor()
    assert.equal(await page.locator('.approval-card').count(), 0)
    await button(page, '查看正在运行的会话').click()
    await page.reload()
    await page.locator('.approval-card').waitFor()
    assert.equal(await page.locator('.approval-card').getAttribute('data-approval-id'), approval)
    await button(page, '允许本次').click()
    assert.equal(await page.evaluate(async args => (await window.zhisway.approve(...args, 'allow')).ok, [...args, approval]), true)
    assert.equal(await page.evaluate(async args => (await window.zhisway.approve(...args, 'deny')).ok, [...args, approval]), false)
    await chooseListedSession(projectB, sessionB)
    await button(page, '查看正在运行的会话').waitFor({ state: 'hidden' })
    await chooseListedSession(projectA, sessionA)
    await wait(page, '已处理 README.md。')
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾项目/)
    await openChanges(page)
    await page.locator('.actual-file').waitFor()
    assert.equal(await page.locator('.actual-file').count(), 1)
    assert.match(await page.locator('.run-changes .add-line').innerText(), /青禾项目/)
    assert.match(await page.locator('.run-changes .remove-line').innerText(), /青禾工具/)
    if (process.env.ZHISWAY_DESKTOP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.ZHISWAY_DESKTOP_SCREENSHOTS, '本轮实际变更.png') })
    await page.keyboard.press('Escape')
    await page.reload()
    await openChanges(page)
    await page.locator('.actual-file').waitFor()
    await page.keyboard.press('Escape')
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
    await button(page, '发送消息').waitFor()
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
    await send(page, '替换 README 然后在待审批时停止')
    await page.locator('.approval-card').waitFor()
    const stoppingPending = (await state(page)).runtime.active
    const stoppedApproval = await page.evaluate(async run => {
      const snapshot = await window.zhisway.getRun(run.workspace_id, run.session_id, run.run_id)
      return snapshot.value.pending[0].id
    }, stoppingPending)
    await button(page, '停止本轮').click()
    await wait(page, '已停止')
    assert.equal(await page.locator('.approval-card').count(), 0)
    assert.equal(await page.evaluate(async ({ run, approval }) =>
      (await window.zhisway.approve(run.workspace_id, run.session_id, run.run_id, approval, 'allow')).ok,
      { run: stoppingPending, approval: stoppedApproval }), false)
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾工具/)
    await send(page, '替换 README 以等待强制中断')
    await button(page, '查看差异').waitFor()
    const interrupted = (await state(page)).runtime.active
    const killed = app.waitForEvent('close')
    await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    await killed
    ;({ app, page } = await pilot(profile))
    await wait(page, '上次运行已中断，请核对已保存的历史。')
    assert.equal(await button(page, '查看差异').count(), 0)
    assert.equal(await page.evaluate(async run => {
      const boot = await window.zhisway.bootstrap()
      const found = boot.value.workspaces.find(item => item.name === '青禾项目')
      return (await window.zhisway.getRun(found.id, run.session_id, run.run_id)).ok
    }, interrupted), false)
    assert.match(await fs.readFile(path.join(workspace, 'README.md'), 'utf8'), /^# 青禾工具/)
    await send(page, '替换 README 演示长差异')
    await button(page, '查看差异').click()
    assert.equal(await page.locator('.approval-card pre').count(), 0)
    assert.ok((await page.locator('.approval-card').boundingBox()).height <= 88)
    assert.ok((await page.locator('.review .diff-scroll').boundingBox()).height > 330)
    assert.equal(await page.locator('.review .add-line').count(), 42)
    assert.match(await page.locator('.review .add-line').last().innerText(), /# 行 41/)
    assert.equal(await page.locator('.diff-scroll').evaluate(element => element.scrollHeight > element.clientHeight), true)
    await page.keyboard.press('Escape')
    await button(page, '拒绝本次').click()
    await wait(page, '已保留原文件。')
    await openChanges(page)
    await wait(page, '本轮暂无已确认的文件变更。')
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
    await chooseListedSession(await projectToggle(workspace), page.locator('.session-row').filter({ hasText: '检查 README 的标题' }))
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

test('Windows Electron groups actual changes and resizes workbench panes without losing the selected diff', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-changes-'))
  const workspace = path.join(temp, 'workspace')
  const model = await modelFixture()
  let app
  try {
    await fixtureWorkspace(workspace, model.port)
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1440, 840))
    await page.waitForFunction(() => innerWidth === 1440)
    await pick(app, page, workspace)
    await page.getByRole('heading', { name: '知你所想 隧你所托' }).waitFor()
    await send(page, '生成目录变更样例')
    for (const name of ['config/defaults.toml', 'docs/guide.md', 'docs/api.md']) {
      const approval = page.getByRole('region', { name: '当前审批' })
      await approval.getByText('写入 ' + name, { exact: true }).waitFor()
      await approval.getByRole('button', { name: '允许本次', exact: true }).click()
    }
    await wait(page, '目录变更已写入。')
    assert.equal(await fs.readFile(path.join(workspace, 'docs/api.md'), 'utf8'), '# 接口说明\n')
    await openChanges(page)

    const pane = page.locator('.run-changes')
    const folder = pane.getByRole('button', { name: 'docs 2 个文件', exact: true })
    assert.equal(await folder.count(), 1, 'the two confirmed docs changes share one directory row')
    assert.equal(await folder.getAttribute('aria-expanded'), 'false')
    assert.equal(await pane.locator('.file-folder').count(), 1)
    const single = pane.locator('.actual-file').filter({ hasText: 'defaults.toml' })
    assert.equal(await single.locator('.file-name').innerText(), 'defaults.toml')
    assert.equal(await single.locator('.file-parent').innerText(), 'config')
    assert.doesNotMatch(await single.innerText(), /−0/)

    await folder.press('Enter')
    assert.equal(await folder.getAttribute('aria-expanded'), 'true')
    const guide = pane.locator('.actual-file').filter({ hasText: 'guide.md' })
    await guide.click()
    assert.equal(await guide.getAttribute('aria-pressed'), 'true')
    assert.match(await pane.locator('.diff-scroll').innerText(), /# 使用指南/)
    await folder.click()
    assert.equal(await guide.isVisible(), false)
    assert.match(await pane.locator('.diff-scroll').innerText(), /# 使用指南/)
    await single.click()
    assert.match(await pane.locator('.diff-scroll').innerText(), /enabled = true/)

    const left = page.getByRole('separator', { name: '调整工作区侧栏宽度', exact: true })
    const right = page.getByRole('separator', { name: '调整审阅栏宽度', exact: true })
    const list = page.getByRole('separator', { name: '调整变更文件列表高度', exact: true })
    assert.equal(await left.count(), 1, 'the workspace and chat share a draggable separator')
    assert.equal(await right.count(), 1, 'the chat and review share a draggable separator')
    assert.equal(await list.count(), 1, 'the file list and diff share a draggable separator')
    for (const [separator, orientation] of [[left, 'vertical'], [right, 'vertical'], [list, 'horizontal']]) {
      assert.equal(await separator.getAttribute('aria-orientation'), orientation)
    }
    await page.mouse.move(70, 25)
    assert.deepEqual(await Promise.all([left, right, list].map(gripOpacity)), [0, 0, 0],
      'workbench grip markers are hidden at rest')
    for (const handle of [left, right, list]) {
      await handle.hover()
      await waitForGrip(page, handle, true)
      await page.mouse.move(70, 25)
      await waitForGrip(page, handle, false)
    }

    const size = (selector, dimension = 'width') =>
      page.locator(selector).evaluate((node, property) => node.getBoundingClientRect()[property], dimension)
    const initialSidebar = await size('.workspace-sidebar')
    const initialChat = await size('.chat-main')
    const sidebarGrip = await left.boundingBox()
    const pointerX = sidebarGrip.x + sidebarGrip.width / 2
    await page.mouse.move(pointerX, sidebarGrip.y + sidebarGrip.height / 2)
    await page.mouse.down()
    try {
      await page.mouse.move(pointerX + 80, 25, { steps: 6 })
      await waitForGrip(page, left, true)
    } finally {
      await page.mouse.up()
    }
    await waitForGrip(page, left, false)
    const widerSidebar = await size('.workspace-sidebar')
    const narrowerChat = await size('.chat-main')
    assert.ok(widerSidebar >= initialSidebar + 74)
    assert.ok(narrowerChat <= initialChat - 74)

    const initialReview = await size('.review')
    await dragSeparator(page, right, -90, 0)
    const widerReview = await size('.review')
    assert.ok(widerReview >= initialReview + 84)
    assert.ok(await size('.chat-main') <= narrowerChat - 84)
    assert.equal(await page.locator('.review.overlay').count(), 0)

    const initialList = await size('.change-list', 'height')
    await dragSeparator(page, list, 0, 100)
    const tallerList = await size('.change-list', 'height')
    assert.ok(tallerList >= initialList + 94)
    assert.match(await pane.locator('.diff-scroll').innerText(), /enabled = true/)

    await page.reload()
    await openChanges(page)
    await list.waitFor()
    assert.ok(Math.abs(await size('.workspace-sidebar') - widerSidebar) < 2)
    assert.ok(Math.abs(await size('.review') - widerReview) < 2)
    assert.ok(Math.abs(await size('.change-list', 'height') - tallerList) < 2)

    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1080, 840))
    await page.waitForFunction(() => innerWidth === 1080)
    assert.equal(await page.locator('.review.overlay').count(), 0)
    const fittedSidebar = await size('.workspace-sidebar')
    const fittedReview = await size('.review')
    const fittedChat = await size('.chat-main')
    assert.ok(fittedReview < widerReview)
    await dragSeparator(page, left, -50, 0)
    assert.ok(await size('.workspace-sidebar') <= fittedSidebar - 44)
    assert.ok(Math.abs(await size('.review') - fittedReview) < 2, 'the fitted review width stays fixed when dragging the sidebar')
    assert.ok(await size('.chat-main') >= fittedChat + 44)
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1440, 840))
    await page.waitForFunction(expected => innerWidth === 1440
      && Math.abs(document.querySelector('.review').getBoundingClientRect().width - expected) < 2, widerReview)
    await left.dblclick()
    assert.ok(Math.abs(await size('.workspace-sidebar') - initialSidebar) < 2)
    await right.dblclick()
    assert.ok(Math.abs(await size('.review') - initialReview) < 2)
    await list.dblclick()
    assert.ok(Math.abs(await size('.change-list', 'height') - initialList) < 2)

    await dragSeparator(page, right, -500, 0)
    assert.ok(await size('.chat-main') >= 320, 'the docked review cannot squeeze the chat below a usable width')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(700, 620))
    await page.waitForSelector('.review.overlay')
    assert.equal(await page.locator('.workspace-sidebar').count(), 0)
    const initialOverlay = await size('.review')
    await dragSeparator(page, right, 85, 0)
    assert.ok(await size('.review') <= initialOverlay - 79)
    assert.equal(await page.locator('.review.overlay').count(), 1)

    await page.keyboard.press('Escape')
    await button(page, '展开工作区侧栏').click()
    await page.locator('.workspace-sidebar.drawer').waitFor()
    const initialDrawer = await size('.workspace-sidebar')
    await dragSeparator(page, left, 60, 0)
    assert.ok(await size('.workspace-sidebar') >= initialDrawer + 54)
    assert.equal(await page.locator('.workspace-sidebar.drawer').count(), 1)
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron resizes centered chat content independently of the workbench panes', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-chat-width-'))
  const workspace = path.join(temp, 'workspace')
  const model = await modelFixture()
  let app
  try {
    await fixtureWorkspace(workspace, model.port)
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1440, 840))
    await page.waitForFunction(() => innerWidth === 1440)
    await pick(app, page, workspace)
    await send(page, '输出长内容')
    await page.locator('.messages .assistant pre').waitFor()
    await button(page, '发送消息').waitFor()

    const input = page.getByRole('textbox', { name: '输入消息' })
    const scroller = page.locator('.chat-scroll')
    const composer = page.locator('.composer-area')
    const initialScroll = await scroller.boundingBox()
    const initialComposer = await composer.boundingBox()
    assert.ok(initialScroll.y + initialScroll.height > initialComposer.y + 20,
      'the transcript viewport extends behind the floating composer')
    async function waitForUncoveredTail() {
      await page.waitForFunction(() => {
        const view = document.querySelector('.chat-scroll')
        const message = document.querySelector('.messages').lastElementChild
        const inputArea = document.querySelector('.composer-area')
        return view.scrollHeight - view.scrollTop - view.clientHeight < 2
          && message.getBoundingClientRect().bottom <= inputArea.getBoundingClientRect().top
      })
    }
    await waitForUncoveredTail()
    const multiline = '浮动输入框的草稿\n第二行\n第三行\n第四行\n第五行\n第六行'
    await input.fill(multiline)
    const multilineComposer = await composer.boundingBox()
    assert.ok(multilineComposer.height >= initialComposer.height + 30, 'the composer grows for a multiline draft')
    assert.ok(Math.abs((await scroller.boundingBox()).height - initialScroll.height) < 2,
      'growing the floating composer does not shorten the transcript viewport')
    await waitForUncoveredTail()
    assert.equal(await input.inputValue(), multiline)

    const track = await scroller.evaluate(node => {
      const bounds = node.getBoundingClientRect()
      return {
        width: Number.parseFloat(getComputedStyle(node, '::-webkit-scrollbar').width),
        gutter: (node.offsetWidth - node.clientWidth) / 2,
        right: bounds.right, bottom: bounds.bottom, top: node.scrollTop,
        thumbHeight: node.clientHeight ** 2 / node.scrollHeight,
      }
    })
    assert.equal(track.width, 8, 'the transcript has a thin scrollbar')
    const trackX = track.right - track.gutter / 2
    const thumbY = track.bottom - track.thumbHeight / 2
    await page.mouse.move(trackX, thumbY)
    await page.mouse.down()
    try {
      await page.mouse.move(trackX, thumbY - 80, { steps: 6 })
    } finally {
      await page.mouse.up()
    }
    await page.waitForFunction(previous => document.querySelector('.chat-scroll').scrollTop < previous - 10, track.top)
    await button(page, '回到最新').waitFor()
    const readingTop = await scroller.evaluate(node => node.scrollTop)
    const shortDraft = '还在阅读上面的内容'
    await input.fill(shortDraft)
    assert.equal(await input.inputValue(), shortDraft)
    assert.ok(Math.abs(await scroller.evaluate(node => node.scrollTop) - readingTop) < 2,
      'resizing the composer leaves the reader above the tail at the same position')
    await button(page, '回到最新').click()
    await waitForUncoveredTail()

    const left = page.getByRole('separator', { name: '调整聊天内容宽度（左侧）', exact: true })
    const right = page.getByRole('separator', { name: '调整聊天内容宽度（右侧）', exact: true })
    assert.equal(await left.count(), 1, 'the transcript has its own left resize handle')
    assert.equal(await right.count(), 1, 'the transcript has its own right resize handle')
    const chatLeftGrip = await left.boundingBox()
    const chatRightGrip = await right.boundingBox()
    const outerLeftGrip = await page.getByRole('separator', { name: '调整工作区侧栏宽度', exact: true }).boundingBox()
    const messages = await page.locator('.messages').boundingBox()
    assert.ok(chatLeftGrip.width >= 15, 'the left chat grip has a wider pointer target')
    assert.ok(chatRightGrip.width >= 15, 'the right chat grip has a wider pointer target')
    assert.ok(messages.x - chatLeftGrip.x - chatLeftGrip.width >= 12,
      'the left chat grip sits apart from the message column in a wide window')
    assert.ok(chatRightGrip.x - messages.x - messages.width >= 12,
      'the right chat grip sits apart from the message column in a wide window')
    assert.ok(chatLeftGrip.x >= outerLeftGrip.x + outerLeftGrip.width,
      'the chat grip does not overlap the workbench splitter')
    const markerSize = handle => handle.evaluate(node => {
      const marker = getComputedStyle(node, '::after')
      return { width: marker.width, height: marker.height }
    })
    assert.deepEqual(await markerSize(right), await markerSize(left), 'the chat grips have matching visual markers')
    await page.mouse.move(70, 25)
    assert.deepEqual(await Promise.all([left, right].map(gripOpacity)), [0, 0], 'chat grip markers are hidden at rest')
    await left.hover()
    await waitForGrip(page, left, true)
    assert.equal(await gripOpacity(right), 0, 'hover reveals only the targeted grip')
    await page.mouse.move(70, 25)
    await waitForGrip(page, left, false)
    await right.hover()
    await waitForGrip(page, right, true)
    assert.equal(await gripOpacity(left), 0, 'hovering the right grip leaves the left hidden')
    await page.mouse.move(70, 25)
    await waitForGrip(page, right, false)
    await left.press('Tab')
    assert.equal(await right.evaluate(node => node.matches(':focus-visible')), true)
    await waitForGrip(page, right, true)

    const geometry = selector => page.locator(selector).evaluate(node => {
      const { x, width } = node.getBoundingClientRect()
      return { x, width }
    })
    async function contentWidth() {
      const { x, width } = await geometry('.messages')
      const composer = await geometry('.composer-area')
      assert.ok(Math.abs(width - composer.width) < 2, 'messages and composer share a content width')
      assert.ok(Math.abs(x - composer.x) < 2, 'messages and composer stay centered together')
      return width
    }
    const initial = await contentWidth()
    const side = await geometry('.workspace-sidebar')
    const chat = await geometry('.chat-main')
    await input.fill('拉伸时保留的草稿')

    await dragSeparator(page, right, 70, 0)
    const wider = await contentWidth()
    assert.ok(Math.abs(wider - initial - 140) < 4, 'right drag follows centered width geometry')
    await dragSeparator(page, left, -35, 0)
    const widest = await contentWidth()
    assert.ok(Math.abs(widest - wider - 70) < 4, 'left drag follows centered width geometry')
    assert.deepEqual(await geometry('.workspace-sidebar'), side)
    assert.deepEqual(await geometry('.chat-main'), chat)
    assert.equal(await input.inputValue(), '拉伸时保留的草稿')

    await openChanges(page)
    const dockedChat = await geometry('.chat-main')
    assert.ok(await contentWidth() < widest, 'docked review limits the available content width')
    const scrollbarStart = await page.locator('.chat-scroll').evaluate(node => {
      const trackWidth = Math.max(15, (node.offsetWidth - node.clientWidth) / 2)
      return node.getBoundingClientRect().right - trackWidth
    })
    const fittedGrip = await right.boundingBox()
    assert.ok(fittedGrip.x + fittedGrip.width <= scrollbarStart + 0.5,
      'the right chat grip leaves the vertical scrollbar usable beside a docked review')
    await button(page, '关闭审阅栏').click()
    assert.ok(Math.abs(await contentWidth() - widest) < 2, 'closing the review restores the requested width')
    await page.reload()
    await page.locator('.messages .assistant pre').waitFor()
    await page.waitForFunction(expected => Math.abs(document.querySelector('.messages').getBoundingClientRect().width - expected) < 2, widest)
    assert.ok(Math.abs(await contentWidth() - widest) < 2, 'the dragged width survives reload')

    await right.dblclick()
    assert.ok(Math.abs(await contentWidth() - initial) < 2, 'double-click restores the default width')
    assert.ok(dockedChat.width < chat.width)
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron previews sidebar entries and keeps workspace actions separate from selection', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-sidebar-'))
  const workspace = path.join(temp, '侧栏样例')
  const model = await modelFixture()
  let app
  try {
    await fixtureWorkspace(workspace, model.port)
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1280, 820))
    await pick(app, page, workspace)
    const sessionTitle = '较长的会话标题在工作区侧栏被截断但完整显示在悬浮预览里'
    await send(page, sessionTitle)
    const session = page.locator('.session-row.selected').filter({ hasText: sessionTitle })
    await session.waitFor()

    const project = button(page, '侧栏样例')
    assert.equal(await project.getAttribute('aria-expanded'), 'true', 'current workspace shows its conversation list')
    const folderSize = { width: '16px', height: '16px', strokeWidth: '1.5px' }
    const activeFolder = {
      ...folderSize, color: 'rgb(120, 180, 245)',
      outline: 'M3 18V6a1 1 0 0 1 1-1h5l2 2h8a1 1 0 0 1 1 1v3M3 19h15a1 1 0 0 0 .95-.68L22 11H6l-3 8Z',
    }
    const inactiveFolder = {
      ...folderSize, color: 'rgb(182, 186, 195)',
      outline: 'M3 8V6a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V8Z',
    }
    const folderStyle = name => button(page, name).locator('svg').first().evaluate(svg => {
      const { color, width, height, strokeWidth } = getComputedStyle(svg)
      return { color, width, height, strokeWidth, outline: svg.querySelector('path').getAttribute('d') }
    })
    assert.deepEqual(await folderStyle('侧栏样例'), activeFolder, 'the selected workspace has a blue open folder')

    const preview = page.locator('[data-sidebar-overlay="preview"]')
    await page.mouse.move(600, 70)
    const idleProject = await project.boundingBox()
    const workspaceRow = await page.locator('.workspace-row').boundingBox()
    assert.ok(workspaceRow.width - idleProject.width < 8, 'idle workspace titles can use the whole row')
    assert.equal(workspaceRow.height, 33, 'the workspace row matches the original compact height')
    const sidebar = page.locator('.workspace-sidebar')
    const searchToggle = button(sidebar, '搜索会话')
    const search = sidebar.getByRole('searchbox', { name: '搜索会话' })
    const newSession = button(sidebar, '在侧栏样例新建会话')
    const openWorkspace = button(sidebar, '打开工作区')
    assert.equal(await search.isVisible(), false, 'only the magnifying glass is visible initially')
    assert.equal(await searchToggle.getAttribute('aria-expanded'), 'false')
    const sidebarBox = await sidebar.boundingBox()
    const headingTitle = await sidebar.getByText('工作区', { exact: true }).boundingBox()
    const searchToggleBox = await searchToggle.boundingBox()
    const openWorkspaceBox = await openWorkspace.boundingBox()
    assert.equal(searchToggleBox.y, openWorkspaceBox.y, 'the two actions share the sidebar header')
    assert.ok(searchToggleBox.x > headingTitle.x && searchToggleBox.x < openWorkspaceBox.x)
    const projectTitle = await project.locator('span').first().boundingBox()
    const childRow = await session.boundingBox()
    const childTitle = await session.locator('span').first().boundingBox()
    assert.ok(Math.abs(workspaceRow.x - sidebarBox.x - 8) < 0.5, 'workspace rows retain the original sidebar inset')
    assert.equal(childRow.height, 27, 'the conversation row matches the original compact height')
    assert.ok(Math.abs(childRow.x - workspaceRow.x - 25) < 0.5, 'conversation rows retain the original indent')
    assert.ok(Math.abs(projectTitle.x - workspaceRow.x - 32) < 0.5, 'project labels retain their original inset')
    assert.ok(Math.abs(childTitle.x - projectTitle.x) < 0.5, 'conversation titles align with project labels')
    const glyph = control => control.locator('svg path').getAttribute('d')
    assert.equal(await glyph(searchToggle), 'M20 20l-4-4m2-5a7 7 0 1 1-14 0 7 7 0 0 1 14 0z')
    assert.notEqual(await glyph(openWorkspace), 'M12 5v14M5 12h14', 'open workspace has its own glyph')
    assert.notEqual(await glyph(newSession), 'M12 5v14M5 12h14', 'new conversation has its own glyph')
    assert.notEqual(await glyph(newSession), await glyph(openWorkspace), 'the add actions use distinct glyphs')

    await searchToggle.click()
    await search.waitFor()
    assert.equal(await searchToggle.getAttribute('aria-expanded'), 'true')
    assert.equal(await search.evaluate(node => node === document.activeElement), true)
    const searchBox = await search.locator('..').boundingBox()
    const expandedRow = await project.boundingBox()
    assert.ok(Math.abs(searchBox.x - headingTitle.x) < 0.5, 'the search field aligns with the sidebar title')
    assert.ok(Math.abs(expandedRow.y - searchBox.y - searchBox.height - 8) < 0.5, 'the expanded field leaves a gap above the projects')
    await searchToggle.click()
    await search.waitFor({ state: 'hidden' })

    await project.hover()
    await preview.waitFor({ timeout: 3000 })
    assert.equal(await preview.getAttribute('role'), 'tooltip')
    const workspacePreview = await preview.innerText()
    assert.match(workspacePreview, /1\s*个会话/)
    assert.ok(workspacePreview.includes(workspace), 'the workspace preview includes the registered path')

    await session.hover()
    await preview.getByText(sessionTitle, { exact: true }).waitFor()
    assert.match(await preview.innerText(), /侧栏样例/)
    await project.hover()
    await preview.getByText('侧栏样例', { exact: true }).waitFor()

    const actions = button(page, '工作区操作：侧栏样例')
    assert.equal(await actions.getAttribute('aria-haspopup'), 'menu')
    await actions.click()
    const menu = page.getByRole('menu')
    await menu.waitFor()
    await preview.waitFor({ state: 'hidden' })
    const menuBounds = await menu.boundingBox()
    const sidebarBounds = await page.locator('.workspace-sidebar').boundingBox()
    assert.ok(menuBounds.x >= sidebarBounds.x + sidebarBounds.width - 0.5,
      'workspace actions open beside the sidebar and leave its rows visible')
    assert.equal(await session.count(), 1, 'opening workspace actions does not leave the session')
    assert.equal(await menu.getByRole('menuitem', { name: '新建会话', exact: true }).count(), 0)
    for (const name of ['置顶工作区', '编辑工作区', '在资源管理器中打开']) {
      assert.equal(await menu.getByRole('menuitem', { name, exact: true }).count(), 1)
    }
    await menu.getByRole('menuitem', { name: '置顶工作区', exact: true }).click()
    await actions.click()
    await menu.getByRole('menuitem', { name: '取消置顶', exact: true }).waitFor()
    await menu.getByRole('menuitem', { name: '编辑工作区', exact: true }).click()
    const editor = page.getByRole('dialog', { name: '编辑工作区' })
    const name = editor.getByRole('textbox', { name: '工作区名称' })
    await name.fill('要取消的名称')
    await name.press('Escape')
    await editor.waitFor({ state: 'hidden' })
    await project.waitFor()

    await actions.click()
    await menu.getByRole('menuitem', { name: '编辑工作区', exact: true }).click()
    await name.fill('侧栏改名')
    await button(editor, '保存').click()
    await button(page, '侧栏改名').waitFor()
    assert.equal(await session.count(), 1, 'renaming the workspace does not replace the session')
    await page.reload()
    await button(page, '侧栏改名').waitFor()
    await session.waitFor()
    await button(page, '工作区操作：侧栏改名').click()
    await menu.getByRole('menuitem', { name: '取消置顶', exact: true }).waitFor()

    await page.keyboard.press('Escape')
    const other = path.join(temp, '另一工作区')
    await fixtureWorkspace(other, model.port)
    await pick(app, page, other)
    const renamed = button(page, '侧栏改名')
    const otherProject = button(page, '另一工作区')
    const heading = page.locator('.active-heading')
    await heading.filter({ hasText: '另一工作区' }).waitFor()
    assert.equal(await otherProject.getAttribute('aria-expanded'), 'true')
    assert.equal(await renamed.getAttribute('aria-expanded'), 'false')
    assert.deepEqual(await folderStyle('侧栏改名'), inactiveFolder, 'switching away restores the gray closed folder')
    assert.deepEqual(await folderStyle('另一工作区'), { ...inactiveFolder, outline: activeFolder.outline },
      'opening a new workspace expands its list without marking the blank draft as a selected conversation')

    const draft = page.getByRole('textbox', { name: '输入消息' })
    await draft.fill('工作区标题不切换草稿')
    await otherProject.click()
    assert.equal(await otherProject.getAttribute('aria-expanded'), 'false')
    assert.equal(await draft.inputValue(), '工作区标题不切换草稿')
    await otherProject.click()
    assert.equal(await otherProject.getAttribute('aria-expanded'), 'true')
    await send(page, '第二工作区的测试会话')
    const otherSession = page.locator('.session-row.selected').filter({ hasText: '第二工作区的测试会话' })
    await otherSession.waitFor()
    assert.deepEqual(await folderStyle('另一工作区'), activeFolder)

    const savedSession = page.locator('.session-row').filter({ hasText: sessionTitle })
    assert.equal(await savedSession.isVisible(), false)
    await searchToggle.press('Enter')
    await search.fill(sessionTitle)
    await savedSession.waitFor()
    assert.match(await heading.innerText(), /第二工作区的测试会话/)
    await search.clear()
    await savedSession.waitFor({ state: 'hidden' })
    await otherSession.waitFor()
    await search.fill(sessionTitle)
    await savedSession.waitFor()
    await search.press('Escape')
    await search.waitFor({ state: 'hidden' })
    assert.equal(await searchToggle.getAttribute('aria-expanded'), 'false')
    assert.equal(await searchToggle.evaluate(node => node === document.activeElement), true)
    await savedSession.waitFor({ state: 'hidden' })
    await otherSession.waitFor()
    assert.equal(await renamed.getAttribute('aria-expanded'), 'false')
    assert.equal(await otherProject.getAttribute('aria-expanded'), 'true')

    await renamed.click()
    assert.equal(await renamed.getAttribute('aria-expanded'), 'true')
    assert.equal(await otherProject.getAttribute('aria-expanded'), 'false', 'only one conversation list expands')
    assert.equal(await otherSession.isVisible(), false)
    assert.match(await heading.innerText(), /第二工作区的测试会话/)
    assert.deepEqual(await folderStyle('另一工作区'), { ...activeFolder, outline: inactiveFolder.outline },
      'the active conversation keeps its blue folder when its workspace is collapsed')
    assert.deepEqual(await folderStyle('侧栏改名'), { ...inactiveFolder, outline: activeFolder.outline },
      'expanding another workspace opens the folder without selecting a different conversation')

    await savedSession.click()
    await session.waitFor()
    assert.deepEqual(await folderStyle('侧栏改名'), activeFolder)
    assert.deepEqual(await folderStyle('另一工作区'), inactiveFolder)
    await renamed.click()
    await savedSession.waitFor({ state: 'hidden' })
    const groupRows = page.locator('.workspace-row')
    const firstGroup = await groupRows.nth(0).boundingBox()
    const secondGroup = await groupRows.nth(1).boundingBox()
    assert.ok(Math.abs(secondGroup.y - firstGroup.y - firstGroup.height - 2) < 0.5,
      'collapsed workspace groups have the original two-pixel gap')
    await button(page, '在侧栏改名新建会话').press('Enter')
    await heading.filter({ hasText: /侧栏改名.*新会话/ }).waitFor()
    await savedSession.waitFor()
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron edits a workspace name and directory without moving its local history', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-edit-workspace-'))
  const profile = path.join(temp, 'profile')
  const label = '原工作区'
  const workspace = path.join(temp, label)
  const targetLabel = '目标目录'
  const target = path.join(temp, targetLabel)
  const oldTitle = '原目录的历史会话'
  const targetTitle = '目标目录独有的历史会话'
  const editedLabel = '更换目录后的工作区'
  const model = await modelFixture()
  let app, page
  try {
    await fixtureWorkspace(workspace, model.port)
    await fixtureWorkspace(target, model.port)
    ;({ app, page } = await pilot(profile))
    await pick(app, page, target)
    await send(page, targetTitle)
    await button(page, targetTitle).waitFor()
    await button(page, '工作区操作：' + targetLabel).click()
    await page.getByRole('menuitem', { name: '移除工作区', exact: true }).click()
    await button(page.getByRole('dialog', { name: '移除工作区', exact: true }), '移除工作区').click()
    await button(page, targetLabel).waitFor({ state: 'hidden' })

    await pick(app, page, workspace)
    await send(page, oldTitle)
    const original = button(page, oldTitle)
    await original.waitFor()
    const registration = await state(page)
    assert.deepEqual(registration.workspaces.map(item => item.path), [workspace])
    const listed = await page.evaluate(id => window.zhisway.listSessions(id), registration.workspaces[0].id)
    const oldSid = listed.value.find(row => row.title === oldTitle)?.session_id
    assert.ok(oldSid)
    const readme = path.join(workspace, 'README.md')
    const archive = path.join(workspace, '.zhisway', 'sessions', oldSid, 'conversation.jsonl')
    const beforeReadme = await fs.readFile(readme)
    const beforeArchive = await fs.readFile(archive)

    await app.evaluate(({ dialog }, folder) => {
      dialog.showOpenDialog = async (_, options) => {
        dialog.__editDirectoryProperties = options.properties
        return { canceled: false, filePaths: [folder] }
      }
    }, target)
    const editor = page.getByRole('dialog', { name: '编辑工作区', exact: true })
    const name = editor.getByRole('textbox', { name: '工作区名称' })
    async function stageEdit() {
      await button(page, '工作区操作：' + label).click()
      await page.getByRole('menuitem', { name: '编辑工作区', exact: true }).click()
      await editor.waitFor()
      assert.equal(await name.inputValue(), label)
      await name.fill(editedLabel)
      const choose = button(editor, '重新选择文件夹')
      assert.equal(await choose.count(), 1, 'the workspace editor can stage a different directory')
      await choose.click()
      await editor.getByText('保存后使用').waitFor()
      assert.ok((await editor.innerText()).includes(target), 'the editor previews the selected directory before saving')
      const properties = await app.evaluate(({ dialog }) => dialog.__editDirectoryProperties)
      assert.ok(properties.includes('openDirectory'), 'the editor requests a native directory picker')
      assert.deepEqual((await state(page)).workspaces.map(item => item.path), [workspace])
    }

    await stageEdit()
    await button(editor, '取消').click()
    await editor.waitFor({ state: 'hidden' })
    await button(page, label).waitFor()
    assert.equal(await original.evaluate(node => node.classList.contains('selected')), true)
    assert.deepEqual((await state(page)).workspaces.map(item => item.path), [workspace])

    await stageEdit()
    await button(editor, '保存').click()
    await editor.waitFor({ state: 'hidden' })
    await button(page, editedLabel).waitFor()
    assert.equal(await button(page, label).count(), 0)
    assert.equal(await original.isVisible(), false)
    assert.deepEqual((await state(page)).workspaces.map(item => item.path), [target])
    await button(page, targetTitle).click()
    await page.locator('.messages').getByText(targetTitle, { exact: true }).waitFor()
    assert.deepEqual(await fs.readFile(readme), beforeReadme)
    assert.deepEqual(await fs.readFile(archive), beforeArchive)

    const closed = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await closed
    ;({ app, page } = await pilot(profile))
    await button(page, editedLabel).waitFor()
    await page.locator('.messages').getByText(targetTitle, { exact: true }).waitFor()
    assert.deepEqual((await state(page)).workspaces.map(item => item.path), [target])
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron removes workspace registration without deleting local files or conversations', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-remove-workspace-'))
  const profile = path.join(temp, 'profile')
  const label = '保留目录的工作区'
  const workspace = path.join(temp, label)
  const retainedWorkspace = path.join(temp, '继续保留的工作区')
  const model = await modelFixture()
  let app, page
  try {
    await fixtureWorkspace(workspace, model.port)
    await fixtureWorkspace(retainedWorkspace, model.port)
    ;({ app, page } = await pilot(profile))
    await pick(app, page, retainedWorkspace)
    await pick(app, page, workspace)
    const project = button(page, label)
    const other = button(page, '继续保留的工作区')
    const title = '移除并重新添加后仍可打开的会话'
    const session = button(page, title)
    await send(page, title)
    await session.waitFor()
    const { workspaces } = await state(page)
    const id = workspaces.find(item => item.name === label)?.id
    assert.ok(id)
    const sessions = await page.evaluate(id => window.zhisway.listSessions(id), id)
    const sid = sessions.value.find(row => row.title === title)?.session_id
    assert.ok(sid)
    const readme = path.join(workspace, 'README.md')
    const archive = path.join(workspace, '.zhisway', 'sessions', sid, 'conversation.jsonl')
    const beforeReadme = await fs.readFile(readme, 'utf8')
    const beforeArchive = await fs.readFile(archive, 'utf8')
    assert.ok(beforeArchive.includes(title))

    const actions = button(page, '工作区操作：' + label)
    await actions.click()
    const remove = page.getByRole('menuitem', { name: '移除工作区', exact: true })
    assert.equal(await remove.count(), 1, 'workspace actions include unregistering the directory')
    await remove.click()
    const confirm = page.getByRole('dialog', { name: '移除工作区', exact: true })
    await button(confirm, '取消').click()
    await confirm.waitFor({ state: 'hidden' })
    await project.waitFor()
    assert.equal(await session.evaluate(node => node.classList.contains('selected')), true)
    assert.equal(await fs.readFile(readme, 'utf8'), beforeReadme)
    assert.equal(await fs.readFile(archive, 'utf8'), beforeArchive)

    await actions.click()
    await remove.click()
    await button(confirm, '移除工作区').click()
    await confirm.waitFor({ state: 'hidden' })
    await project.waitFor({ state: 'hidden' })
    await other.waitFor()
    assert.equal(await session.isVisible(), false)
    assert.equal(await fs.readFile(readme, 'utf8'), beforeReadme)
    assert.equal(await fs.readFile(archive, 'utf8'), beforeArchive)

    const closed = app.waitForEvent('close')
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
    await closed
    ;({ app, page } = await pilot(profile))
    await button(page, '继续保留的工作区').waitFor()
    assert.equal(await button(page, label).count(), 0, 'deregistration persists across restart')
    await pick(app, page, workspace)
    await button(page, title).click()
    await page.locator('.messages').getByText(title, { exact: true }).waitFor()
    assert.equal(await fs.readFile(archive, 'utf8'), beforeArchive, 'reselecting the directory opens the original archive')
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    model.close()
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

test('Windows Electron manages saved conversations from hover-only sidebar actions', {
  timeout: 35000, skip: process.platform !== 'win32',
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-session-actions-'))
  const workspace = path.join(temp, '会话管理样例')
  const model = await modelFixture()
  let app
  try {
    await fixtureWorkspace(workspace, model.port)
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1280, 820))
    await pick(app, page, workspace)
    const original = '需要管理的会话'
    await send(page, original)
    const sidebar = page.locator('.workspace-sidebar')
    const conversation = title => sidebar.locator('.session-row').filter({ hasText: title })
    const actions = title => button(page, `会话操作：${title}`)
    const menu = page.getByRole('menu')
    await conversation(original).waitFor()
    await button(page, '发送消息').waitFor()
    const rows = await page.evaluate(async () => {
      const { value } = await window.zhisway.bootstrap()
      const { id } = value.workspaces[0]
      const result = await window.zhisway.listSessions(id)
      return { id, sessions: result.value }
    })
    const { id: wid, sessions } = rows
    const sid = sessions.find(row => row.title === original)?.session_id
    assert.ok(sid, 'the test only manages a saved conversation in the temporary workspace')
    const archiveFile = path.join(workspace, '.zhisway', 'sessions', sid, 'conversation.jsonl')
    await fs.access(archiveFile)

    await page.mouse.move(620, 70)
    const dots = actions(original)
    if (await dots.count()) {
      const exposed = await dots.evaluate(node => {
        for (let current = node; current && current.tagName !== 'UL'; current = current.parentElement) {
          const style = getComputedStyle(current)
          if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false
        }
        return true
      })
      assert.equal(exposed, false, 'session actions have no visible ellipsis while idle')
    }
    async function openActions(title, pointer = false) {
      const trigger = actions(title)
      await trigger.waitFor({ timeout: 3000 })
      assert.equal(await trigger.getAttribute('aria-haspopup'), 'menu')
      if (pointer) {
        await conversation(title).hover()
        await trigger.click()
      } else {
        await trigger.press('Enter')
      }
      await menu.waitFor()
    }
    await openActions(original, true)
    const menuBounds = await menu.boundingBox()
    const sidebarBounds = await sidebar.boundingBox()
    const triggerBounds = await dots.boundingBox()
    assert.ok(menuBounds.x >= sidebarBounds.x + sidebarBounds.width, 'conversation actions open to the right of the sidebar')
    assert.ok(Math.abs(menuBounds.y - triggerBounds.y) < 0.5, 'conversation actions align with their trigger')
    for (const name of ['重命名', '归档', '删除']) {
      assert.equal(await menu.getByRole('menuitem', { name, exact: true }).count(), 1)
    }
    assert.equal(await conversation(original).evaluate(node => node.classList.contains('selected')), true)
    await page.keyboard.press('Escape')
    await sidebar.getByRole('button', { name: original, exact: true }).press('Tab')
    assert.equal(await dots.evaluate(node => document.activeElement === node), true,
      'keyboard navigation reaches session actions from the title')
    await dots.press('Enter')
    await menu.waitFor()
    await menu.getByRole('menuitem', { name: '重命名', exact: true }).click()
    const rename = page.getByRole('dialog', { name: '重命名会话' })
    const sessionName = rename.getByRole('textbox', { name: '会话名称' })
    const renamed = '已保存的新会话名称'
    await sessionName.fill(renamed)
    await button(rename, '保存').click()
    await conversation(renamed).waitFor()
    assert.equal(await conversation(renamed).evaluate(node => node.classList.contains('selected')), true)
    await page.reload()
    await conversation(renamed).waitFor()

    await openActions(renamed)
    await menu.getByRole('menuitem', { name: '归档', exact: true }).click()
    await conversation(renamed).waitFor({ state: 'hidden' })
    await page.reload()
    await sidebar.getByRole('button', { name: '会话管理样例', exact: true }).waitFor()
    assert.equal(await conversation(renamed).isVisible(), false)
    const archivedRows = await page.evaluate(id => window.zhisway.listSessions(id, true), wid)
    assert.equal(archivedRows.ok, true)
    assert.equal(archivedRows.value.some(row => row.session_id === sid && row.title === renamed), true)

    const otherWorkspace = path.join(temp, '第二工作区')
    await fixtureWorkspace(otherWorkspace, model.port)
    await pick(app, page, otherWorkspace)
    const otherTitle = '第二工作区的已归档会话'
    await send(page, otherTitle)
    await conversation(otherTitle).waitFor()
    await button(page, '发送消息').waitFor()
    const other = await page.evaluate(async title => {
      const registered = await window.zhisway.bootstrap()
      const { id } = registered.value.workspaces.find(item => item.name === '第二工作区')
      const sessions = await window.zhisway.listSessions(id)
      return { wid: id, sid: sessions.value.find(row => row.title === title).session_id }
    }, otherTitle)
    await openActions(otherTitle)
    await menu.getByRole('menuitem', { name: '归档', exact: true }).click()
    await conversation(otherTitle).waitFor({ state: 'hidden' })
    const openTitle = '保留在聊天区的会话'
    await send(page, openTitle)
    await conversation(openTitle).waitFor()
    await button(page, '发送消息').waitFor()
    await button(page, '工作区操作：第二工作区').click()
    await menu.waitFor()
    assert.equal(await menu.getByRole('menuitem', { name: '已归档会话', exact: true }).count(), 0)
    await page.keyboard.press('Escape')

    const settings = button(page, '设置')
    await settings.click()
    const archived = page.getByRole('dialog', { name: '设置', exact: true })
    await button(archived, '已归档会话').click()
    const firstGroup = archived.getByRole('region', { name: '会话管理样例', exact: true })
    const secondGroup = archived.getByRole('region', { name: '第二工作区', exact: true })
    const firstRestore = button(firstGroup, `恢复会话：${renamed}`)
    const secondRestore = button(secondGroup, `恢复会话：${otherTitle}`)
    await firstRestore.waitFor()
    await secondRestore.waitFor()
    const search = archived.getByRole('searchbox', { name: '搜索已归档会话' })
    await search.fill(renamed)
    await secondGroup.waitFor({ state: 'hidden' })
    await firstRestore.waitFor()
    await search.clear()
    await secondRestore.waitFor()
    await firstRestore.click()
    await firstGroup.waitFor({ state: 'hidden' })
    await secondRestore.click()
    await archived.getByText('暂无已归档会话。', { exact: true }).waitFor()
    const restoreState = await page.evaluate(async ids => Promise.all(ids.map(id => window.zhisway.listSessions(id))), [wid, other.wid])
    assert.equal(restoreState[0].value.some(row => row.session_id === sid && row.title === renamed), true)
    assert.equal(restoreState[1].value.some(row => row.session_id === other.sid && row.title === otherTitle), true)
    await button(archived, '关闭设置').click()
    assert.match(await page.locator('.active-heading').innerText(), new RegExp(openTitle))
    assert.equal(await settings.evaluate(node => document.activeElement === node), true)

    await openActions(otherTitle)
    await menu.getByRole('menuitem', { name: '归档', exact: true }).click()
    await conversation(otherTitle).waitFor({ state: 'hidden' })
    await settings.click()
    await button(archived, '已归档会话').click()
    await secondRestore.waitFor()
    const remove = button(secondGroup, `移除会话：${otherTitle}`)
    assert.equal(await remove.count(), 1, 'an archived conversation has a separate removal action')
    const archivedFile = path.join(otherWorkspace, '.zhisway', 'sessions', other.sid, 'conversation.jsonl')
    const removal = page.getByRole('dialog', { name: '移除会话', exact: true })
    await remove.click()
    await removal.getByText(otherTitle, { exact: false }).waitFor()
    await button(removal, '取消').click()
    await removal.waitFor({ state: 'hidden' })
    assert.equal(await remove.evaluate(node => node === document.activeElement), true)
    await fs.access(archivedFile)

    await remove.click()
    await button(removal, '永久移除').click()
    await archived.getByText('暂无已归档会话。', { exact: true }).waitFor()
    await assert.rejects(fs.access(archivedFile), { code: 'ENOENT' })
    const archiveAfterRemove = await page.evaluate(id => window.zhisway.listSessions(id, true), other.wid)
    assert.deepEqual(archiveAfterRemove.value, [])
    await button(archived, '关闭设置').click()
    assert.match(await page.locator('.active-heading').innerText(), new RegExp(openTitle))

    await button(sidebar, '会话管理样例').click()
    await conversation(renamed).waitFor()

    await openActions(renamed)
    await menu.getByRole('menuitem', { name: '删除', exact: true }).click()
    const confirmation = page.getByRole('dialog', { name: '删除会话' })
    await button(confirmation, '取消').click()
    await conversation(renamed).waitFor()
    await fs.access(archiveFile)

    await openActions(renamed)
    await menu.getByRole('menuitem', { name: '删除', exact: true }).click()
    await button(confirmation, '永久删除').click()
    await conversation(renamed).waitFor({ state: 'hidden' })
    await assert.rejects(fs.access(archiveFile), { code: 'ENOENT' })
    const deleted = await page.evaluate(([wid, sid]) => window.zhisway.getSession(wid, sid), [wid, sid])
    assert.equal(deleted.ok, false)

    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(650, 620))
    await button(page, '展开工作区侧栏').click()
    await page.getByRole('separator', { name: '调整工作区侧栏宽度' }).press('End')
    await button(sidebar, '第二工作区').click()
    await openActions(openTitle)
    const availableWidth = await page.evaluate(() => innerWidth)
    const drawerBounds = await sidebar.boundingBox()
    const fallbackBounds = await menu.boundingBox()
    const fallbackTrigger = await actions(openTitle).boundingBox()
    assert.ok(drawerBounds.width + fallbackBounds.width + 12 > availableWidth, 'the expanded drawer leaves no room for the menu on its right')
    assert.ok(fallbackBounds.x >= 0 && fallbackBounds.x + fallbackBounds.width <= availableWidth)
    assert.ok(fallbackBounds.y >= fallbackTrigger.y + fallbackTrigger.height, 'the menu opens below the trigger in the narrow drawer')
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

    const welcome = page.locator('.chat-main > .welcome')
    const wordmark = welcome.getByRole('heading', { name: '知你所想 隧你所托' })
    assert.equal(await wordmark.count(), 1, 'the welcome page displays the brand wordmark before choosing a workspace')
    await wordmark.locator('img').evaluate(image => image.decode())
    const logoBounds = await welcome.locator('.hero-mark').boundingBox()
    const wordmarkBounds = await wordmark.boundingBox()
    const actionBounds = await button(welcome, '打开工作区').boundingBox()
    assert.ok(logoBounds.y + logoBounds.height <= wordmarkBounds.y && wordmarkBounds.y + wordmarkBounds.height <= actionBounds.y,
      'the wordmark appears between the logo and the workspace action')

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

test('Windows Electron keeps workspace files and changes in separate closable tabs', {
  skip: process.platform !== 'win32', timeout: 35000,
}, async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-workspace-tabs-'))
  const workspace = path.join(temp, '右栏测试工作区')
  const nextWorkspace = path.join(temp, '另一个右栏工作区')
  const directory = '试验 文档'
  const nestedFile = 'nested workspace note.md'
  let app
  try {
    await fs.mkdir(path.join(workspace, directory), { recursive: true })
    await fs.writeFile(path.join(workspace, 'workspace-note.md'), 'Root workspace fixture')
    await fs.writeFile(path.join(workspace, directory, nestedFile), 'Nested workspace fixture')
    await fs.mkdir(nextWorkspace)
    await fs.writeFile(path.join(nextWorkspace, 'next-project.md'), 'Second workspace fixture')
    const opened = await pilot(path.join(temp, 'profile'))
    app = opened.app
    const page = opened.page
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1400, 780))
    await pick(app, page, workspace)
    await page.locator('.active-heading').filter({ hasText: path.basename(workspace) }).waitFor()

    assert.equal(await button(page.locator('.topbar'), '本轮变更').count(), 0)
    await button(page, '打开右侧栏').click()
    const tabs = page.getByRole('tablist', { name: '右侧标签页' })
    const tab = name => tabs.getByRole('tab', { name, exact: true })
    const newTab = button(page, '新建右侧标签页')
    const files = page.getByRole('region', { name: '工作区文件' })
    const rootFile = files.getByText('workspace-note.md', { exact: true })
    const insideFile = files.getByText(nestedFile, { exact: true })
    const emptyChanges = page.getByText('本轮暂无已确认的文件变更。', { exact: true })
    await tab('新标签页').waitFor()
    await button(page, '文件').click()
    await tab('文件').waitFor()
    await rootFile.waitFor()
    await button(files, directory).click()
    await insideFile.waitFor()

    await newTab.click()
    await button(page, '文件').click()
    const firstFiles = tab('文件').nth(0)
    const secondFiles = tab('文件').nth(1)
    await secondFiles.waitFor()
    await rootFile.waitFor()
    assert.equal(await insideFile.isVisible(), false)

    await secondFiles.press('ArrowLeft')
    await insideFile.waitFor()
    assert.equal(await firstFiles.getAttribute('aria-selected'), 'true')
    assert.equal(await firstFiles.evaluate(node => node === document.activeElement), true)
    await firstFiles.press('ArrowRight')
    await rootFile.waitFor()
    assert.equal(await secondFiles.getAttribute('aria-selected'), 'true')

    await secondFiles.press('Delete')
    await secondFiles.waitFor({ state: 'detached' })
    await insideFile.waitFor()

    await newTab.click()
    await button(page, '变更').click()
    await tab('变更').waitFor()
    await emptyChanges.waitFor()
    assert.equal(await tabs.getByRole('tab').count(), 2)
    assert.equal(await tab('变更').getAttribute('aria-selected'), 'true')
    assert.equal(await files.isVisible(), false)

    await tab('文件').click()
    assert.equal(await tab('文件').getAttribute('aria-selected'), 'true')
    await insideFile.waitFor()
    assert.equal(await emptyChanges.isVisible(), false)

    await pick(app, page, nextWorkspace)
    await page.locator('.active-heading').filter({ hasText: path.basename(nextWorkspace) }).waitFor()
    await files.getByText('next-project.md', { exact: true }).waitFor()
    assert.equal(await insideFile.isVisible(), false)

    await tab('变更').click()
    await emptyChanges.waitFor()
    assert.equal(await tab('变更').count(), 1)
    assert.equal(await tab('变更').getAttribute('aria-selected'), 'true')
    await button(page, '关闭文件标签页').click()
    assert.equal(await tab('文件').count(), 0)
    assert.equal(await tab('变更').getAttribute('aria-selected'), 'true')
    await emptyChanges.waitFor()

    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(720, 660))
    await page.locator('.review.overlay').waitFor()
    await button(page, '展开工作区侧栏').click()
    await page.locator('.workspace-sidebar.drawer').waitFor()
    await tabs.waitFor({ state: 'hidden' })
    await button(page, '打开右侧栏').click()
    await tabs.waitFor()
    await page.locator('.workspace-sidebar.drawer').waitFor({ state: 'hidden' })
    assert.equal(await tab('变更').getAttribute('aria-selected'), 'true')
  } finally {
    if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
    await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
  }
})

require('./file-rewind-case.cjs')({ button, fixtureWorkspace, openChanges, pick, pilot, send, wait })
require('./thinking-case.cjs')({ button, fixtureWorkspace, pick, send, wait })
require('./round-clock-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
require('./chat-layout-case.cjs')({ button, fixtureWorkspace, pick, send, wait })
require('./connector-settings-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
require('./subagent-case.cjs')({ button, fixtureWorkspace, pick, pilot, wait })
require('./team-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
require('./slash-skill-case.cjs')({ fixtureWorkspace, pick, pilot, wait })
require('./compact-command-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
require('./conversation-usage-case.cjs')({ button, fixtureWorkspace, pick, pilot, wait })
require('./builtin-commands-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
require('./runtime-logs-case.cjs')({ button, fixtureWorkspace, pick, pilot, send, wait })
