<script lang="ts">
import { computed, defineComponent, h, type VNodeChild } from 'vue'
import { markdownNodes, type MarkdownNode } from './rendering/markdown'

function renderNode(node: MarkdownNode): VNodeChild {
  if (typeof node === 'string') return node
  return h(node.tag, {
    class: node.tag === 'div' ? 'markdown-table-scroll' : node.tokenClass,
    start: node.start,
    style: node.align ? { textAlign: node.align } : undefined,
  }, node.children.map(renderNode))
}

export default defineComponent({
  name: 'MarkdownReply',
  props: { source: { type: String, required: true } },
  setup(props) {
    const nodes = computed(() => markdownNodes(props.source))
    return () => h('article', { class: 'assistant markdown-reply' }, nodes.value.map(renderNode))
  },
})
</script>

<style scoped>
.markdown-reply {
  min-width: 0;
  max-width: 100%;
  font-size: 13px;
  line-height: 1.65;
  white-space: normal;
  overflow-wrap: anywhere;
}
.markdown-reply :deep(p) { margin: 0 0 .55em; }
.markdown-reply :deep(:is(h1, h2, h3, h4, h5, h6)) { margin: .9em 0 .4em; line-height: 1.4; font-weight: 600; }
.markdown-reply :deep(h1) { font-size: 17px; }
.markdown-reply :deep(h2) { font-size: 15px; }
.markdown-reply :deep(h3) { font-size: 14px; }
.markdown-reply :deep(:is(h4, h5, h6)) { font-size: 1em; }
.markdown-reply :deep(:is(ul, ol)) { padding-left: 1.65em; margin: .45em 0 .65em; }
.markdown-reply :deep(li), .markdown-reply :deep(li > p) { margin: .2em 0; }
.markdown-reply :deep(blockquote) { margin: .7em 0; padding: .1em 1em; border-left: 3px solid #606875; color: #aeb4bf; }
.markdown-reply :deep(code) {
  padding: .1em .3em;
  border-radius: 4px;
  background: #303237;
  font-family: Consolas, "Microsoft YaHei", monospace;
  font-size: .94em;
}
.markdown-reply :deep(pre) {
  max-width: 100%;
  overflow-x: auto;
  margin: .7em 0;
  padding: 12px 14px;
  border: 1px solid #393c42;
  border-radius: 8px;
  background: #25272b;
  white-space: pre;
  overflow-wrap: normal;
  line-height: 1.6;
}
.markdown-reply :deep(pre code) { padding: 0; background: none; white-space: inherit; }
.markdown-reply :deep(:is(.hljs-keyword, .hljs-literal, .hljs-tag)) { color: #d6a4ef; }
.markdown-reply :deep(:is(.hljs-string, .hljs-regexp, .hljs-attr)) { color: #a7d69a; }
.markdown-reply :deep(:is(.hljs-number, .hljs-symbol, .hljs-meta)) { color: #e6b786; }
.markdown-reply :deep(.hljs-comment) { color: #a0a7b2; }
.markdown-reply :deep(.hljs-deletion) { color: #ff918b; }
.markdown-reply :deep(.hljs-addition) { color: #89dd9e; }
.markdown-reply :deep(:is(.hljs-title, .hljs-name, .hljs-built_in, .hljs-type)) { color: #9cc9f5; }
.markdown-reply :deep(hr) { border: 0; border-top: 1px solid #424750; margin: 1.2em 0; }
.markdown-reply :deep(.markdown-table-scroll) { max-width: 100%; overflow-x: auto; margin: .7em 0; }
.markdown-reply :deep(:is(pre, .markdown-table-scroll)) { scrollbar-width: thin; scrollbar-color: #61666f transparent; }
.markdown-reply :deep(table) { border-collapse: collapse; font-size: inherit; }
.markdown-reply :deep(:is(th, td)) { border: 1px solid #424750; padding: .45em .75em; min-width: 6em; text-align: left; }
.markdown-reply :deep(th) { background: #25272b; }
.markdown-reply > :deep(:first-child) { margin-top: 0; }
.markdown-reply > :deep(:last-child) { margin-bottom: 0; }
</style>
