import MarkdownIt from 'markdown-it'
import { createLowlight } from 'lowlight'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import python from 'highlight.js/lib/languages/python'
import json from 'highlight.js/lib/languages/json'
import css from 'highlight.js/lib/languages/css'
import xml from 'highlight.js/lib/languages/xml'
import bash from 'highlight.js/lib/languages/bash'
import powershell from 'highlight.js/lib/languages/powershell'
import sql from 'highlight.js/lib/languages/sql'
import java from 'highlight.js/lib/languages/java'
import cpp from 'highlight.js/lib/languages/cpp'
import yaml from 'highlight.js/lib/languages/yaml'
import diff from 'highlight.js/lib/languages/diff'

export type MarkdownNode = string | MarkdownElement
interface MarkdownElement {
  tag: string
  children: MarkdownNode[]
  start?: number
  align?: 'left' | 'center' | 'right'
  tokenClass?: string
}

const parser = new MarkdownIt({ html: false, linkify: false, typographer: false, maxNesting: 32 })
parser.disable(['image', 'link', 'autolink', 'reference'])
const tags = new Set([
  'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'ul', 'ol', 'li',
  'strong', 'em', 's', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
])

const highlighter = createLowlight({ javascript, typescript, python, json, css, xml, bash, powershell, sql, java, cpp, yaml, diff })
const languages: Record<string, string> = {
  javascript: 'javascript', js: 'javascript', typescript: 'typescript', ts: 'typescript',
  python: 'python', py: 'python', json: 'json', css: 'css', html: 'xml', xml: 'xml',
  bash: 'bash', sh: 'bash', shell: 'bash', powershell: 'powershell', ps1: 'powershell',
  sql: 'sql', java: 'java', cpp: 'cpp', 'c++': 'cpp', c: 'cpp', yaml: 'yaml', yml: 'yaml',
  diff: 'diff', patch: 'diff',
}
const highlightClasses = new Set([
  'keyword', 'string', 'number', 'literal', 'comment', 'title', 'name', 'attr', 'attribute',
  'built_in', 'type', 'variable', 'params', 'meta', 'operator', 'punctuation', 'tag',
  'selector-tag', 'selector-class', 'selector-id', 'regexp', 'symbol', 'subst', 'property',
  'bullet', 'section', 'addition', 'deletion',
])

interface RenderBudget {
  tokens: number
  highlightCharacters: number
  highlightBlocks: number
  highlightNodes: number
}

/** 高亮只产出文本和固定类名的 span，超限或失败时保留完整代码。 */
function highlightCode(source: string, info: string, budget: RenderBudget): MarkdownNode[] {
  const name = info.trim().split(/\s+/, 1)[0]?.toLowerCase() ?? ''
  const language = Object.hasOwn(languages, name) ? languages[name] : undefined
  if (!language || source.length > 8000 || source.split('\n').some(line => line.length > 2000)
    || budget.highlightBlocks <= 0 || budget.highlightNodes <= 0 || budget.highlightCharacters < source.length) {
    return [source]
  }
  budget.highlightBlocks -= 1
  budget.highlightCharacters -= source.length
  try {
    const tree = highlighter.highlight(language, source)
    let remaining = 8000
    let text = ''
    function convert(node: unknown, depth: number): MarkdownNode {
      if (--remaining < 0 || --budget.highlightNodes < 0 || depth > 32 || !node || typeof node !== 'object') {
        throw new Error('Invalid syntax tree')
      }
      const value = node as {
        type?: unknown; value?: unknown; tagName?: unknown; properties?: { className?: unknown }; children?: unknown
      }
      if (value.type === 'text' && typeof value.value === 'string') {
        text += value.value
        return value.value
      }
      if (value.type !== 'element' || value.tagName !== 'span' || !Array.isArray(value.children)) {
        throw new Error('Invalid syntax node')
      }
      const names = value.properties?.className
      const tokenClass = Array.isArray(names) ? names.find((name): name is string =>
        typeof name === 'string' && name.startsWith('hljs-') && highlightClasses.has(name.slice(5))) : undefined
      return { tag: 'span', tokenClass, children: value.children.map(child => convert(child, depth + 1)) }
    }
    const nodes = tree.children.map(node => convert(node, 0))
    return text === source ? nodes : [source]
  } catch {
    return [source]
  }
}

type Token = ReturnType<typeof parser.parse>[number]
function convertTokens(tokens: Token[], budget: RenderBudget): MarkdownNode[] {
  const root: MarkdownNode[] = []
  const stack = [root]
  for (const token of tokens) {
    if (--budget.tokens < 0) throw new Error('Markdown exceeds token budget')
    if (token.hidden) continue
    const output = stack[stack.length - 1]
    if (token.nesting === -1) {
      if (stack.length > 1) stack.pop()
      continue
    }
    switch (token.type) {
      case 'inline':
        output.push(...convertTokens(token.children ?? [], budget))
        break
      case 'text':
      case 'html_inline':
      case 'html_block':
        output.push(token.content)
        break
      case 'softbreak':
      case 'hardbreak':
        output.push({ tag: 'br', children: [] })
        break
      case 'code_inline':
        output.push({ tag: 'code', children: [token.content] })
        break
      case 'fence':
      case 'code_block':
        output.push({ tag: 'pre', children: [{ tag: 'code', children: highlightCode(token.content, token.info, budget) }] })
        break
      case 'hr':
        output.push({ tag: 'hr', children: [] })
        break
      default:
        if (token.nesting !== 1) break
        const tag = tags.has(token.tag) ? token.tag : 'span'
        const node: MarkdownElement = { tag, children: [] }
        if (tag === 'ol') {
          const start = token.attrGet('start')
          if (start !== null) node.start = Number(start)
        }
        if (tag === 'th' || tag === 'td') {
          const align = token.attrGet('style')
          if (align === 'text-align:left') node.align = 'left'
          if (align === 'text-align:center') node.align = 'center'
          if (align === 'text-align:right') node.align = 'right'
        }
        output.push(tag === 'table' ? { tag: 'div', children: [node] } : node)
        stack.push(node.children)
    }
  }
  return root
}

export function markdownNodes(source: string): MarkdownNode[] {
  const plain: MarkdownNode[] = [{ tag: 'pre', children: [source] }]
  if (source.length > 200000) return plain
  try {
    return convertTokens(parser.parse(source, {}), {
      tokens: 20000, highlightCharacters: 20000, highlightBlocks: 20, highlightNodes: 12000,
    })
  } catch {
    return plain
  }
}
