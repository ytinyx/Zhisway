<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  modelReasoningLevels, reasoningEffortLabels, type DesktopModelProvider, type DiscoverProviderModelsInput,
  type ModelProviderCatalog, type ModelProviderInput, type ModelReasoning, type ModelReasoningMode,
} from './protocol'

const props = defineProps<{ ready: boolean }>()
const emit = defineEmits<{ changed: []; 'busy-change': [busy: boolean] }>()

type ModelDraft = { id: number; model: string; name: string; contextWindow: number | ''; reasoningMode: ModelReasoningMode }
type ProviderDraft = {
  original?: DesktopModelProvider
  name: string
  protocol: ModelProviderInput['protocol']
  baseUrl: string
  apiKey: string
  manualModel: string
  models: ModelDraft[]
}
type Mutation = 'save' | 'remove' | 'default'
type ModelDiscovery =
  | { state: 'loading' }
  | { state: 'error'; message: string }
  | { state: 'ready'; models: string[]; capabilities?: Record<string, ModelReasoning>; selected: string }
const savingText: Record<Mutation, string> = {
  save: '正在保存供应商…',
  remove: '正在删除供应商…',
  default: '正在设置默认模型…',
}

const catalog = ref<ModelProviderCatalog>()
const editor = ref<ProviderDraft>()
const discovery = ref<ModelDiscovery>()
const removal = ref<DesktopModelProvider>()
const mutation = ref<Mutation>()
const loading = ref(false)
const error = ref('')
const notice = ref('')
const defaultProviderId = ref('')
const defaultModel = ref('')
const addButton = ref<HTMLButtonElement>()
const editorHeading = ref<HTMLHeadingElement>()
const modelInput = ref<HTMLInputElement>()
const expandedModel = ref<number>()
const cancelRemoval = ref<HTMLButtonElement>()
const actionError = ref<HTMLElement>()
let returnFocus: HTMLButtonElement | null = null
let requestId = 0
let discoveryRequestId = 0
let modelRowId = 0

const busy = computed(() => loading.value || !!mutation.value)
const providers = computed(() => catalog.value?.providers ?? [])
const editing = computed(() => !!editor.value || !!removal.value)
const available = computed(() => props.ready && !!catalog.value && !busy.value)
const selectedProvider = computed(() => providers.value.find(provider => provider.id === defaultProviderId.value))
const active = computed(() => catalog.value?.default_model)
const activeProvider = computed(() => providers.value.find(provider => provider.id === active.value?.provider_id))
const activeModel = computed(() => activeProvider.value?.models.find(model => model.model === active.value?.model))
const hasDefaultChange = computed(() => !!defaultModel.value && !!selectedProvider.value
  && (active.value?.provider_id !== defaultProviderId.value || active.value?.model !== defaultModel.value))
