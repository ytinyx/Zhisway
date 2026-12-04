const assert = require('node:assert/strict')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const { createServer } = require('node:http')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setTimeout: delay } = require('node:timers/promises')

const prompt = '验证本轮连续计时'
const answer = '本轮计时验证完成。'
const clockSelector = 'time[data-round-clock]'

async function modelFixture(file) {
  const beforeTool = Promise.withResolvers()
  const beforeAnswer = Promise.withResolvers()
  const server = createServer(async (request, response) => {
    if (request.method !== 'POST' || request.url !== '/v1/chat/completions') {
      response.writeHead(404).end()
      return
    }
    let body = ''
    for await (const chunk of request) body += chunk
    const { messages, model } = JSON.parse(body)
    const consultedTool = messages.some(message => message.role === 'tool')
    const send = (delta, finish_reason = null) => response.write('data: ' + JSON.stringify({
      id: 'round-clock-fixture', object: 'chat.completion.chunk', created: 1, model,
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n')
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    send({ role: 'assistant' })
    await (consultedTool ? beforeAnswer.promise : beforeTool.promise)
    if (response.destroyed) return
    if (consultedTool) {
      send({ content: answer })
      send({}, 'stop')
    } else {
      send({ tool_calls: [{
        id: 'clock-write', index: 0, type: 'function',
        function: { name: 'write_file', arguments: JSON.stringify({ path: file, content: 'clock test' }) },
      }] })
      send({}, 'tool_calls')
    }
    response.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return {
    beforeTool, beforeAnswer, port: server.address().port,
    close() {
      beforeTool.resolve()
      beforeAnswer.resolve()
      server.closeAllConnections()
      return new Promise(resolve => server.close(resolve))
    },
  }
}

const elapsed = clock => clock.evaluate(element => Number(element.dataset.elapsedMs))

async function waitForAdvance(page, previous) {
  await page.waitForFunction(
    ({ selector, minimum }) => Number(document.querySelector(selector)?.dataset.elapsedMs) >= minimum,
    { selector: clockSelector, minimum: previous + 250 },
  )
}

module.exports = function registerRoundClockCase({ button, fixtureWorkspace, pick, pilot, send, wait }) {
  test('Windows Electron keeps one clock through model wait, approval, and completion', {
    timeout: 45000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-round-clock-'))
    const workspace = path.join(temp, '计时测试')
    const file = path.join(workspace, 'round-clock.txt')
    const fixture = await modelFixture(file)
    let app, page
    try {
      await fixtureWorkspace(workspace, fixture.port)
      ;({ app, page } = await pilot(path.join(temp, 'profile')))
      await pick(app, page, workspace)
      const clock = page.locator(clockSelector)
      assert.equal(await clock.count(), 0, 'an empty draft has no round timer')
      await send(page, prompt)
      await clock.waitFor()
      assert.equal(await clock.count(), 1)
      await waitForAdvance(page, await elapsed(clock))
      const beforeApproval = await elapsed(clock)

      fixture.beforeTool.resolve()
      await button(page, '允许本次').waitFor()
      assert.equal(await clock.count(), 1)
      assert.ok(await elapsed(clock) >= beforeApproval, 'requesting a tool keeps the same clock')
      const waitingForApproval = await elapsed(clock)
      await waitForAdvance(page, waitingForApproval)

      await page.reload()
      await button(page, '允许本次').waitFor()
      await clock.waitFor()
      assert.equal(await clock.count(), 1)
      assert.ok(await elapsed(clock) >= waitingForApproval, 'reopening the renderer preserves elapsed time')
      await button(page, '允许本次').click()
      await button(page, '允许本次').waitFor({ state: 'hidden' })
      await waitForAdvance(page, await elapsed(clock))
      fixture.beforeAnswer.resolve()

      await wait(page, answer)
      await page.getByText(/响应耗时/).first().waitFor()
      assert.equal(await clock.count(), 1)
      const finished = await elapsed(clock)
      assert.ok(finished >= waitingForApproval + 250, 'completion keeps time spent waiting for approval')
      await delay(1300)
      assert.equal(await elapsed(clock), finished, 'completed time no longer advances')
      const receipt = page.locator('.tool[data-call-id="clock-write"] .tool-toggle')
      const label = await receipt.innerText()
      assert.match(label, /写入.*round-clock\.txt/s)
      assert.equal(label.includes(file), false, 'an ordinary tool row shows a short target')
      assert.equal(await fs.readFile(file, 'utf8'), 'clock test')
    } finally {
      await fixture.close()
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}
