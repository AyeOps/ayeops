# Metrics store over its budget

For 30 minutes the VictoriaMetrics store on `host` has used more than the `budget` the
[metrics](../modules.md#store-budget-and-drop-list) module declares for it. The label `budget`
says which one:

- `disk`: the store's size, the sum of `vm_data_size_bytes`, is above `budget.disk`;
- `series`: its active series, `vm_cache_entries{type="storage/hour_metric_ids"}` (series that
  got a sample in the current hour), are above `budget.series`.

Nothing is lost yet. A budget is the room you decided the store may take, not the end of the
disk: [metrics-store-forecast](metrics-store-forecast.md) and [disk-full](disk-full.md) watch
that. A store far over its series budget needs more memory too, and gets slower to query.

## What to do

1. Look at the "Metrics store" row of the health dashboard: did the size or the series jump at
   one moment (a new exporter, a deploy) or grow steadily (more hosts, a longer `retention`)?
   "New series per hour" that stays high points at a label that changes all the time.
2. Find what holds the series. vmui on the store, `http://<host>:8428/vmui/`, "Explore
   cardinality", lists the metric names, labels and label values with the most series; in
   Grafana Explore, `topk(10, count by (__name__) ({__name__!=""}))` does the same at a cost, so
   run it once, not on a dashboard.
3. Keep out what nobody reads: add the metric name, or the metric with the offending label,
   to `drop` of the metrics module on the server, then `aye check` (it refuses an entry that
   would break an alert, a dashboard or the portal) and deploy. On an agent, a `drop` of its own
   also spares the link. Better still, fix the exporter or the application that puts a request
   path, an id or a timestamp into a label.
4. If the growth is wanted, raise the budget, shorten `retention`, or give the store more disk.
   Series already stored stay until `retention` ends; the size falls only then.
