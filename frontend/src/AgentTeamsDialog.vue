<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import type { PermissionMode, SubagentRole, TeamAction, TeamSnapshot, TeamSummary } from './protocol'

const props = defineProps<{
  ready: boolean; workspaceId: string; sessionId: string; workspaceName: string;
  disabledReason: string; mode: PermissionMode; modelKey?: string;
}>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const heading = ref<HTMLHeadingElement>()
const snapshot = ref<TeamSnapshot>()
const cleanup = ref<Record<string, string>>()
const roles = ref<SubagentRole[]>([])
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const readError = ref('')
const notice = ref('')
const teamName = ref('')
const memberName = ref('')
const memberRole = ref('explore')
const memberPrompt = ref('')
const planRequired = ref(false)
const taskTitle = ref('')
const taskDescription = ref('')
const target = ref('')
const message = ref('')
const planFeedback = ref<Record<string, string>>({})
const closingTeam = ref<TeamSummary>()
const forceClose = ref(false)
const tabs = [{ id: 'members', title: '队员' }, { id: 'tasks', title: '任务板' }, { id: 'mail', title: '邮箱' }] as const
const activeTab = ref<typeof tabs[number]['id']>('members')
const team = computed(() => snapshot.value?.team)
const recipients = computed(() => (snapshot.value?.members ?? []).filter(item => !['retired', 'retiring'].includes(item.status)))
const canRead = computed(() => props.ready && !!props.workspaceId && !!props.sessionId)
const canChange = computed(() => canRead.value && snapshot.value?.available !== false && !props.disabledReason && !busy.value)
const teamLabels: Record<string, string> = { active: '运行中', paused: '已暂停', closing: '正在关闭', cleanup_pending: '待处理工作树' }
const memberLabels: Record<string, string> = {
  idle: '空闲', running: '执行中', waiting_plan: '待审计划', interrupted: '已中断', retiring: '正在退出', retired: '已退出',
}
const roleLabels: Record<string, string> = { explore: '只读探索', plan: '方案规划', 'general-purpose': '通用任务' }
const taskLabels = { pending: '待开始', in_progress: '进行中', blocked: '受阻', completed: '已完成' } as const
let revision = 0
let scope = 0
let pendingRead = false
let timer: ReturnType<typeof setInterval> | undefined

function setSnapshot(value: TeamSnapshot) {
  snapshot.value = value
  if (value.cleanup) cleanup.value = value.cleanup
  if (!target.value || !recipients.value.some(member => member.name === target.value) && target.value !== '*')
    target.value = recipients.value[0]?.name ?? ''
}

async function refresh() {
  if (!canRead.value || busy.value || pendingRead) return
  const request = ++revision
  pendingRead = true
  loading.value = !snapshot.value
  try {
    const result = await window.zhisway.getTeam(props.workspaceId, props.sessionId)
    if (request !== revision) return
    if (result.ok) {
      setSnapshot(result.value)
      readError.value = ''
    } else readError.value = result.message
  } catch {
    if (request === revision) readError.value = '团队状态暂时不可用。'
  } finally {
    if (request === revision) {
      loading.value = false
      pendingRead = false
    }
  }
}

async function loadRoles() {
  if (!canRead.value) return
  const currentScope = scope
  const response = await window.zhisway.listSubagents(props.workspaceId).catch(() => null)
  if (currentScope !== scope || !response?.ok) return
  roles.value = response.value
  if (!roles.value.some(role => role.name === memberRole.value)) memberRole.value = roles.value[0]?.name ?? ''
}

async function act(action: TeamAction, success = ''): Promise<boolean> {
  if (!canChange.value) return false
  const currentScope = scope
  ++revision
  pendingRead = false
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    const input: TeamAction = action.action === 'create' || action.action === 'resume'
      ? { ...action, mode: props.mode, model_key: props.modelKey }
      : { ...action, mode: props.mode }
    const result = await window.zhisway.teamAction(props.workspaceId, props.sessionId, input)
    if (currentScope !== scope) return false
    if (!result.ok) {
      error.value = result.message
      return false
    }
    setSnapshot(result.value)
    readError.value = ''
    notice.value = success
    return true
  } catch {
    if (currentScope === scope) error.value = '操作暂时无法完成，请重试。'
    return false
  } finally {
    if (currentScope === scope) {
      busy.value = false
      loading.value = false
    }
  }
}

async function createTeam() {
  if (teamName.value.trim() && await act({ action: 'create', name: teamName.value.trim() })) teamName.value = ''
}

