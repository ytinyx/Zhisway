<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { DesktopModelProvider, ModelProviderCatalog, ModelProviderInput } from './protocol'

const props = defineProps<{ ready: boolean }>()
const emit = defineEmits<{ changed: []; 'busy-change': [busy: boolean] }>()

type ModelDraft = { id: number; model: string; name: string; contextWindow: number | ''; reasoning: boolean }
type ProviderDraft = {
  original?: DesktopModelProvider
  name: string
  protocol: ModelProviderInput['protocol']
  baseUrl: string
  apiKey: string
  models: ModelDraft[]
}
type Mutation = 'save' | 'remove' | 'default'
const savingText: Record<Mutation, string> = {
  save: '正在保存供应商…',
  remove: '正在删除供应商…',
  default: '正在设置默认模型…',
}

const catalog = ref<ModelProviderCatalog>()
const editor = ref<ProviderDraft>()
const removal = ref<DesktopModelProvider>()
const mutation = ref<Mutation>()
const loading = ref(false)
const error = ref('')
const notice = ref('')
const defaultProviderId = ref('')
const defaultModel = ref('')
const addButton = ref<HTMLButtonElement>()
const form = ref<HTMLFormElement>()
const nameInput = ref<HTMLInputElement>()
const cancelRemoval = ref<HTMLButtonElement>()
const actionError = ref<HTMLElement>()
let returnFocus: HTMLButtonElement | null = null
let requestId = 0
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
const reasoningSupported = computed(() => editor.value?.protocol === 'openai'
  && endpoint(editor.value.baseUrl)?.hostname !== 'api.deepseek.com')

function endpoint(value: string) {
  try { return new URL(value.trim()) } catch { return null }
}

function normalizedUrl(value: string) {
  return (endpoint(value)?.href ?? value.trim()).replace(/\/+$/, '')
}

function modelDraft(model?: DesktopModelProvider['models'][number]): ModelDraft {
  return {
    id: ++modelRowId,
    model: model?.model ?? '',
    name: model?.name !== model?.model ? model?.name ?? '' : '',
    contextWindow: model?.context_window_override || '',
    reasoning: model?.reasoning ?? false,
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
    models: provider?.models.length ? provider.models.map(modelDraft) : [modelDraft()],
  }
  await nextTick()
  nameInput.value?.focus()
}

async function closeEditor(removed = false) {
  const trigger = returnFocus
  returnFocus = null
  if (editor.value) editor.value.apiKey = ''
  editor.value = undefined
  removal.value = undefined
  error.value = ''
  await nextTick()
  if (!removed && trigger?.isConnected && !trigger.disabled) trigger.focus()
  else addButton.value?.focus()
}

async function addModel() {
  const draft = editor.value
  if (!draft) return
  const row = modelDraft()
  draft.models.push(row)
  await nextTick()
  form.value?.querySelector<HTMLInputElement>('#provider-model-' + row.id)?.focus()
}

async function removeModel(index: number) {
  const models = editor.value?.models
  if (!models || models.length < 2) return
  models.splice(index, 1)
  const next = models[Math.min(index, models.length - 1)]
  await nextTick()
  form.value?.querySelector<HTMLInputElement>('#provider-model-' + next.id)?.focus()
}

