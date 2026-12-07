const assert = require('node:assert/strict')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const { createServer } = require('node:http')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setTimeout: delay } = require('node:timers/promises')

const prompt = '查看本次模型统计'
const answer = '会话统计样例已完成。'
const screenshots = process.env.ZHISWAY_DESKTOP_SCREENSHOTS

async function usageFixture() {
  const requests = []
  const server = createServer(async (request, response) => {
    if (request.method !== 'POST' || request.url !== '/v1/chat/completions') {
      response.writeHead(404).end()
      return
    }
    let body = ''
    for await (const chunk of request) body += chunk
    const completion = JSON.parse(body)
    requests.push(completion)
    const { model } = completion
    const send = payload => response.write('data: ' + JSON.stringify({
      id: 'usage-fixture', object: 'chat.completion.chunk', created: 1, model, ...payload,
    }) + '\n\n')
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    send({ choices: [{ index: 0, delta: { role: 'assistant', content: answer }, finish_reason: null }] })
    await delay(125)
    if (response.destroyed) return
    send({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] })
    send({ choices: [], usage: {
      prompt_tokens: 3460, completion_tokens: 125, total_tokens: 3585,
      prompt_tokens_details: { cached_tokens: 2180 },
    } })
    response.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return {
    requests,
    port: server.address().port,
    close() {
      server.closeAllConnections()
      return new Promise(resolve => server.close(resolve))
    },
  }
}

module.exports = function registerConversationUsageCase({ button, fixtureWorkspace, pick, pilot, wait }) {
  test('Windows Electron fits conversation usage inside the composer and restores it after restart', {
    timeout: 45000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-conversation-usage-'))
    const workspace = path.join(temp, '统计样例')
    const profile = path.join(temp, 'profile')
    const fixture = await usageFixture()
    let app, page
    try {
      await fixtureWorkspace(workspace, fixture.port)
      await fs.appendFile(path.join(workspace, '.zhisway', 'config.yaml'), '    context_window: 1000000\n')
      ;({ app, page } = await pilot(profile))
      await pick(app, page, workspace)
      await page.getByRole('textbox', { name: '输入消息' }).fill(prompt)
      await button(page, '发送消息').click()
      await wait(page, answer)

      const composer = page.getByRole('form', { name: '输入区' })
      const summary = composer.getByRole('region', { name: '会话统计' })
      const checkSummary = async () => {
        const summary = page.getByRole('form', { name: '输入区' }).getByRole('region', { name: '会话统计' })
        assert.equal(await summary.count(), 1, 'usage belongs inside the composer')
        await summary.getByText('3.6K tok', { exact: false }).first().waitFor()
        const text = await summary.innerText()
        assert.match(text, /1 轮/)
        assert.match(text, /\d[\d,.]* tok\/s/)
        assert.match(text, /63%/)
        assert.match(text, /0\.346%/)
      }
      await checkSummary()
      const inline = await summary.evaluate(element => {
        const [first, ...rest] = element.querySelectorAll('button')
        const send = element.closest('form').querySelector('.send')
        const center = node => {
          const { top, height } = node.getBoundingClientRect()
          return top + height / 2
        }
        return {
          oneRow: rest.every(button => Math.abs(center(button) - center(first)) < 1),
          offset: Math.round(center(first) - center(send)),
          fontSize: getComputedStyle(first).fontSize,
          iconWidth: first.querySelector('svg').getBoundingClientRect().width,
        }
      })
      assert.deepEqual(inline, { oneRow: true, offset: 2, fontSize: '11px', iconWidth: 13 })
      if (screenshots) await composer.screenshot({ path: path.join(screenshots, '输入框内统计.png') })

      const input = page.getByRole('textbox', { name: '输入消息' })
      const draft = '打开明细时保留这段草稿'
      const requestsBeforeDetails = fixture.requests.length
      await input.fill(draft)
      await button(page, '会话统计明细').press('Enter')
      const activity = page.getByRole('dialog', { name: '会话统计', exact: true })
      await activity.waitFor()
      assert.match(await activity.innerText(), /上次请求模型\s+fixture-0/)
      await page.keyboard.press('Escape')
      await activity.waitFor({ state: 'hidden' })

      await button(page, 'Token 用量明细').click()
      const details = page.getByRole('dialog', { name: 'Token 用量', exact: true })
      await details.waitFor()
      assert.match(await details.innerText(), /缓存读取\s+2,180 tok/)
      if (screenshots) await details.screenshot({ path: path.join(screenshots, '会话统计明细.png') })
      await page.keyboard.press('Escape')
      await details.waitFor({ state: 'hidden' })

      await button(page, '上下文占用明细').click()
      const context = page.getByRole('dialog', { name: '上下文窗口', exact: true })
      await context.waitFor()
      assert.match(await context.innerText(), /已用 0\.346%[\s\S]*应用窗口 1,000,000 tok/)
      if (screenshots) await context.screenshot({ path: path.join(screenshots, '上下文占用明细.png') })
      await page.keyboard.press('Escape')
      await context.waitFor({ state: 'hidden' })
      assert.equal(await input.inputValue(), draft)
      assert.equal(fixture.requests.length, requestsBeforeDetails, 'opening stats does not submit the draft')
      await input.fill('')

      const widthHandle = page.getByRole('separator', { name: '调整聊天内容宽度（右侧）', exact: true })
      await page.mouse.move(2, 2)
      await widthHandle.press('Home')
      assert.equal(await summary.isVisible(), false, 'hide usage at the minimum chat width')
      assert.equal(await input.isVisible(), true, 'the composer remains available')
      await widthHandle.press('Shift+ArrowRight')
      await summary.waitFor()
      const narrowLayout = await summary.evaluate(region => {
        const { left, right, top } = region.getBoundingClientRect()
        const sendBottom = region.closest('form').querySelector('.send').getBoundingClientRect().bottom
        const groups = region.querySelector('.usage-groups')
        const boxes = Array.from(groups.querySelectorAll('button'), button => button.getBoundingClientRect())
        return {
          belowControls: top >= sendBottom,
          oneRow: boxes.every(box => Math.abs(box.top - boxes[0].top) < 1),
          fullyVisible: groups.scrollWidth <= groups.clientWidth
            && boxes.every(box => box.left >= left - 1 && box.right <= right + 1),
          fontSize: getComputedStyle(groups.querySelector('button')).fontSize,
        }
      })
      assert.deepEqual(narrowLayout, { belowControls: true, oneRow: true, fullyVisible: true, fontSize: '10.5px' })
      await checkSummary()
      if (screenshots) await composer.screenshot({ path: path.join(screenshots, '窄窗单行统计.png') })

      await button(page, 'Token 用量明细').click()
      await details.waitFor()
      assert.match(await details.innerText(), /缓存命中\s+63%/)
      await widthHandle.press('Home')
      await summary.waitFor({ state: 'hidden' })
      await details.waitFor({ state: 'hidden' })
      await widthHandle.press('Shift+ArrowRight')
      await checkSummary()
      assert.equal(await details.isVisible(), false, 'widening restores only the summary')

      const close = app.waitForEvent('close')
      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close())
      await close
      ;({ app, page } = await pilot(profile))
      await wait(page, answer)
      await checkSummary()

      await button(page, '在统计样例新建会话').click()
      assert.equal(await page.getByRole('region', { name: '会话统计' }).count(), 0)
    } finally {
      await fixture.close()
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}

module.exports.usageFixture = usageFixture
