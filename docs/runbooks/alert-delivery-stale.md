# No alert delivered within a drill period

Grafana has not delivered a single notification to the contact point (`receiver` label) for
longer than the period of the [alert drill](../modules.md#alert-drill): 8 days with
`every: week`, 36 days with `every: month`, the longest gap between two drills plus a day. The
drill should have fired at least once in that time, so either it did not fire, or it fired and
did not reach the channel. Real alerts take the same path, so assume they are lost too until
this clears.

`grafana-reader` asks Grafana every 5 minutes, with the admin password, for the state of its
contact points (`GET /api/alertmanager/grafana/config/api/v1/receivers`, the "last delivery
attempt" of the contact point page) and keeps the time of the newest attempt without an error in
`/tmp/delivery.json` of the `grafana-reader` volume, so a restart of Grafana or of the reader
does not reset it. Before the first delivery it counts from the reader's first start.

When this alert cannot reach you, the [sentinel](../modules.md#sentinel), if one watches the
Grafana host, reads the same record (its check `delivery`) and sends its own message, and its
dead-man ping stops until a delivery is recorded again.

## What to do

1. On the Grafana host, Alerting, Contact points: the contact point shows its last delivery
   attempt and the error, if any. An error: follow
   [alert-delivery-failing](alert-delivery-failing.md).
2. No attempt at all: Alerting, Alert rules, group `drill`: is the rule `aye-alert-drill`
   there, and is it silenced (Alerting, Silences)? A silence over `drill="true"` or over every
   alert swallows the drill. Is Grafana evaluating rules at all (the `AyeOps / Health`
   dashboard, `grafana_alerting_rule_evaluations_total`)?
3. Start a drill by hand: `aye drill` next to the manifest prints the `curl` line that pushes
   one sample of `ayeops_alert_drill_requested` into VictoriaMetrics; the rule fires within 3
   minutes and the message should arrive. If the push fails, VictoriaMetrics is the problem.
4. The reader itself: `docker compose logs grafana-reader` on the Grafana host; lines starting
   with `delivery:` name the HTTP status of the contact point request or a write error of the
   record. `ayeops_grafana_reader_delivery_last_success_timestamp_seconds` is the recorded time.
5. The alert clears within 5 minutes of the next delivered notification, plus the hour of `for`
   if it fires again.
