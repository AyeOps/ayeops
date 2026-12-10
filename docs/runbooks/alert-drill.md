# Alert drill, nothing is broken

This is a drill. Nothing on the fleet is wrong. The [alert drill](../modules.md#alert-drill)
of the `grafana` module fires on its schedule (the first Monday of every month at 10:00 UTC by
default) or when someone started one with the command `aye drill` prints, and travels the same
path as a real alert: a rule evaluated by Grafana over VictoriaMetrics, the notification
policy, the contact point and the channel you read this in. The alert carries the label
`drill="true"`, its severity is the one `drill.severity` declares, and it resolves by itself
after about 10 minutes (15 for one started by hand).

That you read it is the point: the alert path works end to end today, and the
`grafana-reader` records this delivery, which keeps
[`alert-delivery-stale`](alert-delivery-stale.md) quiet for another period.

## What to do

1. Nothing, if the message arrived where on-call reads alerts. Do not silence the rule: a
   silenced drill is not delivered, and after the period `alert-delivery-stale` fires.
2. If it arrived somewhere nobody reads at night (a muted chat, an address nobody watches),
   that is the finding of the drill: fix the contact point or the channel, see
   [alerting](../manifest.md#top-level).
3. With `severity: critical` or `page` and the [`oncall`](../modules.md#oncall) module, GoAlert
   pages the person on call as well: acknowledge it, which proves that leg too. The
   [autopilot](../modules.md#autopilot) never receives a drill; its route skips `drill="true"`.
4. To move the drill, change `drill.day`, `drill.at` or `drill.every` of the `grafana` module
   and deploy the Grafana host; `aye drill` prints the next one.
