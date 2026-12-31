<template>
  <div
    v-if="apps.length"
    class="bg-white rounded-xl border border-gray-100 shadow-sm p-6"
  >
    <h2 class="text-lg font-semibold text-gray-900 mb-1">Daily checklist</h2>
    <p class="text-sm text-gray-500 mb-4">
      Log your run, push-ups, dog walk and water from chat, by tapping or
      replying.
    </p>

    <ul class="divide-y divide-gray-100">
      <li
        v-for="app in apps"
        :key="app.channel"
        class="py-4 first:pt-0 last:pb-0"
      >
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="font-medium text-gray-900">{{ LABELS[app.channel] }}</p>
            <p v-if="app.connected" class="text-xs text-gray-500">
              {{ describe(app) }}
            </p>
          </div>
          <div class="flex gap-2">
            <button
              v-if="app.connected && !app.reminders"
              type="button"
              :class="secondary"
              :disabled="busy"
              @click="sendRemindersTo(app.channel)"
            >
              Send reminders here
            </button>
            <button
              v-if="app.connected"
              type="button"
              :class="secondary"
              :disabled="busy"
              @click="disconnect(app.channel)"
            >
              Disconnect
            </button>
            <button
              v-else-if="invite?.channel !== app.channel"
              type="button"
              class="btn-primary"
              :disabled="busy"
              @click="connect(app.channel)"
            >
              Connect {{ LABELS[app.channel] }}
            </button>
          </div>
        </div>

        <div
          v-if="!app.connected && invite?.channel === app.channel"
          class="mt-3 space-y-2"
        >
          <!-- A link, not window.open: browsers block a popup opened after a request. -->
          <a
            v-if="invite.url"
            :href="invite.url"
            target="_blank"
            rel="noopener"
            class="btn-primary inline-block"
          >
            Open Telegram and press Start
          </a>
          <template v-else>
            <p class="text-sm text-gray-700">
              In Slack, send this as a direct message to
              <strong>{{ invite.bot }}</strong
              >:
            </p>
            <code
              class="block text-xs bg-gray-50 rounded-lg p-3 break-all select-all"
              >{{ invite.message }}</code
            >
          </template>
          <p class="text-xs text-gray-500">
            This works for 10 minutes.
            <button
              type="button"
              class="text-brand-600 hover:text-brand-700"
              @click="load"
            >
              I've done that
            </button>
          </p>
        </div>
      </li>
    </ul>

    <p v-if="error" class="text-xs text-red-600 mt-3">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from "vue";
import { apiCall } from "@/config/api";

type Channel = "telegram" | "slack";

interface ChatApp {
  channel: Channel;
  available: boolean;
  connected: boolean;
  paused: boolean;
  reminders: boolean;
}

/** Telegram gives a link to open; Slack gives a message to send to the bot. */
interface Invite {
  channel: Channel;
  url?: string;
  bot?: string;
  message?: string;
}

const LABELS: Record<Channel, string> = {
  telegram: "Telegram",
  slack: "Slack",
};
const secondary =
  "px-4 py-2 text-sm font-semibold rounded-lg border border-gray-200 text-gray-700 hover:bg-gray-50 disabled:opacity-50";

const apps = ref<ChatApp[]>([]);
const invite = ref<Invite | null>(null);
const busy = ref(false);
const error = ref<string | null>(null);

const describe = (app: ChatApp): string => {
  if (!app.reminders) return "Connected for logging";
  return app.paused
    ? "Connected. Reminders are paused"
    : "Connected. Reminders arrive here";
};

const run = async (work: () => Promise<void>): Promise<void> => {
  busy.value = true;
  error.value = null;
  try {
    await work();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "Something went wrong";
  } finally {
    busy.value = false;
  }
};

const refresh = async (): Promise<void> => {
  apps.value = (await apiCall<ChatApp[]>("/chat/links")).filter(
    (app) => app.available,
  );
};

const load = () => run(refresh);

const connect = (channel: Channel) =>
  run(async () => {
    const how = await apiCall<Omit<Invite, "channel">>(
      `/chat/${channel}/link`,
      { method: "POST" },
    );
    invite.value = { channel, ...how };
  });

const disconnect = (channel: Channel) =>
  run(async () => {
    await apiCall<null>(`/chat/${channel}/link`, { method: "DELETE" });
    invite.value = null;
    await refresh();
  });

const sendRemindersTo = (channel: Channel) =>
  run(async () => {
    await apiCall<null>("/chat/reminders", {
      method: "PUT",
      body: JSON.stringify({ channel }),
    });
    await refresh();
  });

onMounted(load);
</script>
