# RDAP exporter stopped polling

`rdap-exporter` has not finished a poll for longer than `ayeops_rdap_poll_max_age_seconds`:
three poll intervals and ten minutes, 18 hours with the default interval. It still answers
scrapes, so `ayeops_domain_rdap_success` and the expiry dates keep their last values, and a
renewed or lost domain goes unnoticed. Its `/health` answers 503 in this state and Docker marks
the container unhealthy. A failing API alone does not fire this alert: a poll whose requests
fail still finishes and sets `ayeops_domain_rdap_success` to 0.

## What to do

1. `docker compose logs --tail 50 rdap-exporter`: a `poll_crashed` line names the error that
   stopped a poll; the next interval tries again. A finished poll logs nothing.
2. No line at all: the poll hangs on requests that time out one after another. Check outbound
   HTTPS and DNS from the host, a proxy and the firewall.
3. `docker compose restart rdap-exporter` starts a new poll at once. The age counts from that
   start, so the alert resolves; it comes back if no poll finishes.
4. If it comes back, report the crash line as a bug of the [probes](../modules.md#probes)
   module.
