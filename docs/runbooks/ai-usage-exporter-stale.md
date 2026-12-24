# AI usage exporter stopped polling

`ai-usage-exporter` has not finished a poll for longer than `ayeops_ai_poll_max_age_seconds`:
three poll intervals and ten minutes, 55 minutes with the default interval. It still answers
scrapes, so the spend, the tokens and the success gauges keep their last values, and the budget
and spike alerts cannot fire on what is spent since. Its `/health` answers 503 in this state and
Docker marks the container unhealthy. A failing API alone does not fire this alert: a poll whose
requests fail still finishes and sets `ayeops_ai_query_success` to 0.

## What to do

1. `docker compose logs --tail 50 ai-usage-exporter`: each finished poll logs a `poll` line with
   its duration. A `poll_crashed` line instead names the error that stopped a poll; the next
   interval tries again.
2. No line at all for several intervals: the poll hangs on requests that time out one after
   another. Check outbound HTTPS and DNS from the host, a proxy and the firewall.
3. `docker compose restart ai-usage-exporter` starts a new poll at once. The age counts from
   that start, so the alert resolves; it comes back if no poll finishes.
4. If it comes back, report the crash line as a bug of the [ai-usage](../modules.md#ai-usage)
   module.
