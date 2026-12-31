<template>
  <div class="space-y-4">
    <div
      v-for="m in data.unseen"
      :key="m.id"
      role="status"
      class="rounded-2xl shadow-md p-6 text-white bg-gradient-to-br from-red-600 via-orange-500 to-amber-400 flex items-center gap-4"
    >
      <PartyPopper class="w-10 h-10 shrink-0" />
      <div class="flex-1">
        <p class="text-xs font-semibold uppercase tracking-wide text-white/80">Milestone</p>
        <p class="text-3xl font-extrabold leading-tight">{{ label(m) }}!</p>
        <p class="text-sm text-white/80">Reached {{ longDate(m.reached_on) }}</p>
      </div>
      <button
        type="button"
        class="rounded-lg bg-white/20 px-3 py-2 text-sm font-medium hover:bg-white/30"
        @click="$emit('dismiss', m.id)"
      >
        Got it
      </button>
    </div>

    <div
      v-if="data.next || data.history.length"
      class="bg-white rounded-2xl shadow-md p-6 border border-gray-100"
    >
      <div class="flex items-center gap-2 mb-4">
        <Trophy class="w-4 h-4 text-gray-700" />
        <h3 class="text-sm font-semibold uppercase tracking-wide text-gray-700">Milestones</h3>
      </div>

      <div v-if="data.next" class="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div v-for="axis in AXES" :key="axis" :data-testid="`next-${axis}`">
          <p class="text-2xl font-bold text-gray-900 tabular-nums">
            {{ remaining(axis) }}
            <span class="text-sm font-normal text-gray-500">
              to {{ label({ axis, threshold: data.next[axis].threshold }) }}
            </span>
          </p>
          <p v-if="data.next[axis].projected_on" class="text-xs text-gray-500 mt-1">
            Around {{ longDate(data.next[axis].projected_on!) }}
          </p>
        </div>
      </div>

      <details v-if="data.history.length" class="mt-4 text-sm">
        <summary class="cursor-pointer text-brand-600 hover:text-brand-700">
          {{ data.history.length }} milestone{{ data.history.length === 1 ? '' : 's' }} hit
        </summary>
        <ul class="mt-2 divide-y divide-gray-100">
          <li
            v-for="m in data.history"
            :key="`${m.streak_start}-${m.axis}-${m.threshold}`"
            class="flex justify-between py-2"
          >
            <span class="font-medium text-gray-900">{{ label(m) }}</span>
            <span class="text-gray-500">{{ longDate(m.reached_on) }}</span>
          </li>
        </ul>
      </details>
    </div>
  </div>
</template>

<script setup lang="ts">
import { PartyPopper, Trophy } from 'lucide-vue-next'
import type { Milestone, MilestoneAxis, MilestonesData } from '@/types/runs'

const props = defineProps<{ data: MilestonesData }>()
defineEmits<{ dismiss: [id: string] }>()

// Miles first: that one moves every day and usually lands sooner.
const AXES: MilestoneAxis[] = ['miles', 'days']

const label = (m: Pick<Milestone, 'axis' | 'threshold'>): string => {
  const n = m.threshold.toLocaleString('en-US')
  return m.axis === 'miles' ? `${n} streak miles` : `Day ${n}`
}

const remaining = (axis: MilestoneAxis): string => {
  const left = props.data.next?.[axis].remaining ?? 0
  if (axis === 'days') return `${left.toLocaleString('en-US')} ${left === 1 ? 'day' : 'days'}`
  return `${left.toLocaleString('en-US', { maximumFractionDigits: 1 })} mi`
}

// Date-only strings parse as UTC, so format in UTC or US zones show the day before.
const longDate = (iso: string): string =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-US', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  })
</script>