async function saveProvider() {
  const draft = editor.value
  if (!draft) return
  const apiKey = draft.apiKey.trim()
  const input: ModelProviderInput = {
    name: draft.name.trim(),
    protocol: draft.protocol,
    base_url: draft.baseUrl.trim() || null,
    models: draft.models.map(row => ({
      model: row.model.trim(),
      ...(row.name.trim() ? { name: row.name.trim() } : {}),
      ...(row.contextWindow !== '' ? { context_window: row.contextWindow } : {}),
      ...(row.reasoning && reasoningSupported.value ? { reasoning: true } : {}),
    })),
    ...(apiKey || (loopback.value && !retainsKey.value) ? { api_key: apiKey } : {}),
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

watch(() => props.ready, ready => {
  if (ready) void loadCatalog()
  else {
    ++requestId
    loading.value = false
  }
}, { immediate: true })
onBeforeUnmount(() => {
  ++requestId
  if (editor.value) editor.value.apiKey = ''
})
</script>

<template>
  <div class="model-provider-settings" :aria-busy="busy" @keydown.esc="onEscape">
    <p class="feedback" role="status">{{ loading ? '正在读取模型供应商…' : mutation ? savingText[mutation] : notice }}</p>
    <p v-if="!ready" class="feedback error" role="alert">本机服务未连接。</p>
    <div v-else-if="error && !editing" class="feedback-row">
      <p ref="actionError" class="feedback error" role="alert" tabindex="-1">{{ error }}</p>
      <button v-if="!catalog" type="button" class="action" :disabled="busy" @click="loadCatalog">重新加载</button>
    </div>

    <form v-if="editor" ref="form" class="provider-editor" aria-labelledby="provider-editor-title" @submit.prevent="saveProvider">
      <h2 id="provider-editor-title">{{ editor.original ? '编辑供应商' : '添加供应商' }}</h2>
      <fieldset :disabled="!available">
        <div class="provider-fields">
          <label>
            <span>供应商名称</span>
            <input ref="nameInput" v-model="editor.name" required maxlength="128" type="text" autocomplete="off" />
          </label>
          <label>
            <span>协议</span>
            <select v-model="editor.protocol" aria-label="协议">
              <option value="openai">OpenAI 兼容</option>
              <option value="anthropic">Anthropic 兼容</option>
            </select>
          </label>
          <label>
            <span>接口地址</span>
            <input v-model="editor.baseUrl" type="url" maxlength="2048" placeholder="留空使用协议默认地址" autocomplete="off" spellcheck="false" />
          </label>
          <label>
            <span>API 密钥</span>
            <input v-model="editor.apiKey" type="password" maxlength="4096" autocomplete="new-password"
                   :required="!retainsKey && !loopback" aria-describedby="provider-key-hint" />
          </label>
        </div>
        <p id="provider-key-hint" class="hint">{{ keyHint }}</p>
        <h3>模型</h3>
        <div v-for="(row, index) in editor.models" :key="row.id" class="model-fields"
             role="group" :aria-label="'模型 ' + (index + 1)">
          <div class="model-grid">
            <label>
              <span>模型 ID</span>
              <input :id="'provider-model-' + row.id" v-model="row.model" required maxlength="512" type="text" autocomplete="off" spellcheck="false" />
            </label>
            <label>
              <span>显示名称</span>
              <input v-model="row.name" placeholder="可选" maxlength="128" type="text" autocomplete="off" />
            </label>
            <label>
              <span>上下文（tokens）</span>
              <input v-model.number="row.contextWindow" placeholder="可选" type="number" min="0" max="100000000" step="1" />
            </label>
            <button v-if="editor.models.length > 1" class="icon-button remove-model" type="button"
                    :aria-label="'移除模型 ' + (index + 1)" title="移除模型" @click="removeModel(index)">
              <Icon name="close" />
            </button>
          </div>
          <label v-if="reasoningSupported" class="reasoning-toggle">
            <input v-model="row.reasoning" type="checkbox" />
            <span>支持推理等级（reasoning_effort）</span>
          </label>
        </div>
        <button type="button" class="action add-model" @click="addModel"><span class="add-sign" aria-hidden="true">+</span>添加模型</button>
      </fieldset>
      <p v-if="error" ref="actionError" class="feedback error" role="alert" tabindex="-1">{{ error }}</p>
      <div class="actions editor-actions">
        <button type="button" class="action quiet" :disabled="busy" @click="closeEditor()">取消</button>
        <button type="submit" class="action primary" :disabled="!available">保存</button>
      </div>
    </form>

    <template v-if="catalog">
      <ul v-if="providers.length" class="provider-list">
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
      <button ref="addButton" type="button" class="add-provider" :disabled="!available || editing" @click="openEditor($event)">
        <span class="add-sign" aria-hidden="true">+</span>添加供应商
      </button>

      <form v-if="providers.length" class="default-picker" aria-labelledby="default-model-title" @submit.prevent="saveDefault">
        <h2 id="default-model-title">默认模型</h2>
        <p class="default-summary">{{ activeProvider && activeModel ? activeProvider.name + ' · ' + activeModel.name : '尚未设置' }}</p>
        <fieldset class="default-fields" :disabled="!available || editing">
          <label>
            <span>供应商</span>
            <select v-model="defaultProviderId" aria-label="供应商" @change="defaultModel = selectedProvider?.models[0]?.model ?? ''">
              <option v-for="provider in providers" :key="provider.id" :value="provider.id">{{ provider.name }}</option>
            </select>
          </label>
          <label>
            <span>模型</span>
            <select v-model="defaultModel" aria-label="模型">
              <option v-for="model in selectedProvider?.models ?? []" :key="model.model" :value="model.model">{{ model.name }}</option>
            </select>
          </label>
          <button type="submit" class="action primary" :disabled="!hasDefaultChange">设为默认</button>
        </fieldset>
      </form>
    </template>
  </div>
</template>

<style scoped>
.model-provider-settings { --card-border: #3d3f44; --secondary-text: #b6bdc8; font-size: 13px; }
.feedback, .empty, .endpoint, .hint, .default-summary { margin: 0; color: var(--secondary-text); line-height: 1.5; overflow-wrap: anywhere; }
.feedback, .empty { margin-bottom: 12px; }
.feedback:empty { margin: 0; }
.feedback:focus { outline: none; }
.feedback.error { color: #f6b3ac; }
.feedback-row { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.provider-list { display: grid; gap: 8px; list-style: none; margin: 0 0 10px; padding: 0; }
.provider-card, .provider-editor { border: 1px solid var(--card-border); border-radius: 10px; }
.provider-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px; }
.provider-info { min-width: 0; }
.provider-title { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; color: var(--secondary-text); font-size: 12px; }
.provider-title h2 { margin: 0; color: #edf0f5; font-size: 15px; font-weight: 600; overflow-wrap: anywhere; }
.endpoint {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2;
  overflow: hidden; margin-top: 4px; font-size: 12px;
}
.key-status { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.key-status.has-key::before { content: ''; width: 5px; height: 5px; border-radius: 50%; background: #72bd90; }
.actions { display: flex; align-items: center; gap: 6px; }
.action, .add-provider {
  display: inline-flex; align-items: center; justify-content: center; gap: 5px;
  min-height: 33px; padding: 4px 10px; border: 1px solid #494c53; border-radius: 7px;
  background: #303237; white-space: nowrap;
}
.action:is(.quiet, .danger) { border-color: transparent; background: transparent; }
.action.danger { color: #ffb6b2; }
.action.primary { color: #1d222b; background: #edf0f5; border-color: #edf0f5; font-weight: 600; }
.action.primary:not(:disabled):hover { background: #cddcf0; border-color: #cddcf0; }
.action.destructive { color: #ffd4d1; background: #522e30; border-color: #703c40; }
.action.destructive:not(:disabled):hover { background: #673639; }
.add-provider { min-height: 39px; width: 100%; border-style: dashed; background: transparent; }
.add-sign { font-size: 17px; font-weight: 400; line-height: 1; }
.default-picker { margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--card-border); }
.default-picker h2, .provider-editor h2 { font-size: 15px; margin: 0 0 6px; font-weight: 600; }
.default-fields, .provider-fields, .model-grid { display: grid; align-items: end; gap: 10px; }
.default-fields { grid-template-columns: repeat(2, minmax(0, 1fr)) auto; margin-top: 12px; }
fieldset { padding: 0; border: 0; min-width: 0; margin-inline: 0; margin-bottom: 0; }
.provider-fields { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
.provider-editor { margin-bottom: 12px; padding: 13px; background: #242528; }
.provider-editor h2 { margin-bottom: 12px; }
.provider-editor h3, .provider-removal h3 { margin: 0; font-size: 13px; font-weight: 600; }
.provider-editor h3 { margin-top: 15px; }
.provider-removal { padding: 12px; border-top: 1px solid var(--card-border); background: #282326; border-radius: 0 0 9px 9px; }
.hint { margin-top: 6px; font-size: 12px; }
.provider-removal .feedback, .provider-editor .feedback { margin-top: 10px; }
.model-fields { margin-top: 8px; padding: 9px; border: 1px solid var(--card-border); border-radius: 7px; }
.model-grid { grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr) minmax(0, .9fr) auto; }
label { display: grid; gap: 5px; min-width: 0; }
label:not(.reasoning-toggle) :is(input, select) {
  width: 100%; min-height: 33px; padding: 4px 8px; border: 1px solid #494c53; border-radius: 7px; background: #202124;
}
.reasoning-toggle { display: flex; align-items: center; gap: 6px; width: fit-content; margin-top: 8px; font-size: 12px; color: var(--secondary-text); }
.reasoning-toggle input { margin: 0; }
.remove-model { align-self: end; margin-bottom: 2px; }
.add-model { margin-top: 8px; }
.editor-actions { margin-top: 12px; justify-content: end; }
@media (max-width: 680px) {
  .model-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .remove-model { justify-self: end; }
}
@media (max-width: 430px) {
  .provider-row { align-items: start; }
  .provider-row .actions { flex-direction: column; }
  .default-fields, .provider-fields { grid-template-columns: minmax(0, 1fr); }
  .default-fields button { justify-self: start; }
}
</style>
