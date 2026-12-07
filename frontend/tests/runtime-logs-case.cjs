const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { modelFixture } = require('./model_fixture.cjs')

module.exports = function registerRuntimeLogsCase({ button, fixtureWorkspace, pick, pilot, send, wait }) {
  const settingsFor = page => page.getByRole('dialog', { name: '设置', exact: true })
  const logsFor = page => settingsFor(page).getByRole('region', { name: '运行日志', exact: true })

  async function openLogs(page) {
    await button(page, '设置').click()
    const category = button(settingsFor(page).getByRole('navigation', { name: '设置分类' }), '运行日志')
    await category.click()
    assert.equal(await category.getAttribute('aria-current'), 'page')
    const logs = logsFor(page)
    await logs.waitFor()
    assert.equal(await button(logs, '回合时间线').getAttribute('aria-pressed'), 'true')
    return logs
  }

  test('Windows Electron shows session tool activity and filters recorded model requests', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-runtime-logs-'))
    const home = path.join(temp, 'home')
    const workspace = path.join(temp, '运行日志样例')
    const title = '读取 README.md 的标题'
    const screenshots = process.env.ZHISWAY_DESKTOP_SCREENSHOTS
    const fixture = await modelFixture()
    let app
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      const opened = await pilot(path.join(temp, 'profile'), { USERPROFILE: home, HOME: home })
      app = opened.app
      const page = opened.page
      const resize = (width, height) => app.evaluate(({ BrowserWindow }, size) => {
        BrowserWindow.getAllWindows()[0].setContentSize(...size)
      }, [width, height])
      await resize(1200, 760)
      await pick(app, page, workspace)

      assert.equal(await page.getByRole('button', { name: '运行日志', exact: true }).count(), 0)
      const trigger = button(page, '设置')
      await trigger.waitFor({ timeout: 5000 })
      const settings = settingsFor(page)
      const logs = logsFor(page)
      const sessionTab = button(logs, '本会话')
      const close = button(settings, '关闭设置')
      const heading = page.locator('.active-heading')
      const tools = logs.getByRole('list', { name: '工具记录', exact: true })

      await send(page, title)
      await wait(page.locator('.assistant'), '当前标题是「青禾工具」。')
      await button(page, '发送消息').waitFor()
      await openLogs(page)
      await sessionTab.click()
      assert.equal(await sessionTab.getAttribute('aria-pressed'), 'true')
      await wait(tools, 'read_file')
      assert.equal(await tools.getByText('read_file', { exact: true }).count(), 2)
      assert.equal(await tools.getByText('已完成', { exact: true }).count(), 2)
      await wait(tools, 'README.md')
      await wait(tools, 'other.txt')
      if (screenshots) await page.screenshot({ path: path.join(screenshots, '运行日志-本会话.png') })
      await page.keyboard.press('Escape')
      await settings.waitFor({ state: 'hidden' })
      assert.equal(await trigger.evaluate(node => node === document.activeElement), true)

      await send(page, '验证首请求失败')
      await page.locator('.notice').filter({ hasText: '模型请求失败' }).first().waitFor()
      await button(page, '发送消息').waitFor()
      await openLogs(page)
      await button(logs, '模型请求').click()
      const status = logs.getByRole('combobox', { name: '请求状态', exact: true })
      const requests = logs.locator('summary')
      const successfulRequests = requests.filter({ hasText: '成功' })
      const failedRequest = requests.filter({ hasText: '失败' })
      await failedRequest.waitFor()
      assert.equal(await successfulRequests.count(), 2)
      if (screenshots) await page.screenshot({ path: path.join(screenshots, '运行日志-模型请求.png') })
      await status.selectOption('failed')
      await button(logs, '刷新').click()
      await failedRequest.waitFor()
      assert.equal(await status.inputValue(), 'failed')
      assert.equal(await successfulRequests.count(), 0)
      await failedRequest.click()
      await wait(logs, '错误类型')
      await wait(logs, '错误阶段')
      assert.doesNotMatch(await logs.innerText(), /fixture-token-secret/)
      if (screenshots) {
        await resize(720, 660)
        await page.waitForFunction(() => window.innerWidth <= 720)
        await page.screenshot({ path: path.join(screenshots, '运行日志-模型请求-窄窗.png') })
        await resize(1200, 760)
      }
      await close.click()

      await button(page, `在${path.basename(workspace)}新建会话`).click()
      await heading.filter({ hasText: '新会话' }).waitFor()
      await openLogs(page)
      await sessionTab.click()
      await wait(logs, '当前没有打开的会话。')
      assert.equal(await tools.isVisible(), false, 'a new chat does not display the previous chat’s tool records')
      await close.click()

      await button(page, title).click()
      await heading.filter({ hasText: title }).waitFor()
      await openLogs(page)
      await sessionTab.click()
      await wait(tools, 'README.md')
      await wait(tools, 'other.txt')
      await close.click()

      await send(page, '慢速回复用于检查当前回合')
      await wait(page.locator('.assistant'), '正在逐字输出')
      await openLogs(page)
      await sessionTab.click()
      const activeRound = logs.getByRole('region', { name: '当前回合', exact: true })
      await wait(activeRound, '运行中')
      await activeRound.getByText(/\d+\.\d 秒/).waitFor()
      await close.click()
      await button(page, '停止本轮').click()
      await wait(page, '已停止')
      await button(page, '发送消息').waitFor()
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })

  test('Windows Electron reopens a run timeline with model and tool steps', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-run-trace-'))
    const isolatedHome = path.join(temp, 'home')
    const profile = path.join(temp, 'profile')
    const workspace = path.join(temp, '回合时间线样例')
    const question = '请读取 README.md 的标题'
    const fixture = await modelFixture()
    let app

    async function openRound(round) {
      await round.waitFor()
      if (!(await round.evaluate(node => node.open))) await round.locator('summary').first().click()
      const steps = round.getByRole('list', { name: '执行步骤', exact: true })
      await steps.waitFor()
      return steps
    }

    try {
      await fs.mkdir(isolatedHome)
      await fixtureWorkspace(workspace, fixture.port)
      await fs.unlink(path.join(workspace, 'other.txt'))
      const environment = { USERPROFILE: isolatedHome, HOME: isolatedHome }
      let opened = await pilot(profile, environment)
      app = opened.app
      let { page } = opened
      await pick(app, page, workspace)
      await send(page, question)
      await wait(page.locator('.assistant'), '当前标题是「青禾工具」。')
      await button(page, '发送消息').waitFor()
      let logs = await openLogs(page)
      let rounds = logs.getByRole('list', { name: '回合列表', exact: true })
      const firstRound = rounds.locator('[data-run-id]').first()
      let steps = await openRound(firstRound)
      const successfulId = await firstRound.getAttribute('data-run-id')
      assert.match(successfulId, /^[0-9a-f]{32}$/)
      for (const label of ['模型请求', 'README.md', 'other.txt', '模型续答']) await wait(steps, label)
      const execution = await steps.innerText()
      assert.ok(execution.indexOf('模型请求') < execution.indexOf('read_file'))
      assert.ok(execution.lastIndexOf('read_file') < execution.indexOf('模型续答'))
      const stepRows = await steps.locator('.trace-step').all()
      assert.equal(stepRows.length, 4)
      for (const step of stepRows) assert.match(await step.innerText(), /耗时\s+\d[\d,]*\s*ms/)
      const fileFailure = steps.getByRole('listitem').filter({ hasText: 'other.txt' })
      assert.match(await fileFailure.innerText(), /失败/)
      assert.doesNotMatch(execution, /fixture-token-secret/)
      await button(settingsFor(page), '关闭设置').click()

      await send(page, '验证首请求失败')
      await page.locator('.notice').filter({ hasText: '模型请求失败' }).first().waitFor()
      await button(page, '发送消息').waitFor()
      logs = await openLogs(page)
      rounds = logs.getByRole('list', { name: '回合列表', exact: true })
      const failedRound = rounds.locator('[data-run-id]').first()
      steps = await openRound(failedRound)
      const failedId = await failedRound.getAttribute('data-run-id')
      assert.match(failedId, /^[0-9a-f]{32}$/)
      assert.notEqual(failedId, successfulId)
      await wait(steps, '模型请求')
      await steps.getByText(/错误阶段/).waitFor()
      assert.match(await steps.innerText(), /耗时\s+\d[\d,]*\s*ms/)
      assert.doesNotMatch(await steps.innerText(), /fixture-token-secret/)

      await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      app = undefined
      opened = await pilot(profile, environment)
      app = opened.app
      page = opened.page
      await button(page, question).click()
      logs = await openLogs(page)
      rounds = logs.getByRole('list', { name: '回合列表', exact: true })
      steps = await openRound(rounds.locator(`[data-run-id="${successfulId}"]`))
      await wait(steps, '模型续答')
      await wait(steps, 'other.txt')
      steps = await openRound(rounds.locator(`[data-run-id="${failedId}"]`))
      await steps.getByText(/错误阶段/).waitFor()

      const screenshots = process.env.ZHISWAY_DESKTOP_SCREENSHOTS
      if (screenshots) {
        await rounds.locator(`[data-run-id="${failedId}"] summary`).first().click()
        await page.screenshot({ path: path.join(screenshots, '运行日志-回合时间线.png') })
      }
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
