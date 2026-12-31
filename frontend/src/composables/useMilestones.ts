import { ref } from 'vue'
import { apiCall } from '@/config/api'
import type { MilestonesData } from '@/types/runs'

export function useMilestones() {
  const milestones = ref<MilestonesData | null>(null)
  const error = ref<string | null>(null)

  const load = async (): Promise<void> => {
    error.value = null
    try {
      milestones.value = await apiCall<MilestonesData>('/stats/milestones')
    } catch (e) {
      error.value = e instanceof Error ? e.message : 'Failed to load milestones'
    }
  }

  /** Hide a celebration for good. It stays on screen if the server refuses. */
  const dismiss = async (id: string): Promise<void> => {
    error.value = null
    try {
      await apiCall<null>(`/stats/milestones/${id}/seen`, { method: 'POST' })
      if (milestones.value) {
        milestones.value = {
          ...milestones.value,
          unseen: milestones.value.unseen.filter((m) => m.id !== id),
        }
      }
    } catch (e) {
      error.value = e instanceof Error ? e.message : 'Failed to dismiss milestone'
    }
  }

  return { milestones, error, load, dismiss }
}
