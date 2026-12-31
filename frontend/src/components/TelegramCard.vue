<template>
  <div v-if="status?.available" class="bg-white rounded-xl border border-gray-100 shadow-sm p-6">
    <h2 class="text-lg font-semibold text-gray-900 mb-1">Telegram</h2>

    <template v-if="status.connected">
      <p class="text-sm text-gray-500 mb-4">
        Connected. Your daily checklist arrives here{{
          status.paused ? ' once you send /resume; messages are paused' : ''
        }}.
      </p>
      <button
        type="button"
        class="px-4 py-2 text-sm font-semibold rounded-lg border border-gray-200 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
        :disabled="busy"
        @click="disconnect"
      >
        Disconnect
      </button>
    </template>

    <template v-else>
      <p class="text-sm text-gray-500 mb-4">
        Get a daily checklist and log your habits by tapping or replying.
      </p>
      <!-- A link, not window.open: browsers block a popup opened after a request. -->
      <div v-if="url" class="space-y-2">
        <a :href="url" target="_blank" rel="noopener" class="btn-primary inline-block">
          Open Telegram and press Start
        </a>
        <p class="text-xs text-gray-500">
          The link works for 10 minutes.
          <button type="button" class="text-brand-600 hover:text-brand-700" @click="load">
            I've pressed Start
          </button>
        </p>
      </div>
      <button v-else type="button" class="btn-primary" :disabled="busy" @click="connect">
        Connect Telegram
      </button>
    </template>

    <p v-if="error" class="text-xs text-red-600 mt-3">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { apiCall } from '@/config/api'

interface TelegramStatus {
  available: boolean
  connected: boolean
  paused: boolean
}

const status = ref<TelegramStatus | null>(null)
const url = ref<string | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)

const run = async (work: () => Promise<void>): Promise<void> => {
  busy.value = true
  error.value = null
  try {
    await work()
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Something went wrong'
  } finally {
    busy.value = false
  }
}

const load = () =>
  run(async () => {
    status.value = await apiCall<TelegramStatus>('/telegram/link')
  })

const connect = () =>
  run(async () => {
    url.value = (await apiCall<{ url: string }>('/telegram/link', { method: 'POST' })).url
  })

const disconnect = () =>
  run(async () => {
    await apiCall<null>('/telegram/link', { method: 'DELETE' })
    url.value = null
    status.value = await apiCall<TelegramStatus>('/telegram/link')
  })

onMounted(load)
</script>
