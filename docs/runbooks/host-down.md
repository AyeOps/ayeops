# Host down

No fresh node metrics from the host for three minutes: the machine is off or asleep, vmagent cannot reach storage, or node-exporter is down. A host of the manifest that has never reported fires it too: a new agent with a wrong token, a blocked port, or one that is not deployed yet.

The alert lasts as long as the host stays away and repeats every 4 hours; it resolves when the
host reports, or when the host leaves the manifest and the Grafana host is deployed. Only a host
that is not in the manifest (removed from it, or shipping here from another one) drops out by
itself, a day after its last sample.

## What to do

1. Is the host reachable at all (ping, ssh)? A laptop that sleeps fires this by design. If the
   host is expected to disappear (a workstation switched off at night, a machine on an
   unreliable link), mark it `volatile: true` in the manifest: `host-down` then leaves it out
   and [host-gone](host-gone.md) warns only after it has been away for a day, or the duration
   given. If the outage is planned and recurs (an update night, a weekly backup run that takes
   the box down), declare a `maintenance` window on the host instead of a silence in Grafana:
   it lives in the manifest, so nobody forgets it ([manifest](../manifest.md#volatile-hosts-and-maintenance-windows)).
2. On the host: `docker compose ps`; vmagent buffers to disk while storage is unreachable and replays when it is back. The buffer lasts until `queue_max` is full, then [metrics-shipping-dropped](metrics-shipping-dropped.md) follows; `curl -s http://127.0.0.1:8429/metrics | grep pending_data_bytes` on the host shows its size in bytes.
3. On the central host: is VictoriaMetrics up and is port 8428 reachable from the edge over the private address?
   With [`ingest_auth`](../modules.md#authenticated-ingest) on the central host, `401` in
   `docker compose logs vmagent` on the edge means its `AYE_METRICS_WRITE_TOKEN` is not
   its own token on the central host, `AYE_METRICS_INGEST_TOKEN_<HOST>` (`_EDGE` for `edge`); the
   samples wait in the queue until it is. A token of another host is accepted, and the samples
   then arrive under that host's name: `host-down` of this one goes on. A host that ships through
   a `url` other than the central host's own address has a token only when the central host names
   it in `ingest_hosts`, and sends it from the variable of its `token_env`. During the
   [move from the shared token of 0.5](../modules.md#authenticated-ingest) every updated agent
   gets `401` until the central host is deployed.
   A host that `probes.links` pings is held back while none of its zone answers: then
   [link-down](link-down.md) fires once for the zone instead. A `host-down` of such a host means
   the host still answers ping, or another host of its zone does, so the link is up and the host
   itself stopped reporting.
4. While the host is down its other alerts are held back (value 0 in Grafana, see `docs/modules.md`, grafana). Once `host-down` resolves, look at what fires on the host in the next minutes: that is what was hidden.
5. Fired right after a maintenance window of the host ended? The window holds the alert back
   only while it is open; a host still down two minutes after its end is down.
6. A new host that never reported: is it deployed at all, and after its token was set? There,
   `docker compose logs vmagent` names the refused address or the `401`. If the machine is not
   installed yet, mark it `volatile: true` until it is.
