import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import type { SkillSettingsCatalog } from './protocol'

export type ComposerOption = Pick<SkillSettingsCatalog['skills'][number], 'name' | 'description'> & {
  kind: 'command' | 'skill'
}
type Scope = { workspaceId: string; viewKey: string; path: string }
type ListSkills = Window['zhisway']['listSkillSettings']

type CommandName = 'compact' | 'clear' | 'status' | 'resume'
type BuiltinOption = ComposerOption & { name: CommandName; alias?: string }
const commands: BuiltinOption[] = [
  { name: 'compact', alias: 'c', description: '压缩当前会话的上下文', kind: 'command' },
  { name: 'clear', description: '打开当前工作区的新会话', kind: 'command' },
  { name: 'status', alias: 's', description: '查看模型与会话状态', kind: 'command' },
  { name: 'resume', description: '选择当前工作区的历史会话', kind: 'command' },
]

function findCommand(token: string) {
  return commands.find(command => command.name === token || command.alias === token)
}

export function parseComposerCommand(text: string) {
  const [token, parameter] = text.trim().split(/\s+/, 2)
  if (!token.startsWith('/')) return
  const command = findCommand(token.slice(1).toLowerCase())
  if (command) return { name: command.name, hasArguments: !!parameter }
}

export const composerSkillListId = 'composer-skill-list'
export const composerSkillOptionId = (name: string) => `composer-skill-${name}`

export function useComposerSkills(draft: Ref<string>, scope: Readonly<Ref<Scope | undefined>>, listSkills: ListSkills) {
  const focused = ref(false)
  const dismissed = ref(false)
  const selected = ref('')
  const loaded = shallowRef<{ scope: Scope; skills: ComposerOption[] }>()
  const prefix = computed(() => {
    const match = /^\/([a-z][a-z0-9-]{0,31})?$/i.exec(draft.value)
    return match ? (match[1] ?? '').toLowerCase() : null
  })
  const queryScope = computed(() => focused.value && prefix.value !== null ? scope.value : undefined)
  const options = computed(() => {
    const current = queryScope.value
    const query = prefix.value
    if (dismissed.value || query === null || !current) return []
    const matches: ComposerOption[] = commands.filter(command =>
      command.name.startsWith(query) || command.alias === query)
    const catalog = loaded.value
    if (catalog?.scope === current) {
      matches.push(...catalog.skills.filter(skill => skill.name.startsWith(query) && !findCommand(skill.name)))
    }
    return matches
  })
  const active = computed(() => {
    const exact = prefix.value === null ? undefined : findCommand(prefix.value)?.name ?? prefix.value
    return options.value.find(option => option.name === selected.value)
      ?? options.value.find(option => option.name === exact) ?? options.value[0]
  })

  watch([draft, scope, focused], () => {
    selected.value = ''
    dismissed.value = false
  }, { flush: 'sync' })

  watch(queryScope, async (current, _, onCleanup) => {
    loaded.value = undefined
    if (!current) return
    let cancelled = false
    onCleanup(() => { cancelled = true })
    try {
      const response = await listSkills(current.workspaceId)
      if (!cancelled && queryScope.value === current && response.ok) {
        loaded.value = {
          scope: current,
          skills: response.value.skills.map(({ name, description }) => ({ name, description, kind: 'skill' })),
        }
      }
    } catch {
      // The ordinary composer remains usable if the catalog is unavailable.
    }
  })

  function move(delta: number) {
    if (!active.value) return
    const items = options.value
    const index = items.indexOf(active.value)
    selected.value = items[(index + delta + items.length) % items.length].name
  }

  return { focused, options, active, move, dismiss: () => { dismissed.value = true } }
}
