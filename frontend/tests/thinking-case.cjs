const assert = require('node:assert/strict')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const { createServer } = require('node:http')
const os = require('node:os')
const path = require('node:path')
const { test } = require('node:test')
const { setTimeout: delay } = require('node:timers/promises')
const { _electron } = require('playwright')

const genericThought = '普通兼容接口的测试推理'
const nativeThought = '先核对模型给出的可见步骤。'
const literalMarkup = '<strong data-reasoning-test>保留原样</strong>'
const probe = 'native-thought-token'
const genericReply = '普通接口回答。'
const nativeReply = '原生接口回答。'
const genericPrompt = '验证普通模型的处理状态'
const nativePrompt = '验证原生模型的思考展示'

async function thinkingFixture() {
  const generic = { started: Promise.withResolvers(), finish: Promise.withResolvers() }
  const native = { started: Promise.withResolvers(), finish: Promise.withResolvers() }
  const requests = []
  const server = createServer(async (request, response) => {
    let raw = ''
    for await (const chunk of request) raw += chunk
    const { model } = JSON.parse(raw)
    requests.push(model)
    const isNative = model === 'deepseek-flash'
    const turn = isNative ? native : generic
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const send = (delta, finish_reason = null) => response.write('data: ' + JSON.stringify({
      id: 'fixture-thinking', object: 'chat.completion.chunk', created: 1, model,
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n')
    send({ role: 'assistant' })
    send({ reasoning_content: isNative ? nativeThought + ' ' + probe.slice(0, 9) : genericThought })
    turn.started.resolve()
    await turn.finish.promise
    if (response.destroyed) return
    if (isNative) send({ reasoning_content: probe.slice(9) + ' ' + literalMarkup })
    send({ content: isNative ? nativeReply : genericReply })
    send({}, 'stop')
    response.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return {
    generic, native, requests, port: server.address().port,
    close() {
      generic.finish.resolve()
      native.finish.resolve()
      server.closeAllConnections()
      server.close()
    },
  }
}

function waitForFixture(turn, model) {
  return Promise.race([
    turn.started.promise,
    delay(10000, undefined, { ref: false }).then(() => {
      throw new Error(`The ${model} request did not reach the loopback fixture`)
    }),
  ])
}

async function startThinkingDesktop(temp, port) {
  const source = path.resolve(__dirname, '../..')
  const repo = path.join(temp, 'repo')
  const frontend = path.join(repo, 'frontend')
  const backend = path.join(repo, 'backend')
  await fs.mkdir(frontend, { recursive: true })
  await fs.mkdir(backend)
  for (const entry of ['package.json', 'dist', 'electron']) {
    await fs.cp(path.join(source, 'frontend', entry), path.join(frontend, entry), { recursive: true })
  }
  await fs.symlink(path.join(source, '.venv'), path.join(repo, '.venv'), 'junction')
  await fs.writeFile(path.join(backend, 'serve.py'), `
import runpy
import sys
from importlib.util import find_spec

import httpx

def install_fixture_route(client_type):
    send = client_type.send

    async def route_fixture(client, request, *args, **kwargs):
        logical_url = request.url
        if logical_url.host == "api.deepseek.com" and logical_url.scheme == "https":
            request.url = logical_url.copy_with(scheme="http", host="127.0.0.1", port=port)
            try:
                response = await send(client, request, *args, **kwargs)
            finally:
                request.url = logical_url
            return response
        if logical_url.host == "127.0.0.1" and logical_url.port == port:
            return await send(client, request, *args, **kwargs)
        raise AssertionError("unexpected outbound request in thinking fixture")

    client_type.send = route_fixture

install_fixture_route(httpx.AsyncClient)
# The OpenAI SDK uses httpx2 for its default client in newer versions.
if find_spec("httpx2") is not None:
    import httpx2

    install_fixture_route(httpx2.AsyncClient)

port = ${port}
sys.path.insert(0, ${JSON.stringify(path.join(source, 'backend', 'src'))})
runpy.run_path(${JSON.stringify(path.join(source, 'backend', 'serve.py'))}, run_name="__main__")
`)
  return _electron.launch({
    args: [frontend, '--user-data-dir=' + path.join(temp, 'profile')],
    env: { ...process.env, HTTP_PROXY: '', HTTPS_PROXY: '', ALL_PROXY: '', NO_PROXY: '127.0.0.1,localhost' },
  })
}

module.exports = function registerThinkingCase({ button, fixtureWorkspace, pick, send, wait }) {
  test('Windows Electron shows truthful progress and folds public model reasoning', {
    timeout: 45000, skip: process.platform !== 'win32',
  }, async () => {
    const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'zhisway-thinking-test-'))
    const genericWorkspace = path.join(temp, '普通推理样例')
    const nativeWorkspace = path.join(temp, '原生推理样例')
    const model = await thinkingFixture()
    let app
    try {
      await fixtureWorkspace(genericWorkspace, model.port)
      await fixtureWorkspace(nativeWorkspace, model.port, 0)
      await fs.writeFile(path.join(nativeWorkspace, '.zhisway', 'config.yaml'),
        'providers:\n  - name: DeepSeek 测试\n    protocol: openai\n    model: deepseek-flash\n'
        + '    api_key: ' + probe + '\n    base_url: https://api.deepseek.com\n')
      app = await startThinkingDesktop(temp, model.port)
      const page = await app.firstWindow()
      page.setDefaultTimeout(13000)
      await wait(page, '本机服务已连接')
      await pick(app, page, genericWorkspace)
      await page.locator('.active-heading').filter({ hasText: path.basename(genericWorkspace) }).waitFor()
      await send(page, genericPrompt)
      await waitForFixture(model.generic, 'generic model')
      await wait(page, '正在处理')
      assert.equal(await page.getByText(genericThought, { exact: true }).count(), 0)
      model.generic.finish.resolve()
      await wait(page, genericReply)
      await button(page, '发送消息').waitFor()
      assert.equal(await page.locator('details.thinking-details').count(), 0)

      await pick(app, page, nativeWorkspace)
      await page.locator('.active-heading').filter({ hasText: path.basename(nativeWorkspace) }).waitFor()
      await send(page, nativePrompt)
      await waitForFixture(model.native, 'native model')
      const thinking = page.locator('details.thinking-details')
      await thinking.waitFor()
      assert.equal(await thinking.evaluate(node => node.open), false)
      await thinking.locator('summary').click()
      await wait(thinking, '模型提供的推理内容')
      const reasoning = thinking.locator('.thinking-text')
      assert.equal((await reasoning.textContent()).includes(nativeThought), true)
      assert.equal((await reasoning.textContent()).includes(probe.slice(0, 9)), false)
      model.native.finish.resolve()
      await wait(page, nativeReply)
      await button(page, '发送消息').waitFor()
      const expected = nativeThought + ' [redacted] ' + literalMarkup
      assert.equal(await reasoning.textContent(), expected)
      assert.equal(await thinking.locator('[data-reasoning-test]').count(), 0)

      async function chooseConversation(directory, prompt) {
        const project = button(page, path.basename(directory))
        if (await project.getAttribute('aria-expanded') !== 'true') await project.click()
        await page.locator('.session-row').filter({ hasText: prompt }).click()
      }
      await chooseConversation(genericWorkspace, genericPrompt)
      await wait(page, genericReply)
      assert.equal(await thinking.count(), 0)
      await chooseConversation(nativeWorkspace, nativePrompt)
      await wait(page, nativeReply)
      await thinking.waitFor()
      assert.equal(await thinking.count(), 1)
      assert.equal(await reasoning.textContent(), expected)
      assert.deepEqual(model.requests, ['fixture-0', 'deepseek-flash'])
    } finally {
      model.close()
      if (app) await app.evaluate(({ app }) => app.exit(0)).catch(() => {})
      await fs.rm(temp, { recursive: true, force: true, maxRetries: 4, retryDelay: 250 })
    }
  })
}

module.exports.startThinkingDesktop = startThinkingDesktop
