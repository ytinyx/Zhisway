<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import type { ConversationStats } from './protocol'

const props = defineProps<{ stats?: ConversationStats }>()

const countFormat = new Intl.NumberFormat('zh-CN')
const compactFormat = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })
const percentFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumSignificantDigits: 3 })
const speedFormat = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 3 })
const durationFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })

type UsageGroupId = 'activity' | 'tokens' | 'context'
type Metric = { label: string; value: string; showLabel?: boolean }
type UsageGroup = {
  id: UsageGroupId; label: string; title: string; summary: Metric[]; headingValue: string; details: Metric[]
}

const id = useId()
const open = ref<UsageGroupId | null>(null)
const contextProgress = computed(() => Math.min(props.stats?.latest_reply_context_usage_rate ?? 0, 1) * 100)

function tokens(value?: number | null, format = countFormat) {
  return value == null ? '—' : `${format.format(value)} tok`
}

function percentage(value?: number | null) {
  return value == null ? '—' : percentFormat.format(value)
}

function duration(value?: number | null, showMilliseconds = false) {
  if (value == null) return '—'
  if (showMilliseconds && value > 0 && value < 0.001) return '<1 毫秒'
  if (showMilliseconds && value < 1) return `${durationFormat.format(value * 1000)} 毫秒`
  const seconds = Math.round(value * 10) / 10
  const minutes = Math.floor(seconds / 60)
  const remainder = `${durationFormat.format(seconds % 60)} 秒`
  return minutes > 0 ? `${countFormat.format(minutes)} 分 ${remainder}` : remainder
}

const groups = computed<UsageGroup[]>(() => {
  const stats = props.stats
  const turns = stats ? `${countFormat.format(stats.completed_turns)} 轮` : '—'
  const calls = stats?.recorded_calls == null ? '' : ` · ${countFormat.format(stats.recorded_calls)} 次模型调用`
  const speed = stats?.latest_reply_tokens_per_second == null
    ? '—' : `${speedFormat.format(stats.latest_reply_tokens_per_second)} tok/s`
  const cacheRate = percentage(stats?.cache_hit_rate)
  const contextRate = percentage(stats?.latest_reply_context_usage_rate)
  return [
    {
      id: 'activity', label: '会话统计明细', title: '会话统计', headingValue: turns + calls,
      summary: [{ label: '问答轮数', value: turns }, { label: '生成速度', value: speed }],
      details: [
        { label: '模型用时', value: duration(stats?.model_seconds) },
        { label: '工具调用用时', value: duration(stats?.tool_seconds, true) },
        { label: '首正文 token 平均（TTFT）', value: duration(stats?.average_first_token_seconds) },
        { label: '输出速度（TPS）', value: speed },
      ],
    },
    {
      id: 'tokens', label: 'Token 用量明细', title: 'Token 用量', headingValue: tokens(stats?.total_tokens),
      summary: [
        { label: '累计', value: tokens(stats?.total_tokens, compactFormat) },
        { label: '缓存命中', value: cacheRate, showLabel: true },
      ],
      details: [
        { label: '缓存命中', value: cacheRate },
        { label: '未缓存输入', value: tokens(stats?.uncached_input_tokens) },
        { label: '缓存读取', value: tokens(stats?.cached_input_tokens) },
        { label: '输出', value: tokens(stats?.output_tokens) },
      ],
    },
    {
      id: 'context', label: '上下文占用明细', title: '上下文窗口', headingValue: '上次回答',
      summary: [{ label: '上下文占用', value: contextRate }],
      details: [],
    },
  ]
})

const contextLabel = computed(() => {
  const rate = props.stats?.latest_reply_context_usage_rate
  return rate == null ? '占用比例未知' : `已用 ${percentage(rate)}`
})