async function dispatch() {
  if (!memberName.value.trim() || !memberRole.value || !memberPrompt.value.trim()) return
  if (await act({ action: 'dispatch', name: memberName.value.trim(), role: memberRole.value,
    prompt: memberPrompt.value.trim(), plan_required: planRequired.value }, '已派遣队员。')) {
    memberName.value = ''
    memberPrompt.value = ''
    planRequired.value = false
  }
}

async function createTask() {
  if (!taskTitle.value.trim()) return
  if (await act({ action: 'task_create', subject: taskTitle.value.trim(), description: taskDescription.value.trim() }, '已添加共享任务。')) {
    taskTitle.value = ''
    taskDescription.value = ''
  }
}

async function updateTask(task: TeamSnapshot['tasks'][number], event: Event, field: 'status' | 'owner') {
  const control = event.target as HTMLSelectElement
  const previous = field === 'status' ? task.status : task.assignee
  const action: TeamAction = field === 'status'
    ? { action: 'task_update', task_id: task.id, status: control.value as keyof typeof taskLabels }
    : { action: 'task_update', task_id: task.id, owner: control.value }
  if (!await act(action, '已保存任务状态。')) control.value = previous
}

async function sendMessage() {
  if (target.value && message.value.trim() && await act({ action: 'message', to: target.value,
    message: message.value.trim() }, '消息已发送。')) message.value = ''
}

function decidePlan(member: TeamSnapshot['members'][number], approved: boolean) {
  if (!member.plan.id) return
  void act({ action: 'plan_decide', member: member.name, request_id: member.plan.id,
    approved, feedback: planFeedback.value[member.id] ?? '' })
}

async function closeTeam() {
  const target = closingTeam.value
  if (target && await act({ action: 'close', name: target.slug, force: forceClose.value }, '团队已关闭。')) cancelClose()
}

function cancelClose() {
  closingTeam.value = undefined
  forceClose.value = false
}

function switchTab(event: KeyboardEvent) {
  const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
  if (!step) return
  event.preventDefault()
  const index = tabs.findIndex(item => item.id === activeTab.value)
  const next = tabs[(index + step + tabs.length) % tabs.length]
  activeTab.value = next.id
  dialog.value?.querySelector<HTMLElement>(`#team-tab-${next.id}`)?.focus()
}

function close() {
  if (!busy.value) emit('close')
}

watch([() => props.workspaceId, () => props.sessionId, () => props.ready], () => {
  ++scope
  ++revision
  pendingRead = false
  snapshot.value = undefined
  cleanup.value = undefined
  roles.value = []
  error.value = readError.value = notice.value = ''
  busy.value = loading.value = false
  cancelClose()
  teamName.value = memberName.value = memberPrompt.value = ''
  taskTitle.value = taskDescription.value = target.value = message.value = ''
  planRequired.value = false
  planFeedback.value = {}
  activeTab.value = 'members'
  void refresh()
  void loadRoles()
}, { immediate: true })

onMounted(() => {
  dialog.value?.showModal()
  heading.value?.focus()
  timer = setInterval(() => void refresh(), 1000)
})

onBeforeUnmount(() => {
  ++scope
  ++revision
  clearInterval(timer)
  dialog.value?.close()
})
</script>

