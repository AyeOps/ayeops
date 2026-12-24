# Service of an ingress route down

The service behind an ingress route has accepted no TCP connection for 5 minutes. The probe of
the route's URL stops at a redirect Traefik answers without asking the service, to the sign-in or
from the root of VictoriaMetrics to `/vmui/`, so `probe-failing` stays quiet: only people who
follow the redirect, signed in where there is a sign-in, see the error, usually a 502.

The label `route` is the name of the route, `instance` the `<service>:<port>` it leads to, asked
by blackbox-exporter over the compose network of the host.

## What to do

1. `docker compose ps <service>` in the project of the host: stopped, restarting or unhealthy?
2. `docker compose logs --tail 100 <service>` says why; `container-restarting`
   often fires with this alert.
3. If the service runs, check that it listens on the port the route names in
   `modules.ingress.routes`, on every address and not only on `127.0.0.1`.
