# GitHub exporter stopped polling

`github-exporter` has not finished a poll for longer than `ayeops_github_poll_max_age_seconds`:
three poll intervals and ten minutes, 25 minutes with the default interval. It still answers
scrapes, so the Actions minutes and the success gauges keep their last values,
`github-minutes-limit` and `github-query-failing` cannot fire on anything new, and no report
artifact is imported. Its `/health` answers 503 in this state and Docker marks the container
unhealthy. A failing API alone does not fire this alert: a poll whose requests fail still
finishes and sets `ayeops_github_query_success` or `ayeops_github_report_import_success` to 0.

## What to do

1. `docker compose logs --tail 50 github-exporter`: each finished poll logs a `poll` line with
   its duration. A `poll-crashed` line instead names the error that stopped a poll; the next
   interval tries again.
2. No line at all for several intervals: the poll hangs on requests that time out one after
   another. Check outbound HTTPS and DNS from the host, a proxy and the firewall.
3. `docker compose restart github-exporter` starts a new poll at once. The age counts from that
   start, so the alert resolves; it comes back if no poll finishes.
4. If it comes back, report the crash line as a bug of the [github](../modules.md#github)
   module.
