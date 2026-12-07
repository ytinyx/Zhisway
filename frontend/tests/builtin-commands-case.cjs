const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { usageFixture } = require('./conversation-usage-case.cjs')

module.exports = ({ button, fixtureWorkspace, pick, pilot, send, wait }) => {
  test('Windows Electron shows status, starts a new chat, and resumes a saved chat through built-in commands', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-builtin-commands-'))
    const home = path.join(temp, 'home')
    const workspace = path.join(temp, '命令验证项目')
    const otherWorkspace = path.join(temp, '隔离验证项目')
    const firstPrompt = '验收记录：第一份交接'
    const secondPrompt = '验收记录：第二份交接'
    const otherPrompt = '另一项目的交接'
    const answer = '会话统计样例已完成。'
    const fixture = await usageFixture()
    let app
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      await fixtureWorkspace(otherWorkspace, fixture.port)
      await fs.appendFile(path.join(workspace, '.zhisway', 'config.yaml'), '    context_window: 1000000\n')
      const opened = await pilot(path.join(temp, 'profile'), { USERPROFILE: home, HOME: home })
      app = opened.app
      const page = opened.page
      await pick(app, page, workspace)

      const input = page.getByRole('textbox', { name: '输入消息', exact: true })
      const menu = page.getByRole('listbox', { name: '可用命令和技能', exact: true })
      const builtins = menu.getByRole('group', { name: '内置命令', exact: true })
      const option = name => builtins.getByRole('option').filter({ has: page.getByText(name, { exact: true }) })
      const transcript = page.locator('.messages')
      const heading = page.locator('.active-heading')
      const status = page.getByRole('dialog', { name: '会话状态', exact: true })
      const resume = page.getByRole('dialog', { name: '恢复会话', exact: true })
      const search = resume.getByRole('combobox', { name: '筛选会话', exact: true })
      const session = title => resume.getByRole('option', { name: title, exact: true })
      const runPrompt = async prompt => {
        await send(page, prompt)
        await wait(transcript.locator('.assistant'), answer)
        await button(page, '发送消息').waitFor()
        await heading.filter({ hasText: prompt }).waitFor()
      }

      await input.fill('/')
      await builtins.waitFor()
      assert.equal(await builtins.getByRole('option').count(), 4)
      for (const command of ['/compact', '/clear', '/status', '/resume']) {
        assert.equal(await option(command).count(), 1, `${command} appears in the built-in group`)
      }

      await send(page, '/resume')
      await wait(resume, '当前工作区没有未归档的会话。')
      await search.press('Escape')
      await resume.waitFor({ state: 'hidden' })
      assert.equal(await fixture.requests.length, 0)

      await button(page, '默认权限，下一轮权限模式').click()
      await page.getByRole('menuitemradio', { name: '接受编辑', exact: true }).click()
      await runPrompt(firstPrompt)
      const oldSession = page.getByRole('button', { name: firstPrompt, exact: true })
      await oldSession.waitFor()
      const sessions = path.join(workspace, '.zhisway', 'sessions')
      const archives = await Array.fromAsync(fs.glob('*/conversation.jsonl', { cwd: sessions }))
      assert.equal(archives.length, 1)
      const archive = path.join(sessions, archives[0])
      const oldArchive = await fs.readFile(archive, 'utf8')
      assert.match(oldArchive, new RegExp(firstPrompt, 'u'))
      assert.equal(fixture.requests.length, 1)

      await input.fill('/')
      await option('/status').click()
      await menu.waitFor({ state: 'hidden' })
      assert.equal((await input.inputValue()).trim(), '/status')
      assert.equal(await status.count(), 0, 'choosing the command keeps it in the draft')
      await input.press('Enter')
      await status.waitFor()
      const reported = await status.innerText()
      assert.match(reported, /模型\s+[^\r\n]*fixture-0/u)
      assert.match(reported, /权限模式\s+接受编辑/u)
      assert.match(reported, /运行状态\s+空闲/u)
      assert.ok(reported.includes(workspace), 'status shows the actual execution directory')
      assert.match(reported, /累计输入 Token\s+3,?460/u)
      assert.match(reported, /累计输出 Token\s+125/u)
      assert.match(reported, /上次上下文占用\s+[^\r\n]*0\.346%/u)
      await page.keyboard.press('Escape')
      await status.waitFor({ state: 'hidden' })
      assert.deepEqual(await transcript.locator('.user').allTextContents(), [firstPrompt])
      assert.equal(fixture.requests.length, 1)

      await send(page, '/s extra')
      await page.getByRole('status').filter({ hasText: '用法 /status（无需参数）。' }).waitFor()
      assert.equal(fixture.requests.length, 1)

      await send(page, '/clear')
      await heading.filter({ hasText: '新会话' }).waitFor()
      await oldSession.waitFor()
      assert.equal(await transcript.locator('.user').count(), 0)
      assert.equal(await fs.readFile(archive, 'utf8'), oldArchive)
      assert.equal(fixture.requests.length, 1)

      await send(page, '/s')
      await wait(status, '待记录')
      await page.keyboard.press('Escape')
      await status.waitFor({ state: 'hidden' })
      assert.equal(fixture.requests.length, 1)

      await runPrompt(secondPrompt)
      await pick(app, page, otherWorkspace)
      await heading.filter({ hasText: path.basename(otherWorkspace) }).waitFor()
      await runPrompt(otherPrompt)
      const workspaceHeader = button(page, path.basename(workspace))
      if (await workspaceHeader.getAttribute('aria-expanded') !== 'true') await workspaceHeader.click()
      await button(page, secondPrompt).click()
      await heading.filter({ hasText: secondPrompt }).waitFor()

      await send(page, '/resume')
      await resume.waitFor()
      await session(firstPrompt).waitFor()
      await session(secondPrompt).waitFor()
      assert.equal(await session(otherPrompt).count(), 0)
      const selected = resume.getByRole('option', { selected: true })
      const initiallySelected = await selected.innerText()
      await search.press('ArrowDown')
      assert.notEqual(await selected.innerText(), initiallySelected)
      await search.fill('第一份')
      await session(secondPrompt).waitFor({ state: 'hidden' })
      assert.equal(await session(firstPrompt).getAttribute('aria-selected'), 'true')
      await search.press('Enter')
      await resume.waitFor({ state: 'hidden' })
      await heading.filter({ hasText: firstPrompt }).waitFor()
      await wait(transcript.locator('.assistant'), answer)
      assert.deepEqual(await transcript.locator('.user').allTextContents(), [firstPrompt])
      assert.equal(await fs.readFile(archive, 'utf8'), oldArchive)
      assert.equal(fixture.requests.length, 3)
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
