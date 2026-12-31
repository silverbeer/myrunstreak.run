import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import TelegramCard from '../TelegramCard.vue'
import { apiCall } from '@/config/api'

vi.mock('@/config/api', () => ({ apiCall: vi.fn() }))
const api = vi.mocked(apiCall)

beforeEach(() => {
  api.mockReset()
})

describe('TelegramCard', () => {
  it('is hidden where Telegram is not set up', async () => {
    api.mockResolvedValue({ available: false, connected: false, paused: false })
    const w = mount(TelegramCard)
    await flushPromises()
    expect(w.text()).toBe('')
  })

  it('turns Connect into a Telegram link', async () => {
    api.mockResolvedValueOnce({ available: true, connected: false, paused: false })
    api.mockResolvedValueOnce({ url: 'https://t.me/bot?start=abc' })
    const w = mount(TelegramCard)
    await flushPromises()
    await w.get('button').trigger('click')
    await flushPromises()
    expect(api).toHaveBeenLastCalledWith('/telegram/link', { method: 'POST' })
    expect(w.get('a').attributes('href')).toBe('https://t.me/bot?start=abc')
  })

  it('disconnects', async () => {
    api.mockResolvedValueOnce({ available: true, connected: true, paused: false })
    api.mockResolvedValueOnce(null)
    api.mockResolvedValueOnce({ available: true, connected: false, paused: false })
    const w = mount(TelegramCard)
    await flushPromises()
    await w.get('button').trigger('click')
    await flushPromises()
    expect(api).toHaveBeenCalledWith('/telegram/link', { method: 'DELETE' })
    expect(w.text()).toContain('Connect Telegram')
  })

  it('shows why connecting failed', async () => {
    api.mockResolvedValueOnce({ available: true, connected: false, paused: false })
    api.mockRejectedValueOnce(new Error('Telegram is not responding'))
    const w = mount(TelegramCard)
    await flushPromises()
    await w.get('button').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Telegram is not responding')
  })
})
