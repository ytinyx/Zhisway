const assert = require('node:assert/strict')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const { createServer } = require('node:http')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { startThinkingDesktop } = require('./thinking-case.cjs')

const prompt = '验证分段处理过程和 Markdown 排版'
const firstLine = '先核对工作区。'
const firstDetail = '准备写入用于验收的单行文本。'
const secondLine = '再整理文件结果。'
const secondDetail = '接下来会给出带代码和表格的正文。'
const firstThought = `\n${firstLine}\n${firstDetail}`
const secondThought = `\n${secondLine}\n${secondDetail}`
const rawHtml = '<strong data-layout-raw>原始标签</strong>'
const approvalFile = 'chat-layout-proof.txt'
const approvalText = '布局审批成功。\n'
const answer = [
  '## 排版样例',
  '',
  '第一行说明。',
  '第二行说明。',
  '',
  '- 使用 `chat-layout-proof.txt`',
  '- 查看处理过程',
  '',
  '> 文件写入后再生成回复。',
  '',
  '```javascript',
  `const layout = '${'code'.repeat(45)}';`,
  '```',
  '',
  '| 文件 | 操作 | 状态 | 编码 | 结果 | 总行数 | 审批方式 | 工作区 | 预览 |',
  '| --- | --- | --- | --- | --- | --- | --- | --- | --- |',
  '| chat-layout-proof.txt | 写入 | 已完成 | UTF-8 | 已保存 | 1 | 允许本次 | 聊天排版样例 | 布局审批成功。 |',
  '',
  rawHtml,
  '',
  '[示例链接](https://example.invalid/text) ![示例图片](https://example.invalid/picture.png)',
].join('\n')

