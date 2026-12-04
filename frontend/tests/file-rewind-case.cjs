const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { modelFixture } = require('./model_fixture.cjs')

module.exports = function registerFileRewindCase({ button, fixtureWorkspace, openChanges, pick, pilot, send, wait }) {
  test('Windows Electron previews and applies a file-only checkpoint rewind', {
    timeout: 40000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-file-rewind-'))
    const workspace = path.join(temp, '回退样例')
    const profile = path.join(temp, 'profile')
    const model = await modelFixture()
    const readme = path.join(workspace, 'README.md')
    const created = path.join(workspace, 'permission-mode.txt')
    const editPrompt = '替换 README 标题并验证文件回退'
    const writePrompt = '权限验证 默认权限'
    let app, page
    try {
      await fixtureWorkspace(workspace, model.port)
      const original = await fs.readFile(readme)
      ;({ app, page } = await pilot(profile))
      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1200, 760))
      await pick(app, page, workspace)
      await page.getByRole('form', { name: '输入区' }).waitFor()

      for (const [prompt, target, reply] of [
        [editPrompt, '修改 README.md', '已处理 README.md。'],
        [writePrompt, '写入 permission-mode.txt', '权限样例完成。'],
      ]) {
        await send(page, prompt)
        const approval = page.getByRole('region', { name: '当前审批' })
        await wait(approval, target)
        await button(approval, '允许本次').click()
        await wait(page, reply)
        await button(page, '发送消息').waitFor()
      }

      const edited = await fs.readFile(readme)
      assert.match(edited.toString('utf8'), /^# 青禾项目/)
      assert.equal(await fs.readFile(created, 'utf8'), writePrompt)
      const requestCount = model.requests.length

      async function previewFirstCheckpoint() {
        await openChanges(page)
        await button(page, '回退文件').click()
        const dialog = page.getByRole('dialog', { name: '回退文件', exact: true })
        const checkpoints = dialog.getByRole('combobox', { name: '检查点', exact: true })
        const first = checkpoints.getByRole('option', { name: /替换 README 标题并验证文件回退/ })
        const value = await first.getAttribute('value')
        assert.ok(value, 'the first approved turn has a saved checkpoint')
        await checkpoints.selectOption(value)
        await button(dialog, '预览回退').click()
        await wait(dialog, 'README.md')
        await wait(dialog, 'permission-mode.txt')
        await wait(dialog, '恢复')
        await wait(dialog, '移除')
        return dialog
      }

      const cancelled = await previewFirstCheckpoint()
      await button(cancelled, '取消').click()
      await cancelled.waitFor({ state: 'hidden' })
      assert.deepEqual(await fs.readFile(readme), edited)
      assert.equal(await fs.readFile(created, 'utf8'), writePrompt)

      const close = app.waitForEvent('close')
      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
      await close
      ;({ app, page } = await pilot(profile))
      await wait(page, '权限样例完成。')

      const confirmed = await previewFirstCheckpoint()
      await button(confirmed, '确认回退').click()
      await confirmed.waitFor({ state: 'hidden' })
      await wait(page, '已回退文件改动。')
      assert.deepEqual(await fs.readFile(readme), original)
      await assert.rejects(fs.access(created), { code: 'ENOENT' })
      await wait(page, '已处理 README.md。')
      await wait(page, '权限样例完成。')
      assert.equal(model.requests.length, requestCount, 'file-only rewind does not start a model turn')
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      model.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
