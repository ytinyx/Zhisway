const assert = require('node:assert/strict')
const { test } = require('node:test')
const { execFile } = require('node:child_process')
const { promisify } = require('node:util')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { modelFixture } = require('./model_fixture.cjs')

const git = (cwd, ...args) => promisify(execFile)('git', args, { cwd, windowsHide: true })

module.exports = ({ button, fixtureWorkspace, pick, pilot, send, wait }) => {
  test('Windows Electron creates a team, delegates to a member, and shares tasks and mail', {
    timeout: 60000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-team-test-'))
    const workspace = path.join(temp, 'workspace')
    const profile = path.join(temp, 'desktop')
    const home = path.join(temp, 'home')
    const fixture = await modelFixture()
    let app, page
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      await fs.writeFile(path.join(workspace, '.gitignore'), '.zhisway/\n')
      await git(workspace, 'init')
      await git(workspace, 'add', '--', '.gitignore', 'README.md', 'other.txt')
      await git(workspace, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-m', 'Initial')
      ;({ app, page } = await pilot(profile, { USERPROFILE: home, HOME: home }))
      const entry = button(page, '团队协作')
      const dialog = page.getByRole('dialog', { name: '团队协作', exact: true })
      const tab = name => dialog.getByRole('tab', { name, exact: true })
      await entry.click({ timeout: 4000 })
      await wait(dialog, '打开工作区并选择一条会话后，可以建立团队。')
      await button(dialog, '关闭团队协作').click()
      await pick(app, page, workspace)
      await send(page, '开始团队演示。')
      await wait(page.locator('.assistant'), '收到。 可以继续。')
      await button(page, '发送消息').waitFor()
      const draft = page.getByRole('textbox', { name: '输入消息' })
      const unsent = '这条草稿还没有发送。'
      await draft.fill(unsent)

      await entry.click()
      await dialog.getByLabel('团队名称', { exact: true }).fill('review-crew')
      await button(dialog, '建立团队').click()
      await wait(dialog, 'review-crew')

      await dialog.getByLabel('队员名称', { exact: true }).fill('reviewer')
      await dialog.getByLabel('角色', { exact: true }).selectOption('explore')
      const work = '调查当前项目。'
      await dialog.getByLabel('队员任务', { exact: true }).fill(work)
      await button(dialog, '派遣队员').click()
      await wait(dialog, 'reviewer')
      await tab('邮箱').click()
      await wait(dialog, '收到。 可以继续。')
      assert.ok(fixture.requests.some(request => request.messages.some(message => message.content.includes(work))))

      await tab('任务板').click()
      await dialog.getByLabel('任务标题', { exact: true }).fill('核对团队入口')
      await button(dialog, '添加任务').click()
      await wait(dialog, '核对团队入口')
      await dialog.getByLabel('核对团队入口的状态', { exact: true }).selectOption('completed')
      await wait(dialog, '已保存任务状态。')
      assert.equal(await dialog.getByLabel('核对团队入口的状态', { exact: true }).inputValue(), 'completed')

      await button(dialog, '暂停团队').click()
      await button(dialog, '接管团队 review-crew').click()
      await tab('任务板').click()
      assert.equal(await dialog.getByLabel('核对团队入口的状态', { exact: true }).inputValue(), 'completed')

      await button(dialog, '关闭团队协作').click()
      assert.equal(await entry.evaluate(element => element === document.activeElement), true)
      const wakeRequests = () => fixture.requests.filter(({ messages }) => messages
        .findLast(message => message.role === 'user' && !String(message.content).startsWith('<system-reminder>'))
        ?.content.startsWith('团队更新 · '))
      await new Promise(resolve => setTimeout(resolve, 1800))
      assert.equal(wakeRequests().length, 0, 'a visible session with an unsent draft stays idle')
      assert.equal(await draft.inputValue(), unsent)

      await app.evaluate(() => {
        const originalFetch = globalThis.fetch
        const faults = globalThis.teamWakeFaults = { response: false, recovery: false }
        let recoveryUrl
        globalThis.fetch = async (url, options) => {
          if (!faults.recovery && url === recoveryUrl && options?.method === 'GET') {
            faults.recovery = true
            globalThis.fetch = originalFetch
            throw new Error('Simulated first session recovery failure')
          }
          const response = await originalFetch(url, options)
          if (!faults.response && response.ok && String(url).endsWith('/team/wake') &&
              JSON.parse(options.body).allow_start && (await response.clone().json()).session) {
            faults.response = true
            recoveryUrl = url.slice(0, -'/team/wake'.length)
            throw new Error('Simulated lost response after the wake was accepted')
          }
          return response
        }
      })
      await draft.fill('')
      await page.locator('.notice').filter({ hasText: '团队更新 · ' }).waitFor()
      await page.locator('.assistant').filter({ hasText: '收到。 可以继续。' }).nth(1).waitFor()
      await button(page, '发送消息').waitFor()
      assert.deepEqual(await app.evaluate(() => globalThis.teamWakeFaults), { response: true, recovery: true })
      assert.equal(wakeRequests().length, 1, 'clearing the draft lets the Lead consume the queued report once')
      assert.equal(await draft.inputValue(), '')
    } catch (error) {
      if (page) {
        console.error('团队协作测试界面', (await page.locator('body').innerText()).slice(-1600))
        console.error('请求数', fixture.requests.length)
        const state = page.evaluate(async () => {
          const runtime = await window.zhisway.runtime()
          const active = runtime.ok ? runtime.value.active : null
          if (!active) return null
          const result = await window.zhisway.getRun(active.workspace_id, active.session_id, active.run_id)
          return result.ok ? { status: result.value.status, message: result.value.message, timeline: result.value.timeline.map(item => item.type) } : { error: result.message }
        }).catch(() => null)
        console.error('运行快照', await Promise.race([state, new Promise(resolve => setTimeout(resolve, 2200, '本机服务未响应'))]))
      }
      throw error
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
