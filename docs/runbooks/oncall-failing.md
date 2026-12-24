# On-call bridge fails to deliver

More than two failures of one kind in 15 minutes, by `op`:

| `op` | What failed | Look at |
|---|---|---|
| `relay` | Grafana's alert could not be handed to GoAlert | `docker compose ps goalert` and `docker compose logs --tail 50 goalert`; a `503` means the setup has not got through yet, see `setup` |
| `setup` | the bridge could not write the manifest into GoAlert | `docker compose logs oncall-bridge \| grep oncall-setup`: the `error` names what GoAlert refused; a login failure means `AYE_ONCALL_ADMIN_PASSWORD` changed after the admin was created, change it back or reset it in GoAlert |
| `telegram` | a message or the button removal failed | the bridge's log; Telegram answers `429` when rate limited, and that passes on its own |
| `goalert` | an acknowledge press was refused | the acknowledge API key may be gone: `docker compose restart oncall-bridge` mints a new one |
| `poll` | Telegram polling failed | [oncall-telegram-silent](oncall-telegram-silent.md) |
| `acks` | GoAlert refused or did not answer the read of its alert log for the incident journal | `docker compose ps goalert`; if GoAlert answers but refuses the query, the alert log key is gone or no longer matches its query: `docker compose restart oncall-bridge` mints a new one; if alerts of a bundle are still open, read the `bundle` rows below before the restart. Paging is not affected, only `acknowledged` in the [incident journal](../modules.md#incidents) |
| `state` | the bridge could not write its state (`alerts.json`) | the disk of the host: `df -h` and `df -i`. The bridge goes on from memory and writes again on its own; a restart before that forgets the open alerts it could not write |
| `tick` | a run of the repeat loop failed | `docker compose logs oncall-bridge \| grep oncall-tick-failed`, then [oncall-repeats-stalled](oncall-repeats-stalled.md) |
| `bundle`, and one message with a number and a link | GoAlert announced several alerts at once and the bridge could not read them | open GoAlert and acknowledge there; `docker compose ps goalert`, then `docker compose restart oncall-bridge`, which switches bundles off again and renews the alert log key. If other alerts repeat at the same time, read the next row before the restart |
| `bundle`, and alerts with their own messages go on repeating | the bridge sent every alert of a bundle, but cannot read whether they were acknowledged or closed since | `docker compose ps goalert`. Once GoAlert answers, the bridge reads within 15 seconds what was acknowledged there and stops the repeats: no restart is needed. If GoAlert runs and the reads still fail, the alert log key is gone: press Acknowledge in Telegram under each of these alerts first, then `docker compose restart oncall-bridge` for a new key. A restarted bridge no longer asks about these alerts: only the button stops their repeats, and an [incident topic](../modules.md#oncall) of theirs that is still open stays open, so close it in Telegram by hand |
| `unknown` | GoAlert sent a kind of message the bridge does not know, and nothing was sent on | the GoAlert image was moved off the version the module pins, or something else posts to the bridge's webhook address |

Critical alerts still reach the ops channel through Grafana's second route while this lasts.
After a fix, send a test from GoAlert (your profile, the contact method `Telegram oncall bridge`,
Send test): the bridge answers in Telegram.
