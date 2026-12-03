<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { ReasoningEffort, WorkspaceModel } from './protocol'

const props = defineProps<{ models: WorkspaceModel[]; disabled: boolean }>()
const model = defineModel<number>('model', { required: true })
const reasoning = defineModel<ReasoningEffort | 'default'>('reasoning', { required: true })
const emit = defineEmits<{ configure: [trigger: HTMLButtonElement] }>()
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const modelSelect = ref<HTMLSelectElement>()
const open = ref(false)
const selected = computed(() => props.models.find(item => item.id === model.value))
const groups = computed(() => {
  const providers = new Map<string, WorkspaceModel[]>()
  for (const item of props.models) {
    if (!providers.has(item.provider)) providers.set(item.provider, [])
    providers.get(item.provider)!.push(item)
  }
  return providers
})
const efforts = { default: '默认', low: '低', medium: '中', high: '高' }

async function toggle() {
  if (!props.models.length && trigger.value) {
    emit('configure', trigger.value)
    return
  }
  open.value = !open.value
  if (open.value) {
    await nextTick()
    modelSelect.value?.focus()
  }
}

function dismiss(event: PointerEvent) {
  if (!root.value?.contains(event.target as Node)) open.value = false
}

function focusOut(event: FocusEvent) {
  if (event.relatedTarget && !root.value?.contains(event.relatedTarget as Node)) open.value = false
}

function escape(event: KeyboardEvent) {
  if (!open.value) return
  event.stopPropagation()
  event.preventDefault()
  open.value = false
  trigger.value?.focus()
}

watch(() => props.disabled || !props.models.length, disabled => { if (disabled) open.value = false })
onMounted(() => document.addEventListener('pointerdown', dismiss))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismiss))
</script>

<template>
  <div ref="root" class="model-picker" @focusout="focusOut" @keydown.esc="escape">
    <button ref="trigger" type="button" class="model-trigger" :aria-label="models.length ? '模型设置' : '配置模型'"
            :aria-expanded="models.length ? open : undefined" :disabled="disabled"
            :title="selected ? `${selected.provider} · ${selected.model}` : undefined" @click="toggle">
      <span class="model-trigger-name">{{ selected?.name || (models.length ? '选择模型' : '配置模型') }}</span>
      <span v-if="selected?.reasoning" class="reasoning-label">{{ efforts[reasoning] }}</span>
      <Icon :name="models.length ? 'down' : 'settings'" :class="{ rotated: open }" />
    </button>
    <div v-if="open" class="model-panel" role="group" aria-label="聊天模型设置">
      <label class="model-row">
        <span>模型</span>
        <select ref="modelSelect" v-model="model" aria-label="选择模型">
          <option :value="-1" disabled>选择模型</option>
          <optgroup v-for="[provider, items] in groups" :key="provider" :label="provider">
            <option v-for="item in items" :key="item.key" :value="item.id">{{ item.name }}</option>
          </optgroup>
        </select>
      </label>
      <label v-if="selected?.reasoning" class="model-row">
        <span>推理等级</span>
        <select v-model="reasoning" aria-label="推理等级" class="reasoning-label">
          <option v-for="(label, value) in efforts" :key="value" :value="value">{{ label }}</option>
        </select>
      </label>
    </div>
  </div>
</template>

<style scoped>
.model-picker { position: relative; margin-left: auto; min-width: 0; max-width: 58%; }
.model-trigger {
  display: flex; align-items: center; gap: 6px; max-width: 100%; min-height: 29px; padding: 3px 7px;
  border: 0; border-radius: 7px; background: transparent; color: #c9ccd3; font-size: 12px;
}
.model-trigger[aria-expanded='true'], .model-trigger:not(:disabled):hover { background: #44464b; color: #f4f5f7; }
.model-trigger-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-trigger svg { width: 14px; height: 14px; flex: none; }
.model-trigger .rotated { transform: rotate(180deg); }
.reasoning-label { color: #c7afea; flex: none; }
.model-panel {
  position: absolute; z-index: 2; right: -6px; bottom: calc(100% + 10px); width: min(292px, calc(100vw - 80px));
  display: grid; gap: 4px; padding: 7px; border: 1px solid #4b4d53; border-radius: 12px;
  background: #2b2c30; box-shadow: 0 9px 26px #0006;
}
.model-row { display: grid; grid-template-columns: 4.4em minmax(0, 1fr); align-items: center; gap: 10px; padding: 4px 5px; font-size: 13px; }
.model-row select { min-width: 0; width: 100%; padding: 4px 7px; min-height: 30px; background: #25262a; border-color: #494b50; font-size: 13px; }
.model-row select:focus-visible { outline: 1px solid #a9b8d4; outline-offset: 1px; }
</style>