const contextTokens = computed(() => {
  const input = props.stats?.latest_reply_input_tokens
  const capacity = props.stats?.latest_reply_context_window_tokens
  if (input == null && capacity == null) return '暂无上次回答的上下文数据'
  return [
    input == null ? '输入用量未知' : `已用 ${tokens(input)}`,
    capacity == null ? '窗口容量未知' : `应用窗口 ${tokens(capacity)}`,
  ].join('，')
})

function panelToggled(event: ToggleEvent, group: UsageGroupId) {
  if (event.newState === 'open') open.value = group
  else if (open.value === group) open.value = null
}
</script>

<template>
  <section class="conversation-usage-bar" aria-label="会话统计">
    <svg class="usage-icon-definitions" aria-hidden="true">
      <defs>
        <g :id="`${id}-activity-icon`">
          <path d="M4.4 18a9 9 0 1 1 15.2 0M12 13l4-4M7 13h.1M12 7h.1M17 13h.1" />
          <circle cx="12" cy="13" r="1" fill="currentColor" stroke="none" />
        </g>
        <g :id="`${id}-tokens-icon`">
          <ellipse cx="12" cy="5" rx="8" ry="3" />
          <path d="M4 5v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0" />
        </g>
      </defs>
    </svg>
    <div class="usage-groups" aria-live="polite" aria-atomic="true">
      <div v-for="group in groups" :key="group.id" class="usage-group" :style="{ '--stats-anchor': `--${id}-${group.id}` }">
        <button class="usage-trigger" type="button" :aria-label="group.label" aria-haspopup="dialog"
                :aria-controls="`${id}-${group.id}`" :aria-expanded="open === group.id"
                :aria-describedby="`${id}-${group.id}-values`" :popovertarget="`${id}-${group.id}`">
          <svg v-if="group.id !== 'context'" viewBox="0 0 24 24" class="usage-icon" aria-hidden="true">
            <use :href="`#${id}-${group.id}-icon`" />
          </svg>
          <svg v-else viewBox="0 0 24 24" class="usage-icon usage-ring" aria-hidden="true">
            <circle class="usage-ring-track" cx="12" cy="12" r="9" />
            <circle v-if="contextProgress > 0" cx="12" cy="12" r="9" pathLength="100"
                    transform="rotate(-90 12 12)" :stroke-dasharray="`${contextProgress} 100`" />
          </svg>
          <span :id="`${id}-${group.id}-values`" class="usage-values">
            <span v-for="metric in group.summary" :key="metric.label" class="usage-metric">
              <span class="visually-hidden">{{ metric.label }}</span>
              <span v-if="metric.showLabel" class="usage-label" aria-hidden="true">{{ metric.label }}</span>
              <span>{{ metric.value }}</span>
            </span>
          </span>
        </button>
        <div :id="`${id}-${group.id}`" class="usage-popover" :class="{ 'usage-context-popover': group.id === 'context' }"
             popover="auto" role="dialog" tabindex="-1" autofocus
             :aria-labelledby="`${id}-${group.id}-title`" @toggle="panelToggled($event, group.id)">
          <header class="usage-popover-heading">
            <h2 :id="`${id}-${group.id}-title`">
              <svg v-if="group.id !== 'context'" viewBox="0 0 24 24" class="usage-icon" aria-hidden="true">
                <use :href="`#${id}-${group.id}-icon`" />
              </svg>
              {{ group.title }}
            </h2>
            <strong>{{ group.headingValue }}</strong>
          </header>
          <template v-if="group.id === 'context'">
            <p class="usage-context-rate">{{ contextLabel }}</p>
            <p class="usage-context-tokens">{{ contextTokens }}</p>
          </template>
          <dl v-else class="usage-details">
            <div v-if="group.id === 'activity' && stats?.last_request_model">
              <dt>上次请求模型</dt><dd>{{ stats.last_request_model }}</dd>
            </div>
            <div v-for="metric in group.details" :key="metric.label">
              <dt>{{ metric.label }}</dt><dd>{{ metric.value }}</dd>
            </div>
          </dl>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.conversation-usage-bar {
  container: usage-summary / inline-size;
  position: relative;
  inset-block-start: 2px;
  color: #a3a3aa;
  font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
  font-size: 11px;
  line-height: 1.4;
  font-variant-numeric: tabular-nums;
  text-rendering: optimizeLegibility;
}

