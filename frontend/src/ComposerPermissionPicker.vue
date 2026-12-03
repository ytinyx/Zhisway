<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import type { PermissionMode } from './protocol'

const mode = defineModel<PermissionMode>({ required: true })
const options = {
  default: { label: '默认权限', detail: '默认允许读取，写入和执行命令前询问。', icon: 'shield' },
  acceptEdits: { label: '接受编辑', detail: '默认允许编辑文件，执行命令前询问。', icon: 'edit' },
  plan: { label: '计划模式', detail: '使用只读工具检查项目和制定计划。', icon: 'doc' },
  bypassPermissions: { label: '跳过常规确认', detail: '默认允许写入和执行命令，显式规则仍生效。', icon: 'shield' },
} satisfies Record<PermissionMode, { label: string; detail: string; icon: string }>

const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const menu = ref<HTMLElement>()
const open = ref(false)

async function toggle() {
  open.value = !open.value
  if (open.value) {
    await nextTick()
    menu.value?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus()
  }
}

function close(restoreFocus = false) {
  open.value = false
  if (restoreFocus) trigger.value?.focus()
}

function choose(value: PermissionMode) {
  mode.value = value
  close(true)
}

function navigate(event: KeyboardEvent) {
  const backToTrigger = event.key === 'Tab' && event.shiftKey && menu.value?.contains(event.target as Node)
  if (event.key === 'Escape' || backToTrigger) {
    event.stopPropagation()
    event.preventDefault()
    close(true)
    return
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  const items = Array.from(menu.value?.querySelectorAll('button') ?? [])
  const current = items.indexOf(document.activeElement as HTMLButtonElement)
  const step = event.key === 'ArrowDown' ? 1 : -1
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : (current + step + items.length) % items.length
  event.preventDefault()
  items[next]?.focus()
}

function dismiss(event: PointerEvent) {
  if (!root.value?.contains(event.target as Node)) close()
}

function focusOut(event: FocusEvent) {
  if (event.relatedTarget && !root.value?.contains(event.relatedTarget as Node)) close()
}

onMounted(() => document.addEventListener('pointerdown', dismiss))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismiss))
</script>

<template>
  <div ref="root" class="permission-picker" @focusout="focusOut" @keydown="open && navigate($event)">
    <button ref="trigger" type="button" class="permission-trigger" :class="{ 'mode-caution': mode === 'bypassPermissions' }"
            :aria-label="options[mode].label + '，下一轮权限模式'" aria-haspopup="menu" :aria-expanded="open"
            :aria-controls="open ? 'composer-permission-menu' : undefined" title="消息发送时生效" @click="toggle">
      <Icon :name="options[mode].icon" />
      <span>{{ options[mode].label }}</span>
      <Icon name="down" :class="{ rotated: open }" />
    </button>
    <div v-if="open" id="composer-permission-menu" ref="menu" class="permission-menu" role="menu" aria-labelledby="composer-permission-heading">
      <span id="composer-permission-heading" class="permission-heading">下一轮权限</span>
      <button v-for="(option, value) in options" :key="value" type="button" role="menuitemradio" tabindex="-1" class="permission-choice"
              :aria-checked="mode === value" :aria-label="option.label" :aria-describedby="'permission-description-' + value"
              :class="{ 'mode-caution': value === 'bypassPermissions' }" @click="choose(value)">
        <Icon :name="option.icon" />
        <span class="permission-copy">
          <span>{{ option.label }}</span>
          <small :id="'permission-description-' + value">{{ option.detail }}</small>
        </span>
        <Icon v-if="mode === value" class="permission-current" name="checked" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.permission-picker { position: relative; min-width: 0; }
.permission-trigger {
  display: flex; align-items: center; gap: 6px; max-width: 100%; min-height: 29px; padding: 3px 7px;
  border: 0; border-radius: 7px; background: transparent; color: #c9ccd3; font-size: 12px;
}
.permission-trigger span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.permission-trigger[aria-expanded='true'], .permission-trigger:hover { background: #3e4249; }
.permission-trigger svg { width: 14px; height: 14px; }
.permission-trigger .rotated { transform: rotate(180deg); }
.permission-menu {
  position: absolute; z-index: 3; inset: auto auto calc(100% + 10px) 0;
  display: grid; gap: 3px; width: min(300px, calc(100vw - 48px)); padding: 6px;
  border: 1px solid #474c55; border-radius: 12px; background: #25282e; box-shadow: 0 10px 26px #0007;
}
.permission-heading { padding: 5px 8px; color: #aeb3bd; font-size: 12px; }
.permission-choice {
  display: grid; grid-template-columns: 16px minmax(0, 1fr) 16px; gap: 8px; align-items: start;
  padding: 6px 8px; border: 0; border-radius: 7px; color: #e4e7ef; text-align: left; font-size: 13px; line-height: 1.45;
}
.permission-choice[aria-checked='true'] { background: #303641; }
.permission-choice:is(:hover, :focus-visible) { outline: 0; background: #3b4350; }
.permission-choice svg { margin-top: 2px; color: #aebbd1; }
.permission-choice .permission-current { color: #bcd2f8; }
.permission-copy { display: grid; gap: 1px; }
.permission-copy small { color: #acb3be; font-size: 11px; }
.mode-caution, .mode-caution svg, .mode-caution .permission-current { color: #e7b68a; }
</style>