const retainsKey = computed(() => {
  const draft = editor.value
  return !!draft?.original?.has_api_key && draft.original.protocol === draft.protocol
    && normalizedUrl(draft.original.base_url ?? '') === normalizedUrl(draft.baseUrl)
})
const loopback = computed(() => {
  const host = endpoint(editor.value?.baseUrl ?? '')?.hostname
  return !!host && (host === 'localhost' || host === '[::1]' || /^127(?:\.\d+){3}$/.test(host))
})
const keyHint = computed(() => {
  if (retainsKey.value) return '留空保留已保存的密钥。'
  if (loopback.value) return '本机回环地址可以留空。'
  return '请输入用于当前接口的 API 密钥。'
})
const manualReasoningSupported = computed(() => {
  const draft = editor.value
  const host = endpoint(draft?.baseUrl ?? '')?.hostname
  return draft?.protocol === 'openai' && host !== 'api.deepseek.com' && host !== 'api.xiaomimimo.com'
})
const modelsToAdd = computed(() => {
  const result = discovery.value
  if (result?.state !== 'ready') return []
  const existing = new Set(editor.value?.models.map(row => row.model))
  return result.models.filter(model => !existing.has(model))
})
const reasoningSources = { provider: '供应商接口', catalog: '模型能力目录', manual: '手动设置' }
const expandedReasoning = computed(() => {
  const draft = editor.value
  const row = draft?.models.find(item => item.id === expandedModel.value)
  if (!draft || !row || row.reasoningMode !== 'auto') return
  const current = discovery.value
  if (current?.state === 'ready' && current.models.includes(row.model)) {
    const capabilities = current.capabilities
    return capabilities && Object.hasOwn(capabilities, row.model) ? capabilities[row.model] : undefined
  }
  const original = draft.original
  if (original?.protocol === draft.protocol && normalizedUrl(original.base_url ?? '') === normalizedUrl(draft.baseUrl)
      && !draft.apiKey.trim()) {
    const existing = original.models.find(item => item.model === row.model)
    if (existing?.reasoning_source === 'provider' || existing?.reasoning_source === 'catalog') return existing
  }
})
const expandedLevels = computed(() => modelReasoningLevels(expandedReasoning.value))
const expandedReasoningSummary = computed(() => {
  if (!expandedLevels.value.length) return ''
  const names = expandedLevels.value.map(level => reasoningEffortLabels[level]).join('、')
  const fallback = expandedReasoning.value?.reasoning_default
  const defaultName = fallback && expandedLevels.value.includes(fallback) ? `，供应商默认${reasoningEffortLabels[fallback]}` : ''
  const source = expandedReasoning.value?.reasoning_source
  return `${source ? `${reasoningSources[source]} · ` : ''}${names}${defaultName}`
})

function endpoint(value: string) {
  try { return new URL(value.trim()) } catch { return null }
}

function normalizedUrl(value: string) {
  return (endpoint(value)?.href ?? value.trim()).replace(/\/+$/, '')
}

function enteredCredentials(draft: ProviderDraft) {
  const apiKey = draft.apiKey.trim()
  return apiKey || (loopback.value && !retainsKey.value) ? { api_key: apiKey } : {}
}

function modelDraft(model?: DesktopModelProvider['models'][number]): ModelDraft {
  const legacyManual = model?.reasoning && (!model.reasoning_levels || model.reasoning_source === 'manual')
  return {
    id: ++modelRowId,
    model: model?.model ?? '',
    name: model?.name !== model?.model ? model?.name ?? '' : '',
    contextWindow: model?.context_window_override || '',
    reasoningMode: model?.reasoning_mode ?? (legacyManual ? 'manual' : 'auto'),
  }
}

function applyCatalog(result: ModelProviderCatalog) {
  catalog.value = result
  const provider = result.providers.find(item => item.id === result.default_model?.provider_id)
    ?? result.providers[0]
  defaultProviderId.value = provider?.id ?? ''
  defaultModel.value = provider?.models.find(model => model.model === result.default_model?.model)?.model
    ?? provider?.models[0]?.model ?? ''
}

async function loadCatalog() {
  if (!props.ready || busy.value) return
  const current = ++requestId
  loading.value = true
  error.value = ''
  try {
    const result = await window.zhisway.listModelProviders()
    if (current !== requestId) return
    if (result.ok) applyCatalog(result.value)
    else error.value = result.message
  } catch {
    if (current === requestId) error.value = '暂时无法读取模型供应商。'
  } finally {
    if (current === requestId) loading.value = false
  }
}

async function updateCatalog(
  operation: Mutation,
  request: () => ReturnType<Window['zhisway']['listModelProviders']>,
  feedback: string,
) {
  if (!available.value) return false
  mutation.value = operation
  emit('busy-change', true)
  error.value = ''
  notice.value = ''
  try {
    const result = await request()
    if (!result.ok) {
      error.value = result.message
      return false
    }
    applyCatalog(result.value)
    notice.value = feedback
    emit('changed')
    return true
  } catch {
    error.value = '暂时无法保存模型设置，请重试。'
    return false
  } finally {
    mutation.value = undefined
    emit('busy-change', false)
    if (error.value) {
      await nextTick()
      actionError.value?.focus()
    }
  }
}

