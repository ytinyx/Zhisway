const { createServer } = require('node:http')
const { once } = require('node:events')

async function modelFixture({ modelMetadata = {}, hold = [] } = {}) {
  const requests = []
  const authorization = []
  const modelLists = []
  const pending = new Map()
  const server = createServer(async (req, res) => {
    if (req.method === 'GET') {
      modelLists.push({ path: req.url, authorization: req.headers.authorization })
      if (req.url !== '/v1/models') {
        res.writeHead(404).end()
        return
      }
      const data = ['desktop-light', 'desktop-deep', 'desktop-next'].map(id => ({ id, object: 'model', ...modelMetadata[id] }))
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ object: 'list', data }))
      return
    }
    let source = ''
    for await (const chunk of req) source += chunk
    const body = JSON.parse(source)
    requests.push(body)
    authorization.push(req.headers.authorization)
    const messages = body.messages
    const userIndex = messages.findLastIndex(message => message.role === 'user'
      && !String(message.content).startsWith('<system-reminder>'))
    const question = messages[userIndex]?.content ?? ''
    const results = messages.slice(userIndex + 1).filter(message => message.role === 'tool')
    const reads = [
      ['read-' + requests.length, 'read_file', { path: 'README.md' }],
      ['other-' + requests.length, 'read_file', { path: 'other.txt' }],
    ]
    const edit = ['edit-' + requests.length, 'edit_file', {
      path: 'README.md', old_string: '# 青禾工具',
      new_string: question.includes('长差异') ? Array.from({ length: 42 }, (_, index) => '# 行 ' + index).join('\n') : '# 青禾项目',
    }]
    if (question.includes('首请求失败') || (question.includes('续答失败') && results.length === 3)) {
      res.writeHead(500, { 'Content-Type': 'application/json' })
      res.end('{"error":{"message":"fixture failure"}}')
      return
    }
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
    const send = (delta, finish_reason = null) => res.write('data: ' + JSON.stringify({
      id: 'fixture', model: body.model, created: 1, object: 'chat.completion.chunk',
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n')
    const finish = reason => {
      send({}, reason)
      res.end('data: [DONE]\n\n')
    }
    const tools = (items) => {
      send({ tool_calls: items.map(([id, name, args], index) => ({
        id, index, type: 'function', function: { name, arguments: JSON.stringify(args) },
      })) })
      finish('tool_calls')
    }
    send({ role: 'assistant' })
    if (hold.includes(question)) {
      pending.set(question, text => {
        send({ content: text })
        finish('stop')
      })
      res.on('close', () => pending.delete(question))
    } else if (question === '生成目录变更样例') {
      const writes = [
        ['layout-defaults', 'write_file', { path: 'config/defaults.toml', content: 'enabled = true\n' }],
        ['layout-guide', 'write_file', { path: 'docs/guide.md', content: '# 使用指南\n' }],
        ['layout-api', 'write_file', { path: 'docs/api.md', content: '# 接口说明\n' }],
      ]
      if (results.length < writes.length) tools([writes[results.length]])
      else { send({ content: '目录变更已写入。' }); finish('stop') }
    } else if (question.startsWith('权限验证 ')) {
      if (!results.length) {
        const target = question.endsWith('跳过常规确认') ? 'permission-bypass.txt' : 'permission-mode.txt'
        tools([['mode-write-' + requests.length, 'write_file', { path: target, content: question }]])
      } else if (results.length === 1 && !question.endsWith('默认权限')) {
        tools([['mode-command-' + requests.length, 'bash', { command: 'echo permission-mode-fixture' }]])
      } else {
        send({ content: '权限样例完成。' })
        finish('stop')
      }
    } else if (question.includes('慢速')) {
      send({ content: '正在逐字输出' })
      const delayed = setTimeout(() => { send({ content: '这句不应保存' }); finish('stop') }, 18000)
      res.on('close', () => clearTimeout(delayed))
    } else if (question.includes('替换')) {
      if (!results.length) tools(reads)
      else if (results.length < 3) { send({ content: '这次只替换第一行标题。' }); tools([edit]) }
      else {
        const last = results.at(-1).content
        const end = () => {
          if (res.destroyed) return
          send({ content: last.includes('拒绝') ? '已保留原文件。' : '已处理 README.md。' })
          finish('stop')
        }
        if (question.includes('缓慢结束')) setTimeout(end, 1250)
        else end()
      }
    } else if (question.includes('标题') && !results.length) {
      tools(reads)
    } else if (question.includes('长内容')) {
      send({ content: '```text\n' + ('宽字符'.repeat(110) + '\n').repeat(85) + '```' })
      finish('stop')
    } else if (question.includes('空答')) {
      finish('stop')
    } else if (question.includes('截断')) {
      send({ content: '这是一段未完成的回复' })
      finish('length')
    } else if (question.includes('敏感')) {
      send({ content: '占位值 fixture-token-' })
      send({ content: 'secret <img src=x onerror=alert(1)> 字符。' })
      finish('stop')
    } else {
      send({ content: results.length ? '当前标题是' : '收到。' })
      setTimeout(() => {
        if (res.destroyed) return
        send({ content: results.length ? '「' + (results[0].content.includes('青禾项目') ? '青禾项目' : '青禾工具') + '」。' : ' 可以继续。' })
        finish('stop')
      }, 700)
    }
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return {
    requests, authorization, modelLists, pending, port: server.address().port,
    close: () => {
      server.close()
      if (pending.size) server.closeAllConnections()
    },
  }
}

module.exports = { modelFixture }
