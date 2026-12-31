# Telegram checklist

A daily checklist (run, push-ups, dog walk, water) that you complete by tapping
or replying. Entries go to `metric_entries`, so web, `stk` and chat agree.

| Piece | Where |
|---|---|
| Habit rules, reading "30 pushups" | `backend/habits.py` (knows nothing about Telegram) |
| Messages, buttons, commands | `backend/telegram.py` |
| Webhook and account linking | `backend/routes/telegram.py` |
| 7am checklist, 7pm reminder | `backend/jobs/habit_messages.py` |
| Off switch, times | `telegram:` in `helm/myrunstreak/values.yaml` |

- The morning checklist is silent. The evening one buzzes, and only when
  something is still open. It syncs runs first, because the scheduled syncs end
  at midday.
- Buttons work for today and yesterday, and count for the day on the message.
- Telegram resends updates it thinks were lost. The update id is stored as the
  entry's `external_id`, so a resend never counts twice.
- Only a linked account in a private chat can log or read. Settings issues a
  signed link that expires in 10 minutes.
- The bot token is part of every Bot API URL. `backend/telegram.py` quiets
  httpx's request log and drops URLs from errors to keep it out of the logs.

## Going live

1. Create a bot with [@BotFather](https://t.me/BotFather) and save its token in
   the 1Password `agents` vault.
2. Add `telegram_bot_token` and `telegram_webhook_secret` (from
   `openssl rand -hex 32`) to the AWS secret `myrunstreak-app-secrets`. Keep the
   existing keys: writing a new value replaces the whole JSON document.
3. Set `telegram.enabled: true` in `values.yaml` and merge. Do this after step 2:
   pods that reference a missing secret do not start.
4. In the app, open Settings, choose **Connect Telegram**, and press Start. This
   also registers the webhook.