<template>
  <dialog ref="dialog" class="team-dialog" aria-labelledby="team-heading" @cancel.prevent="close" @keydown.stop>
    <header class="team-header">
      <div>
        <h1 id="team-heading" ref="heading" tabindex="-1">团队协作</h1>
        <p v-if="workspaceName" class="muted">{{ workspaceName }}<template v-if="sessionId"> · 当前 Lead 会话</template></p>
      </div>
      <button type="button" class="icon-button" aria-label="关闭团队协作" :disabled="busy" @click="close"><Icon name="close" /></button>
    </header>
    <div class="team-body" :aria-busy="loading || busy">
      <p v-if="!ready" class="muted">请连接本机服务。</p>
      <p v-else-if="!canRead" class="muted">{{ workspaceId ? '选择一条已有会话，或先在新会话中发送一条消息。' : '打开工作区并选择一条会话后，可以建立团队。' }}</p>
      <p v-else-if="loading" class="muted" role="status">正在读取团队状态…</p>
      <p v-if="error || readError" class="team-error" role="alert">{{ error || readError }}</p>
      <p v-if="notice" class="muted" role="status">{{ notice }}</p>
      <p v-if="disabledReason && canRead" class="muted">{{ disabledReason }}</p>
      <p v-if="snapshot?.reason" class="muted">{{ snapshot.reason }}</p>
      <ul v-if="cleanup && Object.keys(cleanup).length" class="team-list" aria-label="团队收尾结果">
        <li v-for="(result, name) in cleanup" :key="name"><strong>{{ name }}</strong><p class="muted">{{ result }}</p></li>
      </ul>
      <section v-if="closingTeam" class="team-confirm" aria-labelledby="confirm-team-close">
        <h2 id="confirm-team-close">关闭 {{ closingTeam.name }}？</h2>
        <p class="muted">已收敛的工作树按 Git 状态清理。仍有未提交改动或独有提交的工作树会保留。</p>
        <label class="checkbox"><input v-model="forceClose" type="checkbox" :disabled="!canChange" />结束运行中的队员后关闭</label>
        <footer>
          <button type="button" class="flat" :disabled="busy" @click="cancelClose">取消</button>
          <button type="button" class="flat danger" :disabled="!canChange" @click="closeTeam">确认关闭团队</button>
        </footer>
      </section>

      <template v-if="snapshot && !team">
        <form v-if="!snapshot.teams.length" class="team-form" aria-label="建立团队" @submit.prevent="createTeam">
          <p class="muted">团队绑定当前会话，队员在独立的 Git 工作树里执行任务。</p>
          <label>团队名称<input v-model="teamName" placeholder="例如 release-review" maxlength="80" :disabled="!canChange" required /></label>
          <footer><button type="submit" class="primary" :disabled="!canChange || !teamName.trim()">建立团队</button></footer>
        </form>
        <section v-else aria-labelledby="retained-team-heading">
          <h2 id="retained-team-heading">已保存的团队</h2>
          <ul class="team-list">
            <li v-for="item in snapshot.teams" :key="item.id" class="split">
              <div><strong>{{ item.name }}</strong><span class="state">{{ teamLabels[item.status] ?? item.status }}</span></div>
              <div class="row">
                <button v-if="!['cleanup_pending', 'closing'].includes(item.status)" type="button" class="flat" :aria-label="`接管团队 ${item.name}`" :disabled="!canChange"
                        @click="act({ action: 'resume', name: item.slug })">接管团队</button>
                <button type="button" class="flat danger" :disabled="!canChange" @click="closingTeam = item">
                  {{ ['cleanup_pending', 'closing'].includes(item.status) ? '继续清理' : '关闭团队' }}
                </button>
              </div>
            </li>
          </ul>
        </section>
      </template>

      <template v-if="snapshot && team">
        <div class="team-context split">
          <div><strong>{{ team.name }}</strong><span class="state">{{ teamLabels[team.status] ?? team.status }}</span></div>
          <div class="row">
            <button type="button" class="flat" :disabled="!canChange" @click="act({ action: 'pause' }, '团队已暂停。')">暂停团队</button>
            <button type="button" class="flat danger" :disabled="!canChange" @click="closingTeam = team">关闭团队</button>
          </div>
        </div>

        <section v-if="snapshot.approvals.length" class="team-approvals" aria-labelledby="team-approval-heading">
          <h2 id="team-approval-heading">待审批</h2>
          <ul class="team-list">
            <li v-for="item in snapshot.approvals" :key="item.id">
              <div class="split"><strong>{{ item.member }} · {{ item.name }}</strong><span class="state pending">等待确认</span></div>
              <p class="muted">{{ item.reason }}</p>
              <p v-if="item.disclosure" class="content">{{ item.disclosure }}</p>
              <details v-if="item.args && Object.keys(item.args).length" open><summary>操作参数</summary><pre>{{ JSON.stringify(item.args, null, 2) }}</pre></details>
              <footer>
                <button type="button" class="flat" :disabled="!canChange" @click="act({ action: 'approval', id: item.id, decision: 'deny' })">拒绝操作</button>
                <button type="button" class="primary" :disabled="!canChange || mode === 'plan'" @click="act({ action: 'approval', id: item.id, decision: 'allow' })">允许操作</button>
              </footer>
            </li>
          </ul>
        </section>

        <div class="team-tabs" role="tablist" aria-label="团队视图" @keydown="switchTab">
          <button v-for="tab in tabs" :id="`team-tab-${tab.id}`" :key="tab.id" type="button" role="tab"
                  :aria-selected="activeTab === tab.id" aria-controls="team-tab-content" :tabindex="activeTab === tab.id ? 0 : -1"
                  @click="activeTab = tab.id">{{ tab.title }}</button>
        </div>

        <div id="team-tab-content" role="tabpanel" :aria-labelledby="`team-tab-${activeTab}`">
          <template v-if="activeTab === 'members'">
            <ul v-if="snapshot.members.length" class="team-list" aria-label="队员">
              <li v-for="member in snapshot.members" :key="member.id">
                <div class="split">
                  <div><strong>{{ member.name }}</strong><span class="state" :data-status="member.status">{{ memberLabels[member.status] ?? member.status }}</span></div>
                  <button v-if="!['retired', 'retiring'].includes(member.status)" type="button" class="flat"
                          :aria-label="`停止队员 ${member.name}`" :disabled="!canChange"
                          @click="act({ action: 'stop_member', member: member.name })">停止队员</button>
                </div>
                <p class="muted">{{ roleLabels[member.role] ?? member.role }}<template v-if="member.branch"> · {{ member.branch }}</template></p>
                <details v-if="member.path"><summary>工作树路径</summary><p class="content">{{ member.path }}</p></details>
                <div v-if="member.plan.state === 'pending'" class="team-plan">
                  <h3>待审计划</h3>
                  <p class="content">{{ member.plan.text }}</p>
                  <label>审批反馈<input v-model="planFeedback[member.id]" maxlength="2000" :disabled="!canChange" /></label>
                  <footer>
                    <button type="button" class="flat" :disabled="!canChange" @click="decidePlan(member, false)">驳回计划</button>
                    <button type="button" class="primary" :disabled="!canChange || mode === 'plan'" @click="decidePlan(member, true)">批准计划</button>
                  </footer>
                </div>
              </li>
            </ul>
            <form class="team-form" aria-label="派遣队员" @submit.prevent="dispatch">
              <div class="form-grid">
                <label>队员名称<input v-model="memberName" placeholder="例如 reviewer" maxlength="64" :disabled="!canChange" required /></label>
                <label>角色<select v-model="memberRole" aria-label="角色" :disabled="!canChange || !roles.length" required>
                  <option v-if="!roles.length" value="">无可用角色</option>
                  <option v-for="role in roles" :key="role.name" :value="role.name">{{ roleLabels[role.name] ?? role.name }}</option>
                </select></label>
              </div>
              <label>队员任务<textarea v-model="memberPrompt" rows="2" maxlength="4000" :disabled="!canChange" required /></label>
              <footer class="split">
                <label class="checkbox"><input v-model="planRequired" type="checkbox" :disabled="!canChange" />先提交计划</label>
                <button type="submit" class="primary" :disabled="!canChange || !memberName.trim() || !memberRole || !memberPrompt.trim()">派遣队员</button>
              </footer>
            </form>
          </template>

          <template v-else-if="activeTab === 'tasks'">
            <p v-if="!snapshot.tasks.length" class="muted">任务板还没有任务。</p>
            <ul v-else class="team-list" aria-label="共享任务">
              <li v-for="task in snapshot.tasks" :key="task.id">
                <strong>{{ task.title }}</strong>
                <p v-if="task.description" class="content">{{ task.description }}</p>
                <p v-if="!task.is_ready && task.blocked_by.length" class="muted">等待 {{ task.blocked_by.map(id => snapshot?.tasks.find(item => item.id === id)?.title ?? id).join('、') }}</p>
                <div class="form-grid task-controls">
                  <label>负责人<select :value="task.assignee" :aria-label="`${task.title}的负责人`" :disabled="!canChange" @change="updateTask(task, $event, 'owner')">
                    <option value="">未分配</option><option value="lead">Lead</option>
                    <option v-for="member in snapshot.members" :key="member.id" :value="member.name">{{ member.name }}</option>
                  </select></label>
                  <label>状态<select :value="task.status" :aria-label="`${task.title}的状态`" :disabled="!canChange" @change="updateTask(task, $event, 'status')">
                    <option v-for="(label, status) in taskLabels" :key="status" :value="status">{{ label }}</option>
                  </select></label>
                </div>
              </li>
            </ul>
            <form class="team-form" aria-label="添加共享任务" @submit.prevent="createTask">
              <label>任务标题<input v-model="taskTitle" maxlength="180" :disabled="!canChange" required /></label>
              <label>任务说明<textarea v-model="taskDescription" rows="2" maxlength="2000" :disabled="!canChange" /></label>
              <footer><button type="submit" class="primary" :disabled="!canChange || !taskTitle.trim()">添加任务</button></footer>
            </form>
          </template>

          <template v-else>
            <p v-if="!snapshot.messages.length" class="muted">邮箱还没有队员消息。</p>
            <ul v-else class="team-list" aria-label="Lead 邮箱">
              <li v-for="item in snapshot.messages" :key="item.id">
                <strong>{{ item.summary }}</strong>
                <p class="muted">{{ snapshot.members.find(member => member.id === item.sender)?.name ?? item.sender }}</p>
                <p v-if="item.content" class="content">{{ item.content }}</p>
              </li>
            </ul>
            <form v-if="recipients.length" class="team-form" aria-label="发送团队消息" @submit.prevent="sendMessage">
              <label>收件人<select v-model="target" aria-label="收件人" :disabled="!canChange" required>
                <option v-for="member in recipients" :key="member.id" :value="member.name">{{ member.name }}</option>
                <option value="*">全体队员</option>
              </select></label>
              <label>消息<textarea v-model="message" rows="2" maxlength="8000" :disabled="!canChange" required /></label>
              <footer><button type="submit" class="primary" :disabled="!canChange || !target || !message.trim()">发送消息</button></footer>
            </form>
          </template>
        </div>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
