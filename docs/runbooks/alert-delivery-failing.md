# Grafana fails to deliver notifications

The newest notification Grafana sent to the contact point (`receiver` label) ended with an
error, as the contact point page shows it ("last delivery attempt" and its error), and no later
attempt succeeded for 10 minutes. Alerts fire and are evaluated, but they do not reach the
channel. `grafana-reader` reads this state every 5 minutes on a fleet with an
[alert drill](../modules.md#alert-drill).

This alert is critical, so with the [`oncall`](../modules.md#oncall) module it reaches GoAlert
through its own webhook even while the Telegram, Slack or email leg is broken; without it, you
see it in Grafana, and the [sentinel](../modules.md#sentinel) and
[`alert-delivery-stale`](alert-delivery-stale.md) speak up once the period passes without a
delivery.

## What to do

1. Grafana on the central host, Alerting, Contact points: the error of the last attempt.
   `docker compose logs grafana | grep -i notify` has the same with the time.
2. Telegram: `401 Unauthorized` means `AYE_TELEGRAM_BOT_TOKEN` is wrong or was revoked;
   `400 chat not found` or `403 bot was kicked` means `AYE_TELEGRAM_CHAT_ID` is wrong or the
   bot left the chat. Slack: `403`, `404` or `410` mean the incoming webhook in
   `AYE_SLACK_WEBHOOK_URL` was revoked or its channel is gone or archived. Email: an SMTP
   error names the relay of [`mail`](../manifest.md#mail) and its answer.
3. A timeout or connection error: the Grafana host cannot reach `api.telegram.org`,
   `hooks.slack.com` or the mail relay; check its DNS and outbound firewall.
4. Fix the value in the `.env` of the Grafana host (and of the sentinel's host, which uses the
   same bot or webhook), then `docker compose up -d grafana`.
5. Prove it with the `curl` line of `aye drill`: a drill through the whole path. The Test
   button of the contact point sends a message too, but through a temporary copy of the
   contact point, so do not count on it to change the recorded attempt. The alert clears within
   5 minutes of the first successful attempt.
