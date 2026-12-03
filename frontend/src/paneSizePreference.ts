import { ref } from 'vue'

export function usePaneSize(name: string) {
  const key = 'zhisway.pane.' + name
  const size = ref<number>()
  try {
    const saved = Number(localStorage.getItem(key))
    if (Number.isFinite(saved) && saved > 0) size.value = Math.round(saved)
  } catch { /* The current window can still resize. */ }

  function save() {
    try {
      if (size.value === undefined) localStorage.removeItem(key)
      else localStorage.setItem(key, String(size.value))
    } catch { /* Keep the preference for this window. */ }
  }

  function reset() {
    size.value = undefined
    save()
  }

  return { size, save, reset }
}