async function openEditor(event: MouseEvent, provider?: DesktopModelProvider) {
  if (!available.value || editing.value) return
  returnFocus = event.currentTarget as HTMLButtonElement
  error.value = ''
  notice.value = ''
  editor.value = {
    original: provider,
    name: provider?.name ?? '',
    protocol: provider?.protocol ?? 'openai',
    baseUrl: provider?.base_url ?? '',
    apiKey: '',
    manualModel: '',
    models: provider?.models.map(modelDraft) ?? [],
  }
  await nextTick()
  editorHeading.value?.focus()
}

async function closeEditor(removed = false) {
  const trigger = returnFocus
  returnFocus = null
  if (editor.value) editor.value.apiKey = ''
  editor.value = undefined
  expandedModel.value = undefined
  removal.value = undefined
  error.value = ''
  await nextTick()
  if (!removed && trigger?.isConnected && !trigger.disabled) trigger.focus()
  else addButton.value?.focus()
}

function clearDiscovery() {
  ++discoveryRequestId
  discovery.value = undefined
}

async function discoverModels() {
  const draft = editor.value
  if (!available.value || !draft || discovery.value?.state === 'loading') return
  const credentials = enteredCredentials(draft)
  if (!credentials.api_key && !retainsKey.value && !loopback.value) {
    discovery.value = { state: 'error', message: keyHint.value }
    return
  }
  const input: DiscoverProviderModelsInput = {
    protocol: draft.protocol,
    base_url: draft.baseUrl.trim() || null,
    ...(draft.original ? { provider_id: draft.original.id } : {}),
    ...credentials,
  }
  const current = ++discoveryRequestId
  discovery.value = { state: 'loading' }
  try {
    const result = await window.zhisway.discoverProviderModels(input)
    if (current !== discoveryRequestId) return
    discovery.value = result.ok
      ? { state: 'ready', models: [...new Set(result.value.models)], capabilities: result.value.capabilities, selected: '' }
      : { state: 'error', message: result.message }
  } catch {
    if (current === discoveryRequestId) {
      discovery.value = { state: 'error', message: '暂时无法获取模型列表，请重试。' }
    }
  }
}

function appendModel(draft: ProviderDraft, model: string) {
  if (draft.models.some(row => row.model === model)) return false
  draft.models.push({ ...modelDraft(), model })
  const result = discovery.value
  if (result?.state === 'ready' && result.selected === model) result.selected = ''
  return true
}

function addDiscoveredModel() {
  const draft = editor.value
  const result = discovery.value
  if (draft && result?.state === 'ready' && modelsToAdd.value.includes(result.selected)) {
    appendModel(draft, result.selected)
  }
}

function addModel() {
  const draft = editor.value
  const model = draft?.manualModel.trim()
  if (!draft || !model) return false
  if (!appendModel(draft, model)) {
    error.value = '该模型已添加。'
    modelInput.value?.focus()
    return false
  }
  draft.manualModel = ''
  error.value = ''
  modelInput.value?.focus()
  return true
}

function addModelOnEnter(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  addModel()
}

async function removeModel(index: number) {
  const models = editor.value?.models
  if (!models) return
  if (expandedModel.value === models[index].id) expandedModel.value = undefined
  models.splice(index, 1)
  await nextTick()
  modelInput.value?.focus()
}

function reasoningInput(row: ModelDraft) {
  const mode = row.reasoningMode === 'manual' && !manualReasoningSupported.value ? 'auto' : row.reasoningMode
  return { reasoning_mode: mode, ...(mode === 'manual' ? { reasoning: true } : {}) }
}