.team-dialog {
  position: fixed; inset: 0; width: min(680px, calc(100vw - 28px)); max-width: none;
  max-height: calc(100dvh - 36px); overflow: auto; margin: auto; padding: 22px 24px 24px;
  border: 1px solid #ffffff19; border-radius: 18px; background: #292929; color: #edf0f5;
  box-shadow: 0 22px 65px #0009; scrollbar-width: thin;
}
.team-dialog::backdrop { background: #0009; }
.team-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
h1 { margin: 0; font-size: 22px; font-weight: 600; }
h1:focus { outline: none; }
h2, h3 { margin: 0; font-size: 14px; font-weight: 600; }
.team-header p { margin-top: 5px; }
.muted, .content, .team-error { margin: 0; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.muted { color: #b5bdcb; }
.content { white-space: pre-wrap; }
.team-error { color: #ffc0a7; }
.team-body { margin-top: 18px; display: grid; gap: 12px; }
.team-context { padding: 10px 12px; border: 1px solid #ffffff1a; border-radius: 9px; }
.team-context strong { overflow-wrap: anywhere; }
.row, .split, footer { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.split { justify-content: space-between; }
.row > *, footer > button { flex: none; }
footer { justify-content: flex-end; }
.state { margin-inline-start: 8px; color: #b5bdcb; font-size: 12px; }
.state:is([data-status='running'], .pending) { color: #e4be90; }
.state[data-status='waiting_plan'] { color: #b1c9e9; }
.team-list { display: grid; gap: 6px; list-style: none; padding: 0; margin: 8px 0 0; }
.team-list li, .team-confirm {
  padding: 10px 12px; border: 1px solid #ffffff19; border-radius: 9px; background: #ffffff04;
}
.team-list li > :is(p, details, footer, .task-controls) { margin-top: 5px; }
.team-list strong { font-size: 13px; overflow-wrap: anywhere; }
.team-list summary { color: #aeb3bc; cursor: pointer; font-size: 12px; }
.team-list pre { max-height: 130px; overflow: auto; white-space: pre-wrap; font-size: 12px; overflow-wrap: anywhere; }
.team-confirm, .team-plan { display: grid; gap: 8px; }
.team-plan { margin-top: 10px; padding-top: 10px; border-top: 1px solid #ffffff1a; }
.team-tabs { display: flex; gap: 4px; padding-bottom: 7px; border-bottom: 1px solid #ffffff1c; }
.team-tabs button { padding: 5px 11px; color: #b5bdcb; }
.team-tabs [aria-selected='true'] { background: #393b40; color: #edf0f5; }
.team-form { display: grid; gap: 10px; }
.team-list + .team-form, [role='tabpanel'] > .muted + .team-form { margin-top: 12px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px 12px; }
label { display: grid; gap: 5px; color: #d8dce3; font-size: 12px; }
label.checkbox { display: flex; align-items: center; gap: 7px; }
input:not([type='checkbox']), select, textarea {
  width: 100%; min-width: 0; padding: 7px 9px; border: 1px solid #ffffff25; border-radius: 7px;
  background: #202124; color: inherit; font: inherit; font-size: 13px;
}
textarea { resize: vertical; }
.primary { padding: 5px 11px; min-height: 31px; background: #e9edf4; color: #172029; font-weight: 600; }
.primary:hover:not(:disabled) { background: #fff; }
.danger { color: #ffc0a7; }
@media (max-width: 520px) {
  .team-dialog { padding: 16px; border-radius: 13px; }
  .form-grid { grid-template-columns: 1fr; }
}
</style>
