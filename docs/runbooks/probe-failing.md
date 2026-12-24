# Probe failing

The URL did not answer its probe for 5 minutes, as seen from the probing host. A URL needs a 2xx
status after its redirects. A URL below an ingress domain is asked without following redirects,
so its first answer counts: 200, 204, a redirect such as the one to the sign-in, or 401. A
service behind a redirect of Traefik, such as the sign-in, has an alert of its own,
[`route-backend-down`](route-backend-down.md).

## What to do

1. Open the URL yourself, from another network if possible.
2. `probe_http_status_code` and `probe_failed_due_to_regex` on the probes dashboard narrow it down.
3. DNS or TLS failures show up as `probe_dns_lookup_time_seconds` or a missing `probe_ssl_earliest_cert_expiry`.
