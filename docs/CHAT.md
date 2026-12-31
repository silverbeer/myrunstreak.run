# Habit checklist in Telegram and Slack

A daily checklist (run, push-ups, dog walk, water) that you complete by tapping
or replying. Entries go to `metric_entries`, so web, `stk` and both apps agree.

| Piece | Where |
|---|---|
| Habit rules, reading "30 pushups" | `backend/habits.py` |
| What is said, what a tap or command does | `backend/chat.py` |
| Delivery in one app | `backend/telegram.py`, `backend/slack.py` |
| Connecting, webhooks, signatures | `backend/routes/chat.py` |
| 7am checklist, 7pm reminder | `backend/jobs/habit_messages.py` |
| Off switches, times | `telegram:`, `slack:`, `habitMessages:` in `helm/myrunstreak/values.yaml` |

To add an app, implement `Channel` from `backend/chat.py`. Habit rules and
wording do not belong there.

- A tap or message in either app updates today's checklist in both. Undo removes
  the latest entry from either.
- Scheduled messages and milestones go to **one** app: the one the user chose
  (Settings, or the `reminders` command), otherwise Telegram, then Slack.
- The morning checklist is silent in Telegram. Slack has no silent messages.
- The evening reminder is sent only when something is open. It syncs runs first,
  because the scheduled syncs end at midday.
- Buttons work for today and yesterday, and count for the day on the message.
- Both apps resend what they think was lost. The event id is stored as the
  entry's `external_id`, so a resend never counts twice.
- Both get their reply before any work is done; Slack allows three seconds.
- Slack reserves `/`, so its commands are plain words: `today`, `pause`.
- Only a connected account in a direct message can log or read. Settings issues a
  signed code that expires in 10 minutes.
- The Telegram token is part of every Bot API URL. `backend/telegram.py` quiets
  httpx's request log and drops URLs from errors to keep it out of the logs.

Both apps read their secrets from the AWS secret `myrunstreak-app-secrets`. Keep
its existing keys: writing a new value replaces the whole JSON document. Turn an
app on only after its keys exist, because pods that reference a missing secret do
not start.

## Telegram: going live

1. Create a bot with [@BotFather](https://t.me/BotFather) and save its token in
   the 1Password `agents` vault.
2. Add `telegram_bot_token` and `telegram_webhook_secret` (from
   `openssl rand -hex 32`) to the AWS secret.
3. Set `telegram.enabled: true` in `values.yaml` and merge.
4. In Settings, choose **Connect Telegram** and press Start. This also registers
   the webhook.

## Slack: going live

1. At [api.slack.com/apps](https://api.slack.com/apps), choose **Create New App**,
   **From a manifest**, and paste [`slack-manifest.yaml`](slack-manifest.yaml).
   Install it to the workspace.
2. Save the **Bot User OAuth Token** and the **Signing Secret** (Basic Information)
   in the 1Password `agents` vault.
3. Add `slack_bot_token` and `slack_signing_secret` to the AWS secret.
4. Set `slack.enabled: true` in `values.yaml` and merge.
5. Once that is deployed, open **Event Subscriptions** in the Slack app, turn it
   on, set the URL to `https://api.myrunstreak.run/slack/events`, add the bot
   event `message.im`, and save. Slack checks the URL as you enter it, which is
   why this waits for the deploy.
6. In Settings, choose **Connect Slack** and send the message it shows to the app.
