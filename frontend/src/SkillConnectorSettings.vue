<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { SkillInstallPreview, SkillSettingsCatalog } from './protocol'

const props = defineProps<{ ready: boolean; workspaceId: string }>()
const emit = defineEmits<{ 'busy-change': [busy: boolean] }>()

const sources: Record<string, string> = { builtin: '内置', user: '用户', project: '工作区' }
const contexts: Record<string, string> = { none: '无历史', recent: '最近对话', full: '会话摘要' }
const catalog = ref<SkillSettingsCatalog>()
const review = ref<{ workspaceId: string; preview: SkillInstallPreview }>()
const previewTitle = ref<HTMLElement>()
const importButton = ref<HTMLButtonElement>()
const error = ref('')
const status = ref('')
const loading = ref(false)
const busy = ref(false)
let scope = 0
let loadId = 0
let disposed = false

function setBusy(value: boolean) {
  busy.value = value
  if (!disposed) emit('busy-change', value)
}

async function refresh() {
  if (!props.ready || !props.workspaceId) return
  const id = ++loadId
  loading.value = true
  error.value = ''
  try {
    const response = await window.zhisway.listSkillSettings(props.workspaceId)
    if (id !== loadId) return
    if (!response.ok) throw new Error(response.message)
    catalog.value = response.value
  } catch (failure) {
    if (id === loadId) error.value = failure instanceof Error ? failure.message : '无法读取 Skill。'
  } finally {
    if (id === loadId) loading.value = false
  }
}

function discard(pending = review.value) {
  if (!pending) return
  if (pending === review.value) review.value = undefined
  void window.zhisway.discardSkillPreview(pending.workspaceId, pending.preview.id).catch(() => {})
}

function cancelImport() {
  discard()
  void nextTick(() => importButton.value?.focus())
}

async function beginImport() {
  if (busy.value || review.value || !props.workspaceId) return
  const workspaceId = props.workspaceId
  const current = scope
  error.value = ''
  status.value = ''
  setBusy(true)
  try {
    const response = await window.zhisway.previewSkill(workspaceId)
    if (!response.ok) throw new Error(response.message)
    if (!response.value) return
    const pending = { workspaceId, preview: response.value }
    if (current !== scope) {
      discard(pending)
      return
    }
    review.value = pending
    await nextTick(() => previewTitle.value?.focus())
  } catch (failure) {
    if (current === scope) error.value = failure instanceof Error ? failure.message : '无法预览 Skill。'
  } finally {
    setBusy(false)
  }
}

async function install() {
  const pending = review.value
  if (busy.value || !pending || pending.workspaceId !== props.workspaceId) return
  const current = scope
  error.value = ''
  setBusy(true)
  try {
    const response = await window.zhisway.installSkill(pending.workspaceId, pending.preview.id)
    if (current !== scope) return
    if (!response.ok) throw new Error(response.message)
    status.value = `已安装 ${response.value.name}。`
    await refresh()
  } catch (failure) {
    if (current === scope) error.value = failure instanceof Error ? failure.message : '无法安装 Skill。'
  } finally {
    discard(pending)
    setBusy(false)
    if (current === scope) void nextTick(() => importButton.value?.focus())
  }
}

function reset() {
  scope += 1
  loadId += 1
  discard()
  catalog.value = undefined
  loading.value = false
  error.value = ''
  status.value = ''
}

watch([() => props.ready, () => props.workspaceId], () => {
  reset()
  void refresh()
}, { immediate: true })
onBeforeUnmount(() => {
  if (busy.value) emit('busy-change', false)
  disposed = true
  reset()
})
</script>

<template>
  <section class="skill-settings" aria-label="Skill 管理">
    <p v-if="!ready" class="note">本机服务未连接。</p>
    <p v-else-if="!workspaceId" class="note">打开一个工作区后即可查看生效的 Skill。</p>
    <template v-else>
      <div class="actions">
        <button ref="importButton" type="button" :disabled="busy || !!review" @click="beginImport">
          <Icon name="plus" />导入 Skill
        </button>
        <button type="button" :disabled="loading || busy" @click="refresh">刷新 Skill</button>
      </div>
      <p v-if="error" class="note error" role="alert">{{ error }}</p>
      <p v-if="status" class="note" role="status">{{ status }}</p>
      <section v-if="review" class="review" aria-labelledby="skill-preview-title">
        <h2 id="skill-preview-title" ref="previewTitle" tabindex="-1">安装 {{ review.preview.name }}</h2>
        <p>{{ review.preview.description }}</p>
        <p class="note">导入的 Skill 保存到用户目录，可用于各个工作区。</p>
        <ul class="files" aria-label="安装文件">
          <li v-for="file in review.preview.files" :key="file">{{ file }}</li>
        </ul>
        <div class="actions review-actions">
          <button type="button" :disabled="busy" @click="cancelImport">取消导入</button>
          <button type="button" class="install" :disabled="busy" @click="install">安装到用户目录</button>
        </div>
      </section>
      <p v-if="loading && !catalog" class="note" role="status">正在读取 Skill…</p>
      <p v-else-if="catalog && !catalog.skills.length" class="note">当前没有可用的 Skill。</p>
      <ul v-if="catalog?.skills.length" class="catalog" aria-label="可用 Skill">
        <li v-for="skill in catalog.skills" :key="skill.name">
          <div class="skill-heading">
            <h2>{{ skill.name }}</h2>
            <span class="source">{{ sources[skill.source] }}</span>
          </div>
          <p>{{ skill.description }}</p>
          <p v-if="skill.mode === 'fork'" class="note">隔离回合 · {{ contexts[skill.context] }}</p>
        </li>
      </ul>
      <details v-if="catalog?.issues.length" class="issues">
        <summary>目录诊断（{{ catalog.issues.length }}）</summary>
        <ul>
          <li v-for="issue in catalog.issues" :key="[issue.source, issue.name, issue.message].join('/')">
            {{ sources[issue.source] }}{{ issue.name ? ` · ${issue.name}` : '' }}，{{ issue.message }}
          </li>
        </ul>
      </details>
    </template>
  </section>
</template>

<style scoped>
.skill-settings { display: grid; gap: 12px; min-width: 0; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.actions button {
  display: inline-flex; align-items: center; gap: 5px; min-height: 32px; padding: 4px 10px;
  border: 1px solid #494c53; background: #303237; font-size: 12px;
}
.actions svg { width: 15px; height: 15px; }
.actions .install { background: #e7e9ed; border-color: #e7e9ed; color: #252628; }
.review-actions { justify-content: flex-end; }
.catalog, .files { list-style: none; margin: 0; padding: 0; }
.catalog, .review { border: 1px solid #45474b; border-radius: 10px; }
.catalog li, .review { padding: 10px 12px; }
.catalog li + li { border-top: 1px solid #45474b; }
.skill-heading { display: flex; align-items: baseline; gap: 8px; }
h2 { margin: 0; font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
p, .issues { margin: 4px 0 0; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.source, .note { font-size: 12px; color: #b5bdcb; }
.source { flex: none; }
.error { color: #efbfa3; }
.files {
  max-height: 100px; overflow: auto; margin: 9px 0; padding: 7px 10px; border-radius: 6px;
  background: #222326; color: #bfc5cf; font-family: var(--font-mono, monospace); font-size: 12px; overflow-wrap: anywhere;
}
.issues summary { cursor: pointer; color: #c7cbd4; }
.issues ul { margin: 8px 0 0; padding-left: 18px; color: #b5bdcb; }
</style>
