<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { modelReasoningLevels, reasoningEffortLabels, type ReasoningEffort, type WorkspaceModel } from './protocol'

type PanelView = 'summary' | 'models' | 'efforts'

const props = defineProps<{ models: WorkspaceModel[]; disabled: boolean }>()
const model = defineModel<number>('model', { required: true })
const reasoning = defineModel<ReasoningEffort | 'default'>('reasoning', { required: true })
const emit = defineEmits<{ configure: [trigger: HTMLButtonElement] }>()
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const view = ref<PanelView | null>(null)
const selected = computed(() => props.models.find(item => item.id === model.value))
const reasoningLevels = computed(() => modelReasoningLevels(selected.value))
const efforts = computed(() => ['default' as const, ...reasoningLevels.value])
const modelName = computed(() => selected.value?.name || (props.models.length ? '选择模型' : '配置模型'))
const selectionTitle = computed(() => {
  const item = selected.value
  if (!item) return modelName.value
  const name = `${item.model} · ${item.provider}`
  return reasoningLevels.value.length ? `${name} · ${reasoningEffortLabels[reasoning.value]}` : name
})

async function showPanel(next: PanelView) {
  const previous = view.value
  view.value = next
  await nextTick()
  if (view.value !== next) return
  const selector = next === 'summary'
    ? previous === 'efforts' ? '[data-effort-row]' : '[data-model-row]'
    : '[aria-pressed="true"]'
  const option = panel.value?.querySelector<HTMLButtonElement>(selector)
    ?? panel.value?.querySelector<HTMLButtonElement>('[data-picker-option]')
    ?? panel.value?.querySelector<HTMLButtonElement>('button')
  option?.focus()
}

function closePanel(restoreFocus = false) {
  view.value = null
  if (restoreFocus) trigger.value?.focus()
}

function toggle() {
  if (!props.models.length && trigger.value) {
    emit('configure', trigger.value)
    return
  }
  if (view.value) closePanel()
  else if (!props.disabled) void showPanel('summary')
}

function chooseModel(item: WorkspaceModel) {
  model.value = item.id
  closePanel(true)
}

function chooseEffort(effort: ReasoningEffort | 'default') {
  reasoning.value = effort
  closePanel(true)
}

function dismiss(event: PointerEvent) {
  if (view.value && event.target instanceof Node && !root.value?.contains(event.target)) closePanel()
}

function focusOut(event: FocusEvent) {
  if (view.value && event.relatedTarget instanceof Node && !root.value?.contains(event.relatedTarget)) closePanel()
}

function handleKeydown(event: KeyboardEvent) {
  if (!view.value || event.isComposing) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    closePanel(true)
    return
  }
  const options = Array.from(panel.value?.querySelectorAll<HTMLButtonElement>('[data-picker-option]') ?? [])
  const index = options.indexOf(event.target as HTMLButtonElement)
  if (index < 0) return
  let next: number
  switch (event.key) {
    case 'ArrowDown': next = (index + 1) % options.length; break
    case 'ArrowUp': next = (index + options.length - 1) % options.length; break
    case 'Home': next = 0; break
    case 'End': next = options.length - 1; break
    default: return
  }
  event.preventDefault()
  options[next]?.focus()
}

watch(() => props.disabled || !props.models.length, disabled => { if (disabled) closePanel() })
watch(reasoningLevels, levels => {
  if (!levels.length && view.value === 'efforts') void showPanel('summary')
})
onMounted(() => document.addEventListener('pointerdown', dismiss))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismiss))
</script>

