const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { modelFixture } = require('./model_fixture.cjs')

async function openRightSideChat(page, button) {
  const tabs = page.getByRole('tablist', { name: '右侧标签页', exact: true })
  if (!await tabs.isVisible()) await button(page, '打开右侧栏').click()
  const side = tabs.getByRole('tab', { name: '侧边聊天', exact: true })
  if (await side.isVisible()) {
    await side.click()
  } else {
    const launcher = page.getByRole('tabpanel', { name: '新标签页', exact: true })
    await button(launcher, '侧边聊天').click()
  }
  await side.waitFor()
}

module.exports = ({ button, fixtureWorkspace, pick, pilot, wait }) => {
  test('Windows Electron dispatches and stops a child agent without consuming the chat draft', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-subagent-test-'))
    const workspace = path.join(temp, 'workspace')
    const profile = path.join(temp, 'desktop')
    const home = path.join(temp, 'home')
    const fixture = await modelFixture()
    let app, page
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      ;({ app, page } = await pilot(profile, { USERPROFILE: home, HOME: home }))
      const entry = button(page, '子智能体')
      const dialog = page.getByRole('dialog', { name: '子智能体', exact: true })
      const recent = dialog.getByRole('region', { name: '最近任务', exact: true })
      const composer = page.getByRole('textbox', { name: '输入消息', exact: true })
      await entry.click({ timeout: 4000 })
      await wait(dialog, '请先打开工作区。')
      await button(dialog, '关闭子智能体').click()
      assert.equal(await entry.evaluate(node => node === document.activeElement), true)
      await pick(app, page, workspace)
      const draft = '这段聊天草稿留待我之后发送。'
      await composer.fill(draft)

      async function launch(text, withFork = false) {
        await entry.click()
        const role = dialog.getByRole('combobox', { name: '角色', exact: true })
        await role.selectOption('explore')
        await dialog.getByRole('textbox', { name: '任务', exact: true }).fill(text)
        const fork = dialog.getByRole('checkbox', { name: 'Fork 当前对话', exact: true })
        await fork.waitFor()
        assert.equal(await fork.isChecked(), false)
        if (withFork) await fork.check()
        await button(dialog, '派发任务').click()
        await dialog.waitFor({ state: 'hidden' })
        assert.equal(await composer.inputValue(), draft)
      }

      const exploration = '核对青禾项目的文件布局。'
      await launch(exploration)
      await wait(page.locator('.assistant'), '收到。 可以继续。')
      await button(page, '发送消息').waitFor()
      assert.equal(fixture.requests.length, 1, 'the selected child receives the task directly')
      assert.equal(fixture.requests[0].messages.find(message => message.role === 'user').content, exploration)
      assert.match(fixture.requests[0].messages.find(message => message.role === 'system').content, /子 Agent 角色指令/u)
      assert.equal(fixture.requests[0].tools?.some(tool => tool.function.name === 'write_file'), false)

      await entry.click()
      await wait(recent, '已完成')
      await wait(recent, '收到。 可以继续。')
      await button(dialog, '关闭子智能体').click()

      const forked = '带上当前对话核对实现入口。'
      await launch(forked, true)
      await wait(page.locator('#chat-transcript'), forked)
      await button(page, '发送消息').waitFor()
      const forkHistory = fixture.requests.at(-1).messages
      assert.ok(forkHistory.some(message => message.role === 'user' && message.content === exploration))
      assert.ok(forkHistory.some(message => message.role === 'user' && message.content.endsWith(forked)))
      assert.equal(await page.getByRole('tab', { name: '侧边聊天', exact: true }).count(), 0)

      await launch('慢速核对青禾项目的目录。')
      const progress = page.locator('.subagent-progress')
      await wait(progress, '运行中')
      await button(progress, '查看子智能体任务').click()
      await wait(recent, '运行中')
      await button(dialog, '关闭子智能体').click()
      await button(page, '停止本轮').click()
      await button(page, '发送消息').waitFor()
      assert.equal(await composer.inputValue(), draft)
      await entry.click()
      await wait(recent, '已取消')
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })

  test('Windows Electron starts side chat from the right tab and restores its branches after restart', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-side-chat-'))
    const workspace = path.join(temp, 'workspace')
    const profile = path.join(temp, 'desktop')
    const home = path.join(temp, 'home')
    const fixture = await modelFixture()
    const environment = { USERPROFILE: home, HOME: home }
    const mainAnchor = '主对话确认青禾是项目代号。'
    const sideTask = '分支中核对项目代号。'
    const followup = '请在分支里继续追问资料。'
    const mainLater = '这句仅属于主对话。'
    const afterRestart = '重启后继续侧边会话。'
    const secondTask = '另开一条侧边分支做交叉检查。'
    const draft = '主对话保留这段草稿。'
    const reply = '收到。 可以继续。'
    let app, page
    const chat = () => page.locator('#chat-transcript')
    const panel = () => page.getByRole('tabpanel', { name: '侧边聊天', exact: true })
      .getByRole('complementary', { name: '侧边聊天', exact: true })
    const sideHistory = () => panel().locator('.side-chat-history')
    const input = () => page.getByRole('textbox', { name: '输入消息', exact: true })
    const sideInput = () => panel().getByRole('textbox', { name: '侧边聊天输入', exact: true })
    const lastUserMessages = () => fixture.requests.at(-1).messages
      .filter(message => message.role === 'user' && !message.content.startsWith('<system-reminder>'))
      .map(message => message.content)

    async function sendMain(text) {
      await input().fill(text)
      await button(page, '发送消息').click()
      await wait(chat(), text)
      await button(page, '发送消息').waitFor()
    }

    async function openSavedBranch() {
      await openRightSideChat(page, button)
      await panel().waitFor()
      await wait(sideHistory(), followup)
    }

    async function sendSide(text) {
      await sideInput().fill(text)
      const send = button(panel(), '发送侧边消息')
      await send.click()
      await wait(sideHistory(), text)
      await button(panel(), '停止侧边回复').waitFor({ state: 'hidden' })
    }

    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      ;({ app, page } = await pilot(profile, environment))
      await pick(app, page, workspace)
      assert.equal(await page.locator('#workspace-sidebar').getByRole('button', { name: '侧边聊天', exact: true }).count(), 0)
      await sendMain(mainAnchor)
      await wait(chat(), reply)
      await input().fill(draft)

      await openRightSideChat(page, button)
      await sendSide(sideTask)
      assert.deepEqual(lastUserMessages(), [mainAnchor, sideTask])
      assert.ok(fixture.requests.at(-1).tools?.some(tool => tool.function.name === 'write_file'))
      assert.ok(fixture.requests.at(-1).messages.every(message => !message.content?.includes('子 Agent 角色指令')))
      assert.equal(await input().inputValue(), draft)
      assert.equal(await chat().getByText(sideTask, { exact: true }).count(), 0)

      await sendSide(followup)
      assert.deepEqual(lastUserMessages(), [mainAnchor, sideTask, followup])
      await button(page, '收起右侧栏').click()
      await sendMain(mainLater)
      assert.deepEqual(lastUserMessages(), [mainAnchor, mainLater])
      await openSavedBranch()
      assert.equal(await panel().getByText(mainLater, { exact: true }).count(), 0)

      const closed = app.waitForEvent('close')
      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
      await closed
      ;({ app, page } = await pilot(profile, environment))
      await wait(chat(), mainLater)
      await openSavedBranch()
      await sendSide(afterRestart)
      assert.deepEqual(lastUserMessages(), [mainAnchor, sideTask, followup, afterRestart])
      assert.equal(await chat().getByText(afterRestart, { exact: true }).count(), 0)

      const selector = panel().getByRole('combobox', { name: '侧边会话', exact: true })
      const firstBranch = await selector.inputValue()
      await button(panel(), '新建侧边会话').click()
      await sendSide(secondTask)
      assert.notEqual(await selector.inputValue(), firstBranch)
      assert.deepEqual(lastUserMessages(), [mainAnchor, mainLater, secondTask])
      await selector.selectOption(firstBranch)
      await wait(sideHistory(), afterRestart)
      assert.equal(await sideHistory().getByText(secondTask, { exact: true }).count(), 0)
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })

  test('Windows Electron runs a side tab alongside main chat and confirms its deletion', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-parallel-side-chat-'))
    const workspace = path.join(temp, 'workspace')
    const profile = path.join(temp, 'desktop')
    const home = path.join(temp, 'home')
    const anchor = '这条消息只发给主对话。'
    const initial = '只在侧边会话核对材料。'
    const sideQuestion = '等我确认侧边这一轮。'
    const mainQuestion = '等我确认主对话这一轮。'
    const mainReply = '主对话单独完成。'
    const fixture = await modelFixture({ hold: [sideQuestion, mainQuestion] })
    let app, page
    const main = () => page.locator('#chat-transcript')
    const panel = () => page.getByRole('tabpanel', { name: '侧边聊天', exact: true })
      .getByRole('complementary', { name: '侧边聊天', exact: true })
    const tabs = () => page.getByRole('tablist', { name: '右侧标签页', exact: true })
    const sideTab = () => tabs().getByRole('tab', { name: '侧边聊天', exact: true })
    const removeTab = () => button(tabs(), '关闭侧边聊天标签页')
    const userPrompts = request => request.messages
      .filter(message => message.role === 'user' && !message.content.startsWith('<system-reminder>'))
      .map(message => message.content)

    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      ;({ app, page } = await pilot(profile, { USERPROFILE: home, HOME: home }))
      await pick(app, page, workspace)
      const input = page.getByRole('textbox', { name: '输入消息', exact: true })
      await button(page, '打开右侧栏').click()
      const launcher = page.getByRole('tabpanel', { name: '新标签页', exact: true })
      await button(launcher, '侧边聊天').click()
      await sideTab().waitFor()

      const sideInput = panel().getByRole('textbox', { name: '侧边聊天输入', exact: true })
      await sideInput.fill(initial)
      await button(panel(), '发送侧边消息').click()
      await wait(panel().locator('.side-chat-history'), initial)
      await button(panel(), '停止侧边回复').waitFor({ state: 'hidden' })
      const initialHistory = await panel().locator('.side-chat-history').innerText()
      assert.match(initialHistory, /可以继续/u)
      assert.deepEqual(userPrompts(fixture.requests.at(-1)), [initial])

      await input.fill(anchor)
      await button(page, '发送消息').click()
      await wait(main(), '收到。 可以继续。')
      await button(page, '发送消息').waitFor()

      await sideInput.fill(sideQuestion)
      await button(panel(), '发送侧边消息').click()
      await button(panel(), '停止侧边回复').waitFor()

      await input.fill(mainQuestion)
      await button(page, '发送消息').click()
      await button(page, '停止本轮').waitFor()
      await wait(main(), mainQuestion)
      const deadline = Date.now() + 5000
      while ((!fixture.pending.has(mainQuestion) || !fixture.pending.has(sideQuestion)) && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 25))
      }
      assert.equal(fixture.pending.has(sideQuestion), true)
      assert.equal(fixture.pending.has(mainQuestion), true)
      assert.deepEqual(userPrompts(fixture.requests.at(-2)), [initial, sideQuestion])
      assert.deepEqual(userPrompts(fixture.requests.at(-1)), [anchor, mainQuestion])

      await button(panel(), '停止侧边回复').click()
      await button(panel(), '发送侧边消息').waitFor()
      await button(page, '停止本轮').waitFor()
      fixture.pending.get(mainQuestion)(mainReply)
      await wait(main(), mainReply)
      await button(page, '发送消息').waitFor()
      assert.equal(await panel().getByText(mainReply, { exact: true }).count(), 0)

      await removeTab().click()
      const warning = page.getByRole('dialog', { name: '删除侧边会话', exact: true })
      await warning.waitFor()
      await button(warning, '取消').click()
      await warning.waitFor({ state: 'hidden' })
      await wait(panel().locator('.side-chat-history'), initial)

      await removeTab().click()
      await button(warning, '确认删除').click()
      await warning.waitFor({ state: 'hidden' })
      await sideTab().waitFor({ state: 'hidden' })
      await wait(main(), mainReply)
      await openRightSideChat(page, button)
      await sideTab().waitFor()
      assert.equal(await panel().getByText(initial, { exact: true }).count(), 0)
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