async function saveProvider() {
  const draft = editor.value
  if (!draft) return
  if (draft.manualModel.trim() && !addModel()) return
  if (!draft.models.length) {
    error.value = '请添加至少一个模型。'
    modelInput.value?.focus()
    return
  }
  const input: ModelProviderInput = {
    name: draft.name.trim(),
    protocol: draft.protocol,
    base_url: draft.baseUrl.trim() || null,
    models: draft.models.map(row => ({
      model: row.model.trim(),
      ...(row.name.trim() ? { name: row.name.trim() } : {}),
      ...(row.contextWindow !== '' ? { context_window: row.contextWindow } : {}),
      ...reasoningInput(row),
    })),
    ...enteredCredentials(draft),
  }
  const id = draft.original?.id
  if (await updateCatalog('save', () => id
    ? window.zhisway.updateModelProvider(id, input)
    : window.zhisway.addModelProvider(input), id ? '已更新供应商。' : '已添加供应商。')) {
    await closeEditor()
  }
}

async function requestRemoval(provider: DesktopModelProvider, event: MouseEvent) {
  if (!available.value || editing.value) return
  returnFocus = event.currentTarget as HTMLButtonElement
  error.value = ''
  notice.value = ''
  removal.value = provider
  await nextTick()
  cancelRemoval.value?.focus()
}

async function removeProvider() {
  const provider = removal.value
  if (provider && await updateCatalog('remove', () => window.zhisway.removeModelProvider(provider.id), '已删除供应商。')) {
    await closeEditor(true)
  }
}

async function saveDefault() {
  if (!hasDefaultChange.value) return
  await updateCatalog('default', () => window.zhisway.setDefaultModel(defaultProviderId.value, defaultModel.value), '已更新默认模型。')
}

function onEscape(event: KeyboardEvent) {
  if (!editing.value) return
  event.preventDefault()
  event.stopPropagation()
  if (!busy.value) void closeEditor()
}

watch([
  editor,
  () => editor.value?.protocol,
  () => editor.value?.baseUrl,
  () => editor.value?.apiKey,
  () => props.ready,
], clearDiscovery, { flush: 'sync' })
watch([editor, manualReasoningSupported], ([draft, supported]) => {
  if (!draft || supported) return
  for (const row of draft.models) {
    if (row.reasoningMode === 'manual') row.reasoningMode = 'auto'
  }
})
watch(() => props.ready, ready => {
  if (ready) void loadCatalog()
  else {
    ++requestId
    loading.value = false
  }
}, { immediate: true })
onBeforeUnmount(() => {
  ++requestId
  clearDiscovery()
  if (editor.value) editor.value.apiKey = ''
})
</script>

