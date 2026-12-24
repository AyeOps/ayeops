# Metrics store outgrows its room before samples age out

For 6 hours the VictoriaMetrics store on `host` has been heading for a size it has no room for.
At its current ingest rate, the samples of the last day, it reaches its peak when it holds
`retention` plus 31 days of samples: VictoriaMetrics deletes a monthly partition only on the
first day of the next month. The alert compares that peak, bytes per stored sample times
ingested samples, with the `budget.disk` of the
[metrics](../modules.md#store-budget-and-drop-list) module, or, without one, with the store's
size plus the free room on its disk (`vm_free_disk_space_bytes` minus
`vm_free_disk_space_limit_bytes`).

Nothing is lost yet; the forecast looks weeks ahead. When the disk does run out, VictoriaMetrics
switches to read-only and every host's vmagent queues until [metrics-shipping-dropped](metrics-shipping-dropped.md)
fires. Early in a store's life the estimate is a little high: the index of the first day weighs
more per sample than it will later.

## What to do

1. On the health dashboard, the panel "Store size and its room" draws the size, the budget, the
   room on disk and the peak at full retention. How far apart are the peak and the room, and
   since when did the ingest rate grow? "New series per hour" and "Active series" tell a new
   high-cardinality exporter from more hosts.
2. Lower the ingest: drop what nobody reads with `drop` of the metrics module
   ([metrics-store-budget](metrics-store-budget.md#what-to-do) shows how to find it), scrape
   less often (`scrape_interval`, up to `2m`), or remove scrape targets.
3. Or make room: a shorter `retention`, more disk under the store's volume, or a larger
   `budget.disk` when the disk has it. A shorter `retention` frees space as VictoriaMetrics
   deletes what falls outside it: parts during background merges, whole monthly partitions on
   the first day of the next month.
4. The alert resolves once the peak fits again; with a shorter `retention` the new value is in
   `ayeops_metrics_store_info` after the deploy.
