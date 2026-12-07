<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { composerSkillListId, composerSkillOptionId, type ComposerOption } from './composerSkills'

const props = defineProps<{ options: ComposerOption[]; activeName: string }>()
const emit = defineEmits<{ choose: [name: string] }>()
const list = ref<HTMLElement>()
const labels = { command: '内置命令', skill: 'Skill' } as const
const groups = computed(() => (['command', 'skill'] as const).map(kind => ({
  kind,
  label: labels[kind],
  options: props.options.filter(option => option.kind === kind),
})).filter(group => group.options.length))

function revealActive() {
  list.value?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
}
onMounted(revealActive)
watch(() => props.activeName, revealActive, { flush: 'post' })
</script>

<template>
  <div :id="composerSkillListId" ref="list" class="skill-list" role="listbox" aria-label="可用命令和技能">
    <div v-for="group in groups" :key="group.kind" class="skill-group" role="group"
         :aria-labelledby="`composer-${group.kind}-heading`">
      <div :id="`composer-${group.kind}-heading`" class="skill-heading">{{ group.label }}</div>
      <button v-for="option in group.options" :id="composerSkillOptionId(option.name)" :key="option.name"
              class="skill-option" type="button" role="option" tabindex="-1" :aria-selected="option.name === activeName"
              :title="option.description" @mousedown.prevent @click="emit('choose', option.name)">
        <code>/{{ option.name }}</code>
        <span>{{ option.description }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.skill-list {
  position: absolute; z-index: 6; inset-inline-start: 0; bottom: calc(100% + 7px);
  width: min(430px, 100%); max-height: min(292px, calc(100dvh - 150px));
  overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin;
  padding: 4px; border: 1px solid #414650; border-radius: 12px;
  background: #282b31; box-shadow: 0 8px 24px #0006;
}
.skill-group + .skill-group { border-top: 1px solid #3e424a; margin-top: 4px; padding-top: 4px; }
.skill-heading { padding: 4px 8px 3px; color: #aeb6c3; font-size: 12px; line-height: 1.4; }
.skill-option {
  display: grid; gap: 2px; width: 100%; min-height: 40px; padding: 5px 8px;
  border: 1px solid transparent; border-radius: 7px; text-align: left;
}
.skill-option[aria-selected='true'] { background: #373b44; border-color: #525a68; }
.skill-option code, .skill-option span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skill-option code { color: #e6eaf1; font-size: 13px; }
.skill-option span { color: #b6bdc9; font-size: 12px; }
</style>
