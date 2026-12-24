# Status page cannot send Telegram notices

The status page Worker sends the [notices](../status.md#notices) of an outage to a Telegram chat
from outside the fleet. It asks Telegram for that chat once an hour, and it records the answer to
every notice. For 15 minutes the chat has been refused, or no check has got through for 3 hours. A
refused notice counts until a message gets through, also when the outage it was about is over and
the hourly check passes: that check does not prove the right to write. Until this is fixed, an
outage that takes Grafana down too is announced to nobody.

## What to do

1. Read the reason: `docker compose logs status-reporter | grep '"notices"'` prints the `state`
   and Telegram's `error`. `GET https://<status hostname>/api/admin/notices`, behind Cloudflare
   Access, answers the same with the time of the check.
2. Go by the state and the error:

| State and error | Meaning | Fix |
|---|---|---|
| `refused`, `400 Bad Request: chat not found` | the chat id is wrong, or the bot was never added to the chat | add the bot to the chat, or correct `status_page.notify.telegram_chat_id` and run `aye status deploy` |
| `refused`, `403 Forbidden: ...` | the bot was removed or blocked, or may not write there | add the bot again and let it send messages |
| `refused`, `400 ... upgraded to a supergroup chat` | the group has a new id | usually nothing: the Worker follows the new id by itself. Put the new id into the manifest and run `aye status deploy` |
| `refused`, `401 Unauthorized` or `404 Not Found` | the bot token was revoked or is wrong | put the new `TELEGRAM_BOT_TOKEN` into Infisical and run `aye status deploy` |
| `unchecked` | no check has got through for 3 hours, or none ever has: Telegram does not answer the Worker, or the Worker has no `TELEGRAM_BOT_TOKEN` | run `aye status deploy`, which sets the secret; then the Worker's logs (`npx wrangler@4.148.0 tail`) |

3. Prove the fix with a real message: `aye status deploy --test-notice` sends one to the chat.
   When Telegram accepts it, the command clears the refusal the Worker holds, the Worker checks the
   chat on its next minute and the alert resolves with the push after that. After a refused notice
   nothing else clears it but the next notice that arrives or a new chat in the manifest.