<template>
  <div ref="root" class="composer-picker" @focusout="focusOut" @keydown="handleKeydown">
    <button ref="trigger" type="button" class="picker-trigger" :aria-label="models.length ? '模型设置' : '配置模型'"
            aria-haspopup="dialog" :aria-expanded="models.length ? view !== null : undefined"
            :aria-controls="view ? 'composer-model-panel' : undefined" :disabled="disabled"
            :title="selectionTitle" @click="toggle">
      <span class="trigger-name">{{ modelName }}</span>
      <span v-if="reasoningLevels.length" class="trigger-effort">{{ reasoningEffortLabels[reasoning] }}</span>
      <Icon :name="models.length ? 'down' : 'settings'" />
    </button>
    <div v-if="view" id="composer-model-panel" ref="panel" class="picker-panel" role="dialog" aria-label="模型设置">
      <template v-if="view === 'summary'">
        <button class="picker-row" type="button" aria-label="选择模型" data-model-row @click="showPanel('models')">
          <span>模型</span>
          <span class="row-value" :title="selectionTitle">{{ modelName }}</span>
          <span class="row-arrow" aria-hidden="true">›</span>
        </button>
        <button v-if="reasoningLevels.length" class="picker-row" type="button" aria-label="选择推理等级"
                data-effort-row @click="showPanel('efforts')">
          <span>推理等级</span>
          <span class="row-value reasoning-value">{{ reasoningEffortLabels[reasoning] }}</span>
          <span class="row-arrow" aria-hidden="true">›</span>
        </button>
      </template>
      <template v-else>
        <button class="picker-row picker-back" type="button" aria-label="返回模型设置" @click="showPanel('summary')">
          <span aria-hidden="true">‹</span>
          {{ view === 'models' ? '模型' : '推理等级' }}
        </button>
        <div v-if="view === 'models'" role="group" aria-label="可用模型">
          <button v-for="item in models" :key="item.key" class="picker-row picker-option" type="button"
                  data-picker-option :aria-pressed="item.id === model" :aria-label="item.name + ' · ' + item.provider"
                  @click="chooseModel(item)">
            <span class="option-text">
              <span>{{ item.name }}</span>
              <span v-if="item.provider !== item.name" class="option-provider">{{ item.provider }}</span>
            </span>
            <span class="row-check" aria-hidden="true">{{ item.id === model ? '✓' : '' }}</span>
          </button>
        </div>
        <div v-else role="group" aria-label="推理等级">
          <button v-for="effort in efforts" :key="effort" class="picker-row picker-option" type="button"
                  data-picker-option :aria-pressed="reasoning === effort" @click="chooseEffort(effort)">
            <span :class="{ 'reasoning-value': reasoning === effort }">{{ reasoningEffortLabels[effort] }}</span>
            <span class="row-check" aria-hidden="true">{{ reasoning === effort ? '✓' : '' }}</span>
          </button>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.composer-picker {
  --reasoning-color: #c28cff;
  position: relative; flex: 0 1 auto; margin-left: auto; min-width: 0; max-width: min(260px, 58%);
}
.picker-trigger {
  display: flex; align-items: center; gap: 6px; width: 100%; min-height: 30px; padding: 4px 7px;
  border: 0; border-radius: 10px; background: transparent; color: #cdd0d4; font-size: 13px; white-space: nowrap;
}
.picker-trigger:hover:not(:disabled), .picker-trigger[aria-expanded='true'] { background: #ffffff10; }
.picker-trigger svg { width: 12px; height: 12px; color: #aaa; }
.picker-trigger[aria-expanded='true'] svg { transform: rotate(180deg); }
.trigger-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.trigger-effort { flex: none; color: var(--reasoning-color); }
.picker-panel {
  position: absolute; z-index: 5;
  /* Align with the send button's right edge, including the gap in the composer toolbar. */
  right: -41px; bottom: calc(100% + 10px);
  width: min(312px, calc(var(--chat-content-width, 338px) - 26px));
  max-height: min(330px, calc(100dvh - 130px)); overflow-y: auto; overscroll-behavior: contain;
  padding: 6px; border: 1px solid #4a4a4a; border-radius: 14px;
  background: #2a2a2a; box-shadow: 0 10px 24px #0007; scrollbar-width: thin;
}
.picker-row {
  display: flex; align-items: center; gap: 8px; width: 100%; min-height: 37px; padding: 7px 10px;
  border: 0; border-radius: 8px; background: transparent; color: #e2e4e7; font-size: 13px; text-align: left;
}
.picker-row:not(:disabled):hover { background: #ffffff0e; }
.picker-row:focus-visible, .picker-trigger:focus-visible { outline: 2px solid #bfcce2; outline-offset: -2px; }
.row-value {
  flex: 1; min-width: 0; overflow: hidden; color: #aeb0b4; text-align: right;
  text-overflow: ellipsis; white-space: nowrap;
}
.reasoning-value { color: var(--reasoning-color); }
.row-arrow { flex: none; color: #aeb0b4; font-size: 17px; line-height: 1; }
.picker-back { margin-bottom: 4px; color: #bdbfc4; }
.picker-back > span { font-size: 17px; line-height: 1; }
.picker-option { justify-content: space-between; }
.picker-option[aria-pressed='true'] { background: #ffffff10; }
.option-text { min-width: 0; display: grid; gap: 2px; overflow-wrap: anywhere; }
.option-provider { color: #aeb0b4; font-size: 11px; }
.row-check { flex: 0 0 14px; color: #d4d9e1; }
@media (max-width: 600px) {
  .composer-picker { max-width: min(190px, 58%); }
  .picker-trigger { gap: 4px; padding-inline: 6px; font-size: 11px; }
}
</style>