<template>
  <div class="model-provider-settings" :aria-busy="busy" @keydown.esc="onEscape">
    <p v-if="!editor" class="feedback" role="status">{{ loading ? '正在读取模型供应商…' : mutation ? savingText[mutation] : notice }}</p>
    <p v-if="!ready" class="feedback error" role="alert">本机服务未连接。</p>
    <div v-else-if="error && !editing" class="feedback-row">
      <p ref="actionError" class="feedback error" role="alert" tabindex="-1">{{ error }}</p>
      <button v-if="!catalog" type="button" class="action" :disabled="busy" @click="loadCatalog">重新加载</button>
    </div>

    <template v-if="catalog">
      <ul v-if="providers.length" class="provider-list" aria-label="已添加的供应商">
        <li v-for="provider in providers" :key="provider.id" class="provider-card">
          <div class="provider-row">
            <div class="provider-info">
              <div class="provider-title">
                <h2>{{ provider.name }}</h2>
                <span class="key-status" :class="{ 'has-key': provider.has_api_key }">
                  {{ provider.has_api_key ? '密钥已保存' : '未保存密钥' }}
                </span>
                <span>{{ provider.models.length }} 个模型</span>
              </div>
              <p class="endpoint" :title="provider.base_url ?? undefined">{{ provider.base_url || '使用协议默认地址' }}</p>
            </div>
            <div class="actions">
              <button type="button" class="action" :aria-label="'编辑 ' + provider.name" :disabled="!available || editing"
                      @click="openEditor($event, provider)">编辑</button>
              <button type="button" class="action danger" :aria-label="'删除 ' + provider.name" :disabled="!available || editing"
                      @click="requestRemoval(provider, $event)">删除</button>
            </div>
          </div>
          <div v-if="removal?.id === provider.id" class="provider-removal">
            <h3>删除「{{ provider.name }}」？</h3>
            <p class="hint">
              删除将移除该供应商的配置、密钥和模型。<template v-if="active?.provider_id === provider.id">当前默认模型设置也将清除。</template>
            </p>
            <p v-if="error" :ref="element => { actionError = element as HTMLElement | undefined }"
               class="feedback error" role="alert" tabindex="-1">{{ error }}</p>
            <div class="actions editor-actions">
              <button type="button" :ref="element => { cancelRemoval = element as HTMLButtonElement | undefined }"
                      class="action quiet" :disabled="busy" @click="closeEditor()">取消</button>
              <button type="button" class="action destructive" :disabled="!available" @click="removeProvider">删除供应商</button>
            </div>
          </div>
        </li>
      </ul>
      <p v-else-if="!editor" class="empty">还没有模型供应商。</p>

      <form v-if="editor" class="provider-editor" aria-labelledby="provider-editor-title" @submit.prevent="saveProvider">
        <h2 id="provider-editor-title" ref="editorHeading" tabindex="-1">{{ editor.original ? '编辑 ' + editor.original.name : '添加供应商' }}</h2>
        <p v-if="mutation" class="feedback" role="status">{{ savingText[mutation] }}</p>
        <p v-if="error" ref="actionError" class="feedback error" role="alert" tabindex="-1">{{ error }}</p>
        <fieldset :disabled="!available">
          <div class="field">
            <label for="provider-name">供应商名称</label>
            <input id="provider-name" v-model="editor.name" required maxlength="128" autocomplete="off" />
          </div>
          <div class="field">
            <label for="provider-protocol">协议</label>
            <select id="provider-protocol" v-model="editor.protocol">
              <option value="openai">OpenAI 兼容</option>
              <option value="anthropic">Anthropic 兼容</option>
            </select>
          </div>
          <div class="field">
            <label for="provider-url">API Base URL</label>
            <input id="provider-url" v-model="editor.baseUrl" type="url" maxlength="2048"
                   placeholder="留空使用协议默认地址" autocomplete="off" spellcheck="false" />
          </div>
          <div class="field">
            <label for="provider-key">API 密钥</label>
            <input id="provider-key" v-model="editor.apiKey" type="password" maxlength="4096" autocomplete="new-password"
                   :required="!retainsKey && !loopback" aria-describedby="provider-key-hint" />
            <p id="provider-key-hint" class="hint">{{ keyHint }}</p>
          </div>

          <div class="field model-section">
            <div class="model-section-header">
              <h3>模型</h3>
              <button type="button" class="action" :disabled="discovery?.state === 'loading'"
                      @click="discoverModels">获取可用模型</button>
            </div>
            <p v-if="discovery?.state === 'loading'" class="hint" role="status">正在获取可用模型…</p>
            <p v-else-if="discovery?.state === 'error'" class="hint discovery-error" role="alert">{{ discovery.message }}</p>
            <p v-else-if="discovery?.state === 'ready' && !modelsToAdd.length" class="hint" role="status">
              没有新的可用模型，可手动添加。
            </p>
            <ul v-if="editor.models.length" class="model-list" aria-label="已添加的模型">
              <li v-for="(row, index) in editor.models" :key="row.id" class="model-entry">
                <span>{{ row.model }}</span>
                <button type="button" class="action quiet" :aria-expanded="expandedModel === row.id"
                        @click="expandedModel = expandedModel === row.id ? undefined : row.id">选项</button>
                <button type="button" class="action quiet" :aria-label="'移除模型 ' + row.model" @click="removeModel(index)">移除</button>
                <div v-if="expandedModel === row.id" class="model-options">
                  <div class="field">
                    <label :for="'model-name-' + row.id">显示名称</label>
                    <input :id="'model-name-' + row.id" v-model="row.name" placeholder="可选" maxlength="128" autocomplete="off" />
                  </div>
                  <div class="field">
                    <label :for="'model-context-' + row.id">上下文（tokens）</label>
                    <input :id="'model-context-' + row.id" v-model.number="row.contextWindow" placeholder="可选" type="number" min="0" max="100000000" step="1" />
                  </div>
                  <div class="field reasoning-setting">
                    <label :for="'reasoning-mode-' + row.id">推理设置</label>
                    <select :id="'reasoning-mode-' + row.id" v-model="row.reasoningMode">
                      <option value="auto">自动识别</option>
                      <option v-if="manualReasoningSupported" value="manual">手动指定 Low、Medium、High</option>
                      <option value="disabled">隐藏推理选项</option>
                    </select>
                    <p v-if="row.reasoningMode === 'auto'" class="hint" role="status">
                      {{ expandedReasoningSummary || '可通过获取可用模型更新推理能力。' }}
                    </p>
                  </div>
                </div>
              </li>
            </ul>
            <label for="manual-model">模型 ID</label>
            <div class="model-input-row">
              <input id="manual-model" ref="modelInput" v-model="editor.manualModel" maxlength="512"
                     :required="!editor.models.length" autocomplete="off" spellcheck="false" @keydown.enter="addModelOnEnter" />
              <button type="button" class="action" :disabled="!editor.manualModel.trim()" @click="addModel">添加模型</button>
            </div>
            <template v-if="discovery?.state === 'ready' && modelsToAdd.length">
              <label for="discovered-model">可用模型</label>
              <div class="model-input-row">
                <select id="discovered-model" v-model="discovery.selected">
                  <option value="" disabled>选择模型 ID</option>
                  <option v-for="model in modelsToAdd" :key="model" :value="model">{{ model }}</option>
                </select>
                <button type="button" class="action" :disabled="!modelsToAdd.includes(discovery.selected)"
                        @click="addDiscoveredModel">添加所选模型</button>
              </div>
            </template>
          </div>
          <div class="actions editor-actions">
            <button type="button" class="action" @click="closeEditor()">取消</button>
            <button type="submit" class="action primary">保存供应商</button>
          </div>
        </fieldset>
      </form>

      <button v-else ref="addButton" type="button" class="action add-provider" :disabled="!available || editing" @click="openEditor($event)">
        <span class="add-sign" aria-hidden="true">+</span>添加供应商
      </button>

      <form v-if="!editor && providers.length" class="default-picker" aria-labelledby="default-model-title" @submit.prevent="saveDefault">
        <h2 id="default-model-title">默认模型</h2>
        <p class="default-summary">{{ activeProvider && activeModel ? activeProvider.name + ' · ' + activeModel.name : '尚未设置' }}</p>
        <fieldset class="default-fields" :disabled="!available || editing">
          <div class="field">
            <label for="default-provider">供应商</label>
            <select id="default-provider" v-model="defaultProviderId" @change="defaultModel = selectedProvider?.models[0]?.model ?? ''">
              <option v-for="provider in providers" :key="provider.id" :value="provider.id">{{ provider.name }}</option>
            </select>
          </div>
          <div class="field">
            <label for="default-model">模型</label>
            <select id="default-model" v-model="defaultModel">
              <option v-for="model in selectedProvider?.models ?? []" :key="model.model" :value="model.model">{{ model.name }}</option>
            </select>
          </div>
          <button type="submit" class="action primary" :disabled="!hasDefaultChange">设为默认</button>
        </fieldset>
      </form>
    </template>
  </div>
