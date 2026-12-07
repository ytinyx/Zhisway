const assert = require('node:assert/strict')
const { test } = require('node:test')

async function render(source) {
  const { markdownNodes } = await import('../src/rendering/markdown.ts')
  return markdownNodes(source)
}

function elements(nodes) {
  return nodes.flatMap(node => typeof node === 'string' ? [] : [node, ...elements(node.children)])
}

function plain(nodes) {
  return nodes.map(node => typeof node === 'string' ? node : plain(node.children)).join('')
}

test('assistant markdown preserves line breaks and semantic formatting', async () => {
  const parsed = await render('## 标题\n\n第一行\n第二行  \n第三行\n\n0. **加粗**\n1. `行内`\n\n> 引用')
  const [heading, paragraph, list, quote] = parsed
  assert.equal(heading.tag, 'h2')
  assert.deepEqual(paragraph.children, ['第一行', { tag: 'br', children: [] }, '第二行', { tag: 'br', children: [] }, '第三行'])
  assert.equal(list.tag, 'ol')
  assert.equal(list.start, 0)
  assert.deepEqual(elements([list]).map(node => node.tag), ['ol', 'li', 'strong', 'li', 'code'])
  assert.equal(quote.tag, 'blockquote')
})

test('each table gets a scroll container and retains column alignment', async () => {
  const [container] = await render('| 甲 | 乙 |\n| :---: | ---: |\n| 一 | 二 |')
  assert.equal(container.tag, 'div')
  assert.equal(container.children[0].tag, 'table')
  assert.deepEqual(elements([container]).filter(node => node.tag === 'th' || node.tag === 'td').map(node => node.align), ['center', 'right', 'center', 'right'])
})

test('assistant markdown leaves links, images and raw HTML inert', async () => {
  const lines = [
    '[网站](https://example.com) ![像素](https://example.com/pixel.png)',
    '<https://example.com> https://example.com',
    '<img src="https://example.com/other.png" onerror="alert(1)">',
  ]
  const parsed = await render(lines.join('\n\n'))
  assert.deepEqual(elements(parsed).map(node => node.tag), ['p', 'p', 'p'])
  assert.deepEqual(parsed.map(node => plain(node.children)), lines)
})

test('reference-style links and images retain their definitions as inert text', async () => {
  const references = '查阅 [文档][v2] 和 ![截图][image]。'
  const definitions = ['[v2]: https://example.invalid/v2', '[image]: https://example.invalid/screenshot.png']
  const parsed = await render([references, '', ...definitions].join('\n'))
  const visibleText = parsed.map(node => plain(node.children)).join('\n')
  for (const line of [references, ...definitions]) assert.ok(visibleText.includes(line), line)
  assert.ok(elements(parsed).every(node => node.tag !== 'a' && node.tag !== 'img'))
})

test('explicit language aliases highlight fences and retain the original code text', async () => {
  for (const [language, code] of [
    ['js', 'const value = "<img>&amp;";\n'],
    ['py', 'def f(x):\n    return "你好"\n'],
    ['html', '<img src="x">\n'],
    ['patch', '-before\n+after\n'],
  ]) {
    const parsed = await render('```' + language + '\n' + code + '```')
    assert.equal(plain(parsed), code)
    const tags = elements(parsed).map(node => node.tag)
    assert.deepEqual(tags.slice(0, 2), ['pre', 'code'])
    assert.ok(tags.length > 2, language)
    assert.ok(tags.slice(2).every(tag => tag === 'span'), language)
    assert.ok(elements(parsed).some(node => node.tokenClass?.startsWith('hljs-')), language)
  }
})

test('unknown, oversized and over-budget code blocks remain complete plain text', async () => {
  const code = 'const value = "<x>";\n'
  for (const language of ['', 'unknown', '__proto__']) {
    const parsed = await render('```' + language + '\n' + code + '```')
    assert.equal(plain(parsed), code)
    assert.deepEqual(elements(parsed).map(node => node.tag), ['pre', 'code'])
  }
  const long = 'const long = "' + 'x'.repeat(2100) + '";\n'
  const [oversized] = await render('```js\n' + long + '```')
  assert.equal(plain([oversized]), long)
  assert.deepEqual(elements([oversized]).map(node => node.tag), ['pre', 'code'])

  const blocks = await render(('```js\n' + code + '```\n\n').repeat(21))
  assert.ok(elements([blocks[19]]).some(node => node.tokenClass))
  assert.equal(plain([blocks[20]]), code)
  assert.deepEqual(elements([blocks[20]]).map(node => node.tag), ['pre', 'code'])
})

test('incomplete streaming fences render the received code up to the latest character', async () => {
  for (const code of ['const x = "', 'const x = "<script>"', 'const x = "<script>";']) {
    const parsed = await render('```js\n' + code)
    assert.equal(plain(parsed), code)
    assert.ok(elements(parsed).some(node => node.tokenClass))
  }
})

test('oversized markdown renders complete inert text', async () => {
  const source = '<script>' + 'x'.repeat(200001) + '</script>'
  assert.deepEqual(await render(source), [{ tag: 'pre', children: [source] }])
})
