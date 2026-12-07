const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { modelFixture } = require('./model_fixture.cjs')

async function addSkill(workspace, name, description, body = '检查当前工作区。') {
  const directory = path.join(workspace, '.zhisway', 'skills', name)
  await fs.mkdir(directory, { recursive: true })
  await fs.writeFile(path.join(directory, 'SKILL.md'),
    `---\nname: ${name}\ndescription: ${description}\n---\n${body}\n`)
}

module.exports = ({ fixtureWorkspace, pick, pilot, wait }) => {
  test('Windows Electron groups slash commands and completes skills for the active workspace', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-slash-skill-'))
    const home = path.join(temp, 'home')
    const workspace = path.join(temp, '发布项目')
    const otherWorkspace = path.join(temp, '核对项目')
    const fixture = await modelFixture()
    let app
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      await fixtureWorkspace(otherWorkspace, fixture.port)
      await addSkill(workspace, 'slash-demo-archive', '归档此工作区的版本记录')
      await addSkill(workspace, 'slash-demo-publish', '检查此工作区的发布条件',
        '发布指令样例：$ARGUMENTS')
      await addSkill(otherWorkspace, 'slash-demo-verify', '核对另一个工作区')
      const opened = await pilot(path.join(temp, 'profile'), { USERPROFILE: home, HOME: home })
      app = opened.app
      const page = opened.page
      await pick(app, page, workspace)

      const input = page.getByRole('textbox', { name: '输入消息', exact: true })
      const list = page.getByRole('listbox', { name: '可用命令和技能', exact: true })
      const builtins = list.getByRole('group', { name: '内置命令', exact: true })
      const skills = list.getByRole('group', { name: 'Skill', exact: true })
      const skill = name => list.getByRole('option').filter({ has: page.getByText('/' + name, { exact: true }) })
      const focused = () => input.evaluate(node => node === document.activeElement)

      await input.fill('/')
      for (const name of ['compact', 'commit', 'review', 'test', 'slash-demo-archive', 'slash-demo-publish']) {
        await skill(name).waitFor()
      }
      await wait(skill('slash-demo-publish'), '检查此工作区的发布条件')
      assert.equal(await list.getByRole('group').count(), 2, 'the slash menu exposes both groups')
      assert.equal(await list.getByRole('group').first().and(builtins).count(), 1)
      assert.equal(await builtins.getByRole('option').count(), 4)
      assert.equal(await builtins.getByRole('option').and(skill('compact')).count(), 1)
      for (const name of ['commit', 'review', 'test', 'slash-demo-archive', 'slash-demo-publish']) {
        assert.equal(await skills.getByRole('option').and(skill(name)).count(), 1)
      }
      assert.equal(await list.getByRole('option').first().and(skill('compact')).count(), 1)
      assert.equal(await skill('compact').getAttribute('aria-selected'), 'true')
      for (let index = 0; index < 4; index++) await input.press('ArrowDown')
      assert.equal(await skills.getByRole('option').first().getAttribute('aria-selected'), 'true')
      await input.press('ArrowUp')
      assert.equal(await skill('resume').getAttribute('aria-selected'), 'true')
      for (let index = 0; index < 3; index++) await input.press('ArrowUp')
      assert.equal(await skill('compact').getAttribute('aria-selected'), 'true')

      await input.fill('/compac')
      assert.equal(await builtins.getByRole('option').and(skill('compact')).count(), 1)
      assert.equal(await skills.count(), 0)

      await input.fill('/slash-demo-')
      assert.equal(await skill('commit').count(), 0)
      assert.equal(await skill('compact').count(), 0)
      assert.equal(await builtins.count(), 0)
      assert.equal(await list.getByRole('option').count(), 2)
      assert.equal(await skills.getByRole('option').count(), 2)
      assert.equal(await skill('slash-demo-archive').getAttribute('aria-selected'), 'true')
      await input.press('ArrowDown')
      assert.equal(await skill('slash-demo-publish').getAttribute('aria-selected'), 'true')
      await input.press('Enter')
      await list.waitFor({ state: 'hidden' })
      assert.equal(await input.inputValue(), '/slash-demo-publish ')
      assert.equal(await focused(), true)

      await input.fill('/slash-demo-a')
      await skill('slash-demo-archive').waitFor()
      await input.press('Tab')
      await list.waitFor({ state: 'hidden' })
      assert.equal(await input.inputValue(), '/slash-demo-archive ')
      assert.equal(await focused(), true)

      await input.fill('/slash-demo-')
      await list.waitFor()
      await input.press('Escape')
      await list.waitFor({ state: 'hidden' })
      assert.equal(await input.inputValue(), '/slash-demo-')
      assert.equal(await focused(), true)

      await input.fill('查阅 /slash-demo-')
      assert.equal(await list.isVisible(), false)
      await input.fill('/slash-demo-p')
      await skill('slash-demo-publish').click()
      await list.waitFor({ state: 'hidden' })
      assert.equal(await input.inputValue(), '/slash-demo-publish ')
      assert.equal(await focused(), true)
      assert.equal(fixture.requests.length, 0, 'choosing the command keeps it in the draft')

      await input.press('End')
      await page.keyboard.insertText('双引号参数 "青禾 版本"')
      await input.press('Enter')
      const command = '/slash-demo-publish 双引号参数 "青禾 版本"'
      await wait(page.locator('.user'), command)
      await wait(page.locator('.assistant'), '收到。 可以继续。')
      assert.equal(fixture.requests.length, 1)
      const messages = fixture.requests[0].messages
      assert.ok(messages.some(message => message.role === 'user' && message.content === command))
      assert.match(messages.find(message => message.role === 'system')?.content ?? '',
        /发布指令样例：双引号参数 "青禾 版本"/u,
        'the model receives the selected skill body with the arguments substituted')

      await input.fill('/')
      await skill('slash-demo-publish').waitFor()
      await pick(app, page, otherWorkspace)
      await page.locator('.active-heading').filter({ hasText: '核对项目' }).waitFor()
      await input.fill('/')
      await skill('slash-demo-verify').waitFor()
      assert.equal(await skill('slash-demo-publish').count(), 0)
      assert.equal(await skill('slash-demo-archive').count(), 0)
      await skill('commit').waitFor()
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