</template>

<style scoped>
.model-provider-settings { font-size: 13px; }
.feedback, .empty, .default-summary { margin: 8px 0 14px; color: #b5bdcb; line-height: 1.55; overflow-wrap: anywhere; }
.feedback:empty { display: none; }
.feedback:focus { outline: none; }
.feedback.error { color: #efbfa3; }
.feedback-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.provider-list, .model-list { margin: 0; padding: 0; list-style: none; }
.provider-card { padding: 10px 12px; border: 1px solid #ffffff24; border-radius: 11px; }
.provider-card + .provider-card { margin-top: 8px; }
.provider-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px 16px; }
.provider-info { flex: 1 1 225px; min-width: 0; }
.provider-title, .actions, .model-input-row { display: flex; align-items: center; gap: 8px; }
.provider-title, .actions { flex-wrap: wrap; }
.provider-title { overflow-wrap: anywhere; }
h2 { margin: 0; font-size: 16px; font-weight: 600; }
h3 { margin: 0; font-size: 14px; font-weight: 600; }
.provider-title span, .endpoint, .hint { color: #a7afbd; font-size: 12px; line-height: 1.55; overflow-wrap: anywhere; }
.endpoint { margin: 4px 0 0; }
.key-status { display: inline-flex; align-items: center; gap: 5px; }
.key-status::before { content: ''; flex: 0 0 6px; height: 6px; border-radius: 50%; background: #868686; }
.key-status.has-key::before { background: #69c697; }
.action {
  min-height: 34px; padding: 6px 11px; border: 1px solid #555; border-radius: 8px;
  background: #ffffff08; color: #edf0f5; font-size: 13px; white-space: nowrap;
}
.action.primary { border-color: #ddd; background: #ddd; color: #222; }
.action.danger, .action.destructive { border-color: transparent; background: transparent; color: #eea7a0; }
.action.quiet { min-height: 28px; padding: 3px 6px; border-color: transparent; background: transparent; color: #b5bdcb; }
.action:not(:disabled):hover { filter: brightness(1.15); }
.action:disabled { opacity: .5; }
.add-provider {
  display: flex; align-items: center; justify-content: center; gap: 7px;
  width: 100%; min-height: 43px; margin-top: 10px; border: 1px dashed #666;
  border-radius: 12px; background: transparent; color: #d9dce3;
}
.add-sign { font-size: 17px; line-height: 1; }
.default-picker { margin-top: 18px; padding-top: 14px; border-top: 1px solid var(--line); }
.provider-editor { margin-top: 12px; padding: 14px; border: 1px solid var(--line); border-radius: 11px; background: #303030; }
.provider-editor h2 { scroll-margin-top: 12px; }
.provider-editor h2:focus { outline: none; }
.provider-removal { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--line); }
.provider-removal h3 { color: #efbfa3; }
.hint { margin: 6px 0 0; }
fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
.field { min-width: 0; margin-top: 11px; }
.field label { display: block; margin: 0 0 6px; font-size: 13px; }
.field input, .field select {
  width: 100%; min-width: 0; min-height: 38px; padding: 7px 10px;
  border: 1px solid #585858; border-radius: 8px; background: #202020; color: inherit; font-size: 13px;
}
.field input:focus-visible, .field select:focus-visible { outline: 2px solid #bfcce2; outline-offset: 2px; }
.model-section-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.discovery-error { color: #efbfa3; }
.model-list { margin: 8px 0 12px; border: 1px solid var(--line); border-radius: 8px; }
.model-entry { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: 6px 8px; padding: 5px 9px; }
.model-entry + .model-entry { border-top: 1px solid var(--line); }
.model-entry > span { overflow-wrap: anywhere; }
.model-options { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; padding-bottom: 6px; }
.model-options .field { margin-top: 0; }
.reasoning-setting { grid-column: 1 / -1; }
.model-input-row { margin-bottom: 10px; }
.model-input-row input, .model-input-row select { flex: 1; }
.editor-actions { margin-top: 18px; justify-content: flex-end; }
.default-fields { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; align-items: end; gap: 8px; }
.default-fields .field { margin-top: 0; }
.default-fields .action { min-height: 38px; }
@media (max-width: 600px) {
  .provider-editor { padding: 11px; }
  .default-fields { grid-template-columns: minmax(0, 1fr); }
  .default-fields .action { justify-self: end; }
}
</style>
