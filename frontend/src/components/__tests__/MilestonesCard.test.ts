import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import MilestonesCard from '../MilestonesCard.vue'
import type { MilestonesData } from '@/types/runs'

const data: MilestonesData = {
  next: {
    miles: { threshold: 20000, current: 19654.6, remaining: 345.4, projected_on: '2027-04-06' },
    days: { threshold: 5000, current: 4513, remaining: 487, projected_on: '2028-05-01' },
  },
  unseen: [],
  history: [
    { axis: 'days', threshold: 4000, reached_on: '2025-08-05', streak_start: '2014-08-24' },
  ],
}

describe('MilestonesCard', () => {
  it('counts down on both axes with the projected date', () => {
    const w = mount(MilestonesCard, { props: { data } })
    const miles = w.get('[data-testid="next-miles"]').text()
    expect(miles).toContain('345.4 mi')
    expect(miles).toContain('20,000 streak miles')
    expect(miles).toContain('Apr 6, 2027')
    expect(w.get('[data-testid="next-days"]').text()).toContain('487 days')
  })

  it('lists past milestones and shows no banner when all are seen', () => {
    const w = mount(MilestonesCard, { props: { data } })
    expect(w.text()).toContain('Day 4,000')
    expect(w.text()).toContain('Aug 5, 2025')
    expect(w.find('[role="status"]').exists()).toBe(false)
  })

  it('celebrates an unseen milestone until dismissed', async () => {
    const unseen = [
      {
        id: 'm1',
        axis: 'miles' as const,
        threshold: 20000,
        reached_on: '2027-04-06',
        streak_start: '2014-08-24',
      },
    ]
    const w = mount(MilestonesCard, { props: { data: { ...data, unseen } } })
    expect(w.get('[role="status"]').text()).toContain('20,000 streak miles!')
    await w.get('[role="status"] button').trigger('click')
    expect(w.emitted('dismiss')).toEqual([['m1']])
  })

  it('renders history without a live streak', () => {
    const w = mount(MilestonesCard, { props: { data: { ...data, next: null } } })
    expect(w.find('[data-testid="next-miles"]').exists()).toBe(false)
    expect(w.text()).toContain('1 milestone hit')
  })
})
