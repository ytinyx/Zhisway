const assert = require('node:assert/strict')
const { once } = require('node:events')
const { createServer } = require('node:http')
const { test } = require('node:test')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')

const questions = ['登记早期海岚记录', '记录本周维护计划', '补齐当前完成情况', '核对本轮验收记录']
const replyHeading = index => `桌面压缩历史 ${index + 1}`
const followUp = '压缩摘要里写的交接码是什么？'
const summaryCode = '海岚-C28-07'
const summaryReply = `<summary>
## 1 主要请求和意图
记录海岚项目的工作进展。
## 2 关键技术概念
无。
## 3 文件和代码段
无。
## 4 错误和修复
无。
## 5 问题解决过程
已核对验收记录。
## 6 所有用户消息原文
原文由程序补入。
## 7 待办任务
无。
## 8 当前工作
交接码为 ${summaryCode}。
## 9 可能的下一步
确认交接码。
</summary>`

async function compactModelFixture() {
  const requests = []
  const server = createServer(async (request, response) => {
    let raw = ''
    request.setEncoding('utf8')
    for await (const chunk of request) raw += chunk
    const body = JSON.parse(raw)
    requests.push(body)
    const question = body.messages.findLast(message => message.role === 'user'
      && !message.content.startsWith('<system-reminder>'))?.content
    const index = questions.indexOf(question)
    const isSummary = question?.startsWith('你正在整理一段 Zhisway 工作会话。')
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const send = (delta, finish_reason = null) => response.write('data: ' + JSON.stringify({
      id: 'fixture-compact', object: 'chat.completion.chunk', created: 1, model: body.model,
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n')
    send({ role: 'assistant' })
    if (isSummary) {
      const received = Promise.withResolvers()
      server.emit('summary-request', { body, finish: received.resolve })
      await Promise.race([received.promise, once(response, 'close')])
      if (response.destroyed) return
      send({ content: summaryReply })
    } else if (index >= 0) {
      // The three latest replies alone exceed the retained-tail budget, which leaves
      // at least the earliest reply available to replace with the generated summary.
      const detail = `sample record ${index + 1}: ${'maintenance '.repeat(7)}\n`
      send({ content: `## ${replyHeading(index)}\n\n` + detail.repeat(145) })
    } else if (question === followUp) {
      const summary = body.messages.find(message => message.content.startsWith('## 历史会话摘要'))
      send({ content: summary?.content.includes(summaryCode) ? `交接码是 ${summaryCode}。` : '没有找到交接码。' })
    } else {
      send({ content: '收到。' })
    }
    send({}, 'stop')
    response.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return {
    requests,
    port: server.address().port,
    nextSummary: () => once(server, 'summary-request', { signal: AbortSignal.timeout(13000) })
      .then(([summary]) => summary),
    close() {
      server.closeAllConnections()
      server.close()
    },
  }
}

async function seedCompactConversation(page, { button, send }) {
  for (const [index, question] of questions.entries()) {
    await send(page, question)
    await page.getByRole('heading', { name: replyHeading(index), exact: true }).waitFor()
    await button(page, '发送消息').waitFor()
  }
}

module.exports = ({ button, fixtureWorkspace, pick, pilot, send, wait }) => {
  test('Windows Electron runs manual context compression from the slash menu', {
    timeout: 65000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-compact-command-'))
    const home = path.join(temp, 'home')
    const workspace = path.join(temp, '上下文压缩项目')
    const fixture = await compactModelFixture()
    let app
    try {
      await fs.mkdir(home)
      await fixtureWorkspace(workspace, fixture.port)
      const opened = await pilot(path.join(temp, 'profile'), { USERPROFILE: home, HOME: home })
      app = opened.app
      const page = opened.page
      await pick(app, page, workspace)
      await page.locator('.active-heading').filter({ hasText: path.basename(workspace) }).waitFor()
      await seedCompactConversation(page, { button, send })
      const sessions = path.join(workspace, '.zhisway', 'sessions')
      const archives = await Array.fromAsync(fs.glob('*/conversation.jsonl', { cwd: sessions }))
      assert.equal(archives.length, 1)
      const archive = path.join(sessions, archives[0])
      const originalArchive = await fs.readFile(archive, 'utf8')

      const userMessages = page.locator('.user')
      const priorAssistantMessages = page.locator('.assistant')
      assert.deepEqual(await userMessages.allTextContents(), questions)
      assert.equal(await priorAssistantMessages.count(), 4)
      const input = page.getByRole('textbox', { name: '输入消息', exact: true })
      await input.fill('/')
      const list = page.getByRole('listbox', { name: '可用命令和技能', exact: true })
      const compact = list.getByRole('option').filter({ has: page.getByText('/compact', { exact: true }) })
      await compact.click()
      await list.waitFor({ state: 'hidden' })
      assert.equal((await input.inputValue()).trim(), '/compact')
      assert.equal(fixture.requests.length, 4, 'choosing the command keeps it in the draft')

      const status = page.locator('.compact-status[role=status]')
      const [first] = await Promise.all([
        fixture.nextSummary(),
        input.press('Enter').then(() => wait(status, '正在压缩上下文')),
      ])
      assert.match(first.body.messages.at(-1).content, /桌面压缩历史 1/u)
      assert.doesNotMatch(first.body.messages.at(-1).content, /\/compact/u)
      assert.deepEqual(await userMessages.allTextContents(), questions)
      await button(page, '停止本轮').click()
      await status.filter({ hasText: /已(?:停止|取消)压缩/u }).waitFor()
      await button(page, '发送消息').waitFor()
      assert.equal(await status.filter({ hasText: '已压缩上下文' }).count(), 0)
      assert.equal(await priorAssistantMessages.count(), 4)

      const [second] = await Promise.all([
        fixture.nextSummary(),
        send(page, '/c').then(() => wait(status, '正在压缩上下文')),
      ])
      assert.match(second.body.messages.at(-1).content, /桌面压缩历史 1/u,
        'cancellation leaves the earlier context available for retry')
      second.finish()
      const completed = status.filter({ hasText: '已压缩上下文' })
      await completed.waitFor()
      const tokens = (await completed.textContent()).match(/估算 Token\s*[：:]?\s*(\d+)\s*→\s*(\d+)/u)
      assert.ok(tokens, 'the timeline shows both estimates')
      assert.ok(Number(tokens[1]) > Number(tokens[2]), 'the summary lowers the estimated context size')
      assert.deepEqual(await userMessages.allTextContents(), questions)
      assert.equal(await priorAssistantMessages.count(), 4)
      await page.getByRole('heading', { name: replyHeading(0), exact: true }).waitFor()
      await button(page, '发送消息').waitFor()

      await send(page, followUp)
      await wait(page.locator('.assistant'), `交接码是 ${summaryCode}。`)
      await button(page, '发送消息').waitFor()
      const followUpRequest = fixture.requests.findLast(body => body.messages.some(message => message.content === followUp))
      assert.ok(followUpRequest.messages.some(message => message.content.startsWith('## 历史会话摘要')))
      assert.equal(followUpRequest.messages.some(message => message.content.startsWith('## 桌面压缩历史 1')), false,
        'the model receives the summary in place of the oldest reply')
      const summary = page.locator('details').filter({ has: page.getByText('上下文摘要', { exact: true }) })
      await summary.waitFor()
      assert.equal(await summary.evaluate(node => node.open), false)
      assert.deepEqual(await userMessages.allTextContents(), [...questions.slice(2), followUp])

      const updatedArchive = await fs.readFile(archive, 'utf8')
      assert.ok(updatedArchive.startsWith(originalArchive), 'model compaction preserves the original archived turns')
      const records = updatedArchive.trimEnd().split('\n').map(line => JSON.parse(line))
      assert.equal(records.filter(record => record.type === 'compact').length, 1)
      assert.deepEqual(records.filter(record => record.type === 'message' && record.role === 'user').map(record => record.content),
        [...questions, followUp])
    } finally {
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      fixture.close()
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}

module.exports.compactModelFixture = compactModelFixture
module.exports.seedCompactConversation = seedCompactConversation