.usage-groups {
  display: flex;
  justify-content: safe center;
  gap: clamp(2px, 1vw, 14px);
  overflow-x: auto;
  scrollbar-width: none;
}

.usage-group { flex: none; }

.usage-trigger {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 24px;
  padding: 2px 5px;
  border: 0;
  background: transparent;
  color: inherit;
}

.usage-trigger:not(:disabled):hover,
.usage-trigger[aria-expanded='true'] {
  background: #ffffff13;
  color: #d7dae0;
}

.usage-trigger:focus-visible { outline-offset: -1px; }

.usage-icon-definitions { position: absolute; width: 0; height: 0; }

.usage-icon {
  width: 15px;
  height: 15px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.usage-trigger .usage-icon { width: 13px; height: 13px; }
.usage-ring { stroke-width: 3.1; }
.usage-ring-track { stroke: #62666d; opacity: .62; }
.usage-values { display: flex; }
.usage-metric { display: inline-flex; align-items: center; white-space: nowrap; }
.usage-label { margin-inline-end: .25em; }

.usage-metric + .usage-metric::before {
  width: 2px;
  height: 2px;
  margin-inline: 5px 3px;
  border-radius: 50%;
  background: currentColor;
  content: '';
}

@container usage-summary (max-width: 365px) {
  .usage-groups { gap: 4px; }
  .usage-trigger { gap: 3px; min-height: 22px; padding-inline: 2px; font-size: 10.5px; }
  .usage-trigger .usage-icon { width: 11px; height: 11px; }
  .usage-label { display: none; }
  .usage-metric + .usage-metric::before { margin-inline: 3px; }
}

.usage-popover {
  --popover-width: min(300px, calc(100vw - 16px));
  inset: auto 8px 56px;
  width: var(--popover-width);
  max-height: 70dvh;
  margin: 0 auto;
  padding: 14px 16px 16px;
  overflow-y: auto;
  border: 1px solid #ffffff10;
  border-radius: 15px;
  background: #292a2f;
  color: #b7bbc3;
  box-shadow: 0 8px 26px #0005;
  font-size: 13px;
}

.usage-popover:focus { outline: none; }
.usage-context-popover { --popover-width: min(264px, calc(100vw - 16px)); }

@supports (left: anchor(left)) {
  .usage-trigger { anchor-name: var(--stats-anchor); }
  .usage-popover {
    position-anchor: var(--stats-anchor);
    inset: auto;
    bottom: anchor(top);
    left: clamp(8px, anchor(left), calc(100% - var(--popover-width) - 8px));
    margin: 0 0 7px;
  }
}

.usage-popover-heading,
.usage-details > div {
  display: flex;
  justify-content: space-between;
  gap: 10px;
}

.usage-popover-heading {
  align-items: baseline;
  padding-bottom: 9px;
  border-bottom: 1px solid #ffffff20;
  color: #edeef0;
}

.usage-popover-heading h2 {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: inherit;
  font-weight: 500;
}
.usage-popover-heading strong { font-weight: 600; text-align: right; overflow-wrap: anywhere; }
.usage-details { display: grid; gap: 7px; margin: 10px 0 0; }
.usage-details dd { margin: 0; color: #d2d5dc; text-align: right; overflow-wrap: anywhere; }

.usage-context-popover .usage-popover-heading { padding-bottom: 0; border-bottom: 0; }
.usage-context-popover .usage-popover-heading strong { color: #999da6; font-size: 11px; font-weight: 400; }
.usage-context-rate { margin: 12px 0 4px; color: #edeef0; font-size: 14px; font-weight: 500; }
.usage-context-tokens { margin: 0; font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }

.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
</style>
