<script setup lang="ts">
defineProps<{ name: string }>()
const shapes: Record<string, string> = {
  sidebar: 'M3 5h18v14H3zM9 5v14',
  'right-sidebar': 'M3 5h18v14H3zM15 5v14',
  plus: 'M5 12h14m-7-7v14',
  folder: 'M3 7h7l2 3h9v9H3z',
  'folder-add': 'M13 6h-2L9 4H4a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h15a1 1 0 0 0 1-1v-7M18 4v6m-3-3h6',
  doc: 'M5 3h9l5 5v13H5zM14 3v6h5M8 13h8m-8 4h6',
  'doc-add': 'M5 3h9l5 5v13H5zM14 3v6h5M9 15h6m-3-3v6',
  checked: 'm4.5 12 4.5 4.5L19 6.5', search: 'M20 20l-4-4m2-5a7 7 0 1 1-14 0 7 7 0 0 1 14 0z',
  down: 'm7 10 5 5 5-5', right: 'm9 6 6 6-6 6',
  send: 'M12 19V5m-6.5 6.5L12 5l6.5 6.5', close: 'm6 6 12 12M18 6 6 18',
  shield: 'm12 3 8 3v5c0 4.5-3 7.7-8 10-5-2.3-8-5.5-8-10V6zM8.5 12l2.2 2.3 4.7-5',
  code: 'm9 7-5 5 5 5m6-10 5 5-5 5m-4 4 2-18',
  bulb: 'M9 17h6m-5 4h4m-6-7a6 6 0 1 1 8 0c-1 1-1 2-1 3H9c0-1 0-2-1-3Z',
  chat: 'M5 5h14v10H9l-4 4z',
  'chat-add': 'M21 11.5a9 9 0 0 1-9 9 8.95 8.95 0 0 1-4.2-1L3 21l1.5-4.7A9 9 0 1 1 21 11.5ZM12 8v7m-3.5-3.5h7',
  pin: 'm14 3 7 7-3 1-3 4v3l-4-4-5 5-1-1 5-5-4-4h3l4-3z',
  edit: 'm14 6 4 4M4 16 16 4a2 2 0 0 1 4 4L8 20H4z',
  'folder-open': 'M3 18V6h6l2 3h9v2M3 18h16l2-7H5z',
  archive: 'M4 4h16v4H4zM6 8v12h12V8m-8 4h4',
  database: 'M5 6a7 3 0 1 0 14 0 7 3 0 1 0-14 0zm0 0v12a7 3 0 0 0 14 0V6M5 12a7 3 0 0 0 14 0',
  subagent: 'M7 3h10v5H7zM3 16h7v5H3zM14 16h7v5h-7zM12 8v4m0 0H6.5v4m5.5-4h5.5v4',
  team: 'M15.5 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0zM5.5 20v-2a5 5 0 0 1 5-5h3a5 5 0 0 1 5 5v2M4.5 5.5a2.8 2.8 0 0 0 0 5.5m15-5.5a2.8 2.8 0 0 1 0 5.5M2 18v-1a4 4 0 0 1 2.5-3.7M22 18v-1a4 4 0 0 0-2.5-3.7',
  link: 'm10 13 4-4m-6 7-1 1a3 3 0 1 1-4-4l4-4a3 3 0 0 1 4 0m2 6a3 3 0 0 0 4 0l4-4a3 3 0 0 0-4-4l-1 1',
  settings: 'M10 3h4l.7 2.5 1.5.9 2.5-.7 2 3.5-1.8 1.8v2l1.8 1.8-2 3.5-2.5-.7-1.5.9L14 21h-4l-.7-2.5-1.5-.9-2.5.7-2-3.5L5.1 13v-2L3.3 9.2l2-3.5 2.5.7 1.5-.9L10 3ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5',
  'workspace-folder': 'M3 8V6a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V8Z',
  'workspace-folder-open': 'M3 18V6a1 1 0 0 1 1-1h5l2 2h8a1 1 0 0 1 1 1v3M3 19h15a1 1 0 0 0 .95-.68L22 11H6l-3 8Z',
}
</script>

<template>
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"
       stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <rect v-if="name === 'stop'" x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none" />
    <g v-else-if="name === 'more'" fill="currentColor" stroke="none">
      <circle cx="5" cy="12" r="1.7" />
      <circle cx="12" cy="12" r="1.7" />
      <circle cx="19" cy="12" r="1.7" />
    </g>
    <path v-else :d="shapes[name]" />
  </svg>
</template>
