import { reactive } from 'vue'
import type { Workspace } from './protocol'

const storageKey = 'zhisway.workspace-presentation'
interface Preference { label: string; pinned: boolean }

export interface PresentedWorkspace extends Workspace {
  label: string
  pinned: boolean
}

export function useWorkspacePresentation() {
  const preferences = reactive(new Map<string, Preference>())

  try {
    const data: unknown = JSON.parse(localStorage.getItem(storageKey) ?? '[]')
    if (Array.isArray(data)) {
      for (const entry of data) {
        if (!Array.isArray(entry) || typeof entry[0] !== 'string') continue
        const value = entry[1]
        if (typeof value?.label === 'string' && typeof value.pinned === 'boolean') {
          preferences.set(entry[0], { label: value.label.trim().slice(0, 80), pinned: value.pinned })
        }
      }
    }
  } catch { /* A new profile starts with workspace names and their existing order. */ }

  function update(workspace: Workspace, preference: Partial<Preference>) {
    const next = { label: '', pinned: false, ...preferences.get(workspace.path), ...preference }
    if (next.label || next.pinned) preferences.set(workspace.path, next)
    else preferences.delete(workspace.path)
    try { localStorage.setItem(storageKey, JSON.stringify([...preferences])) }
    catch { /* Keep changes in this window if storage is unavailable. */ }
  }

  function label(workspace: Workspace) {
    return preferences.get(workspace.path)?.label || workspace.name
  }

  function present(workspaces: Workspace[]): PresentedWorkspace[] {
    return workspaces.map(workspace => ({
      ...workspace, label: label(workspace), pinned: !!preferences.get(workspace.path)?.pinned,
    })).sort((left, right) => Number(right.pinned) - Number(left.pinned))
  }

  function applyEdit(workspace: Workspace, replacement: Workspace, value: string) {
    const next = value.trim().slice(0, 80)
    if (next) update(replacement, {
      label: next === replacement.name ? '' : next,
      pinned: !!preferences.get(workspace.path)?.pinned,
    })
  }

  function togglePin(workspace: Workspace) {
    update(workspace, { pinned: !preferences.get(workspace.path)?.pinned })
  }

  return { label, present, applyEdit, togglePin }
}