async function layoutFixture({ responseText = answer } = {}) {
  const beforeTool = Promise.withResolvers()
  const beforeAnswer = Promise.withResolvers()
  const server = createServer(async (request, response) => {
    if (request.method !== 'POST') {
      response.writeHead(404).end()
      return
    }
    let raw = ''
    for await (const chunk of request) raw += chunk
    const { messages, model } = JSON.parse(raw)
    const afterTool = messages.some(message => message.role === 'tool' && message.tool_call_id === 'chat-layout-write')
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const send = (delta, finish_reason = null) => response.write('data: ' + JSON.stringify({
      id: 'chat-layout-fixture', object: 'chat.completion.chunk', created: 1, model,
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n')
    send({ role: 'assistant' })
    send({ reasoning_content: afterTool ? secondThought : firstThought })
    await (afterTool ? beforeAnswer.promise : beforeTool.promise)
    if (response.destroyed) return
    if (afterTool) {
      send({ content: responseText })
      send({}, 'stop')
    } else {
      send({ tool_calls: [{
        id: 'chat-layout-write', index: 0, type: 'function',
        function: { name: 'write_file', arguments: JSON.stringify({ path: approvalFile, content: approvalText }) },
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

async function assertHorizontallyScrollable(locator) {
  const dimensions = await locator.evaluate(element => {
    element.scrollLeft = 40
    const dimensions = {
      viewport: element.clientWidth,
      content: element.scrollWidth,
      position: element.scrollLeft,
      overflow: getComputedStyle(element).overflowX,
    }
    element.scrollLeft = 0
    return dimensions
  })
  assert.ok(dimensions.content > dimensions.viewport, 'the wide content keeps its width')
  assert.ok(dimensions.position > 0, 'the user can scroll to the rest of the content')
  assert.match(dimensions.overflow, /^(auto|scroll)$/)
}

module.exports = function registerChatLayoutCase({ button, fixtureWorkspace, pick, send, wait }) {
  test('Windows Electron lays out ordered process steps and renders Markdown in a narrow chat', {
    timeout: 60000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-chat-layout-'))
    const workspace = path.join(temp, '聊天排版样例')
    const fixture = await layoutFixture()
    let app
    try {
      await fixtureWorkspace(workspace, fixture.port, 0)
      await fs.writeFile(path.join(workspace, '.zhisway', 'config.yaml'), [
        'providers:', '  - name: 排版模型', '    protocol: openai', '    model: deepseek-flash',
        '    api_key: layout-fixture-key', '    base_url: https://api.deepseek.com', '',
      ].join('\n'))
      app = await startThinkingDesktop(temp, fixture.port)
      const page = await app.firstWindow()
      page.setDefaultTimeout(13000)
      await wait(page, '本机服务已连接')
      await pick(app, page, workspace)
      await button(page, '模型设置').click()
      await button(page, '选择推理等级').click()
      await button(page, 'High').click()
      await send(page, prompt)

      const processDetails = page.locator('details.process-details')
      const phases = processDetails.locator('details.thinking-details')
      const previews = phases.locator('.thinking-preview')
      const receipt = processDetails.locator('.tool[data-call-id="chat-layout-write"]')
      const processSummary = processDetails.locator(':scope > summary')
      await previews.filter({ hasText: firstLine }).waitFor()
      assert.equal(await processDetails.evaluate(element => element.open), true, 'the running round shows the process list')
      assert.equal(await phases.count(), 1)
      assert.equal(await phases.first().evaluate(element => element.open), false)
      assert.equal(await phases.first().locator('.thinking-text').isVisible(), false)
      await processSummary.click()

      fixture.beforeTool.resolve()
      await button(page, '允许本次').waitFor()
      await receipt.waitFor()
      assert.equal(await processDetails.evaluate(element => element.open), true, 'an approval request reopens the process list')
      await button(receipt, '定位审批').click()
      const approvalDetails = page.getByRole('region', { name: '当前审批' }).locator('.approval-details')
      assert.equal(await approvalDetails.evaluate(element => element === document.activeElement), true)
      await button(page, '允许本次').click()
      await previews.filter({ hasText: secondLine }).waitFor()
      assert.deepEqual(await previews.allTextContents(), [firstLine, secondLine])
      assert.equal(await receipt.evaluate(element => {
        const [first, second] = element.closest('.process-details').querySelectorAll('.thinking-details')
        return Boolean(first.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)
          && Boolean(element.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING)
      }), true, 'the file receipt is between the two phases')
      assert.deepEqual(await phases.evaluateAll(elements => elements.map(element => element.open)), [false, false])
      await phases.first().locator('summary').click()
      assert.match(await phases.first().locator('.thinking-text').innerText(), /准备写入用于验收的单行文本/)
      assert.equal(await phases.last().locator('.thinking-text').isVisible(), false)

      fixture.beforeAnswer.resolve()
      const reply = page.locator('.assistant')
      const heading = reply.getByRole('heading', { name: '排版样例', exact: true })
      await heading.waitFor()
      await button(page, '发送消息').waitFor()
      assert.equal(await fs.readFile(path.join(workspace, approvalFile), 'utf8'), approvalText)
      assert.equal(await phases.first().evaluate(element => element.open), true, 'a streaming update keeps the opened step expanded')
      const screenshots = process.env.ZHISWAY_DESKTOP_SCREENSHOTS
      if (screenshots) {
        await processSummary.scrollIntoViewIfNeeded()
        await page.screenshot({ path: path.join(screenshots, '聊天排版.png') })
      }
      await processSummary.click()
      assert.equal(await receipt.isVisible(), false, 'the round header folds the process list')
      assert.equal(await heading.isVisible(), true, 'folding the process leaves the answer visible')
      await processSummary.click()
      await receipt.locator('.tool-toggle').click()
      assert.equal(await receipt.locator('pre').isVisible(), true, 'the tool receipt still opens on its own')

      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(650, 620))
      await page.waitForFunction(() => innerWidth <= 680)
      const paragraph = reply.locator('p').filter({ hasText: '第一行说明。' })
      assert.equal(await paragraph.evaluate(element => {
        const top = text => {
          const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
          let node
          while ((node = walker.nextNode())) {
            const start = node.data.indexOf(text)
            if (start < 0) continue
            const range = document.createRange()
            range.setStart(node, start)
            range.setEnd(node, start + text.length)
            return range.getBoundingClientRect().top
          }
          return NaN
        }
        return top('第二行说明。') > top('第一行说明。')
      }), true, 'a Markdown soft break appears as a new line in the paragraph')
      assert.equal(await reply.locator('li').count(), 2)
      assert.equal(await reply.locator('blockquote').innerText(), '文件写入后再生成回复。')
      assert.equal(await reply.locator('pre .hljs-keyword').innerText(), 'const')
      assert.equal(await reply.getByRole('table').getByRole('columnheader').count(), 9)
      await assertHorizontallyScrollable(reply.locator('pre'))
      await assertHorizontallyScrollable(reply.locator('.markdown-table-scroll'))
      assert.equal(await page.locator('.chat-scroll').evaluate(element => element.scrollWidth <= element.clientWidth), true)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
      assert.equal(await reply.locator('[data-layout-raw], a, img').count(), 0)
      assert.ok((await reply.textContent()).includes(rawHtml))
      assert.ok((await reply.textContent()).includes('示例链接'))
      assert.ok((await reply.textContent()).includes('示例图片'))

      await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1200, 760))
      const projectName = path.basename(workspace)
      await button(page, `在${projectName}新建会话`).click()
      await heading.waitFor({ state: 'detached' })
      const project = button(page, projectName)
      if (await project.getAttribute('aria-expanded') !== 'true') await project.click()
      await page.locator('.session-row').filter({ hasText: prompt }).click()
      await heading.waitFor()
      await previews.filter({ hasText: secondLine }).waitFor()
      assert.deepEqual(await previews.allTextContents(), [firstLine, secondLine])
      assert.equal(await receipt.isVisible(), true, 'the saved run restores the two phases and the intervening tool receipt')
    } finally {
      await fixture.close()
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}

module.exports.layoutFixture = layoutFixture
module.exports.prompt = prompt
