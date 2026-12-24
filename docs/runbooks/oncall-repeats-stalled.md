# On-call bridge has not repeated alerts for 5 minutes

The bridge runs its repeat loop every 15 seconds: it repeats an unacknowledged alert, sends
again a first message that failed, and starts ringing when quiet hours end. The loop has not
finished for 5 minutes. New alerts still get their first message, but nothing repeats it, so a
night alert may stay silent in the morning. `/health` of the bridge answers `503` meanwhile and
Docker shows the container as unhealthy.

## What to do

1. Look at the open alerts in GoAlert now and acknowledge them there: their repeats are not
   coming.
2. `docker compose logs --tail 50 oncall-bridge` on the host. An `oncall-tick-failed` line names
   the error of each failed run (`ayeops_oncall_failures_total{op="tick"}` counts them).
3. No such line means the loop is stuck, most often in calls to Telegram that all time out:
   check `ayeops_oncall_failures_total{op="telegram"}` and
   [oncall-telegram-silent](oncall-telegram-silent.md).
4. `docker compose restart oncall-bridge` starts a new loop; open alerts are read back from the
   `oncall-state` volume. The alert clears once
   `ayeops_oncall_last_tick_timestamp_seconds` moves again.
5. If an alert that GoAlert announced in a bundle, several at once, was open, press Acknowledge
   under it in Telegram after the restart, also when you acknowledged it in GoAlert: a restarted
   bridge no longer asks GoAlert about it and repeats it again until the button is pressed. Its
   [incident topic](../modules.md#oncall) stays open, so close it in Telegram by hand, see the
   `bundle` rows of [oncall-failing](oncall-failing.md).
