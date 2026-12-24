# Modules

Every built-in module, what it runs, its settings and its alerts. The module table of the
[README](../README.md#modules) marks each one stable or preview.

## Contents

| Module | What it is for |
|---|---|
| [`metrics`](#metrics) | VictoriaMetrics and vmagent; an agent host ships to a central one |
| [`logs`](#logs) | Loki and Alloy for the containers of the declared compose projects and journald |
| [`node`](#node) | node-exporter with textfile collectors for battery, AC power and a pending reboot |
| [`containers`](#containers) | cAdvisor: CPU, memory and restarts per container |
| [`smart`](#smart) | SMART health, bad sectors, NVMe wear and drive temperature |
| [`gpu`](#gpu) | NVIDIA GPU temperature, memory and driver health |
| [`network`](#network) | link state, speed, errors and Wi-Fi signal of the declared interfaces |
| [`disk-forecast`](#disk-forecast) | an alert when a filesystem fills up within 7 days |
| [`probes`](#probes) | blackbox-exporter for HTTP, TLS expiry, the host's own internet and the private network links, RDAP for domains |
| [`checks`](#checks) | the runners of the HTTP, TCP, SMTP, DNS, script and SQL checks declared under services |
| [`hygiene`](#hygiene) | a nightly prune of stopped containers, unused images and build cache |
| [`reconciler`](#reconciler) | starts again a declared container that Docker left down, with a back-off |
| [`image-updates`](#image-updates) | Diun over the containers on a floating tag |
| [`updates`](#updates) | self-hosted Renovate over your repositories, open and overdue updates as metrics |
| [`vulns`](#vulns) | a daily Trivy scan of every image the host's compose projects run |
| [`eol`](#eol) | end of support and security support of what the host runs, from endoflife.date |
| [`cloudflare`](#cloudflare) | edge traffic of proxied zones and the free-plan limits of R2, Workers and D1 |
| [`delivery`](#delivery) | deploy, CI, test and quality metrics from `aye report` |
| [`github`](#github) | GitHub Actions minutes and billed usage, and the importer of `aye report` artifacts |
| [`ai-usage`](#ai-usage) | spend and limits of AI providers |
| [`sentinel`](#sentinel) | a watcher on another host that messages when the central host stops answering, and once a day with a digest of every backup |
| [`oncall`](#oncall) | GoAlert escalation of critical alerts with a Telegram acknowledge button |
| [`incidents`](#incidents) | the incident journal and the `Incidents` dashboard |
| [`status`](#status) | the reporter that pushes signed component states to the status page Worker |
| [`autopilot`](#autopilot) | level 1 in shadow mode: a dossier and ranked hypotheses for each critical alert |
| [`grafana`](#grafana) | Grafana with the datasources, dashboards and alert rules of the enabled modules |
| [`ingress`](#ingress) | Traefik with HTTPS names for internal services and a wildcard certificate |
| [`auth`](#auth) | oauth2-proxy sign-in in front of every ingress route |
| [`portal`](#portal) | two static pages from the manifest: where things run and how to reach them |
| [`secrets`](#secrets) | a self-hosted secrets manager (Infisical by default) and `aye secrets` |
| [`errors`](#errors) | self-hosted error tracking for the Sentry SDKs (GlitchTip by default) |
| [`mcp`](#mcp) | an MCP hub on agentgateway with read-only tools |
| [`objectstore`](#objectstore) | the store for the off-site copies of other hosts: Garage or rest-server |
| [`backups`](#backups) | the metrics contract of every dump job, with alerts on a failed and a missing run |
| [`offsite`](#offsite) | restic copies of the newest dump of every backup job to another host, with restore tests |

After the modules: [flow baselines](#flow-baselines), an alert that compares a flow with its
own usual level, [database replication](#database-replication), the alerts of a declared
primary and replica pair, and [write your own module](#write-your-own-module).

## How a module renders

A module is data under `src/ayeops/modules/<name>/`:

| File | Purpose |
|---|---|
| `module.yaml` | summary, required modules, default settings, settings schema, the catalog entry of every service it can run, alerts, dashboards, files to copy, the external credentials it needs (`permissions`, `generated`) and the host directories it needs (`host_directories`) |
| `compose.yaml.j2` | Jinja template of its compose services and volumes |
| `scrape.yaml.j2` | Jinja template of its vmagent scrape jobs |
| `files/`, `dashboards/` | scripts, configs and Grafana dashboards copied into the rendered host; a `files` entry with `template: true` is rendered with the module settings first, and one with `live: true` is read by its service while it runs, so it stays out of the [config hash](deploy.md#config-hash) |

The renderer adds `mem_limit`, `cpus`, `platform`, `restart: unless-stopped`, the labels
`io.ayeops.service` and `io.ayeops.module`, log rotation, and turns container ports into
`127.0.0.1:<port>:<port>` unless the port is in `expose`. Every service a module can run has a
catalog entry that passes the same [rules](rules.md) as your own services; a test enforces it.

Log rotation is `logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}`, at
most 30 MB of docker log per container, whatever the daemon's own default is: a daemon without
`log-opts` in `daemon.json` keeps a container's `-json.log` growing until the container is
recreated. A service template that sets its own `logging` keeps it, and a module can set
`logging` at the top of its `module.yaml` for all its services. The [logs](#logs) module reads
container logs through the docker API (`loki.source.docker`), which follows json-file rotation,
so the rotation costs nothing but the history older than 30 MB on the host itself.

A module alert may set `no_data: alerting` when the absence of its series is the signal
(`host-down`, `target-down`); Grafana then fires the rule when the query returns nothing. The
default `no_data: ok` keeps the rule quiet without data, so a desktop without a battery does
not page through `battery-low`. Query errors of module alerts stay in Grafana's `Error` state.
An alert may also name a `provider`: it is rendered only when some host runs the module with
that `provider` setting, so a store on rest-server gets no `objectstore-down`, whose silence
would otherwise page forever. Likewise an alert with a `setting` is rendered only when some
host sets that setting of the module, so `offsite-drill` exists only with a `restore_drill`.
An alert with `only_with: grafana_reader` is rendered only when the
[`grafana-reader`](#grafana-reader) is, so `grafana-reader-failing` does not page on an install
without a consumer of the reader. `only_with: links` renders an alert only when some host's
[`probes.links`](#links-between-hosts) names a host to ping, so `link-down` and its hold on
`host-down` come together.

A module alert that aggregates by host keeps the `project` and `group` labels that
[vmagent](#metrics) puts on every sample: `max by (host, project, group) (...)`, not
`max by (host) (...)`, so the alert carries the host's group into
[notification grouping](#grafana). A host without a group has no `group` label, so its alert is
the same series as before; a test fails on a module alert that aggregates by host and drops them.

Every alert, of a module or of a service, links to the dashboard panel that draws what it
measures, when one is rendered. The rule gets Grafana's `__dashboardUid__` and `__panelId__`
annotations, so the alert in Grafana has «Go to dashboard/panel», the email carries Grafana's
dashboard and panel buttons, and the Telegram message a «dashboard» link («дашборд» with
`locale: uk`) next to the runbook. The panel is the one whose queries share the most metric
names with the alert's expression, panels of the alert's own module first; a panel that pins a
label of such a metric to another value than the alert does (`layer="gateway"` against
`layer="internet"`) does not count, and among the rest the panel pinning fewer labels the alert
leaves open wins, then dashboards by uid and panels in order; it is chosen among the dashboards as rendered for this manifest, so a
panel dropped by `ayeopsRequires` is never linked. Where the guess is wrong, an alert names its
dashboard itself: `dashboard: <uid>`, `dashboard: {uid: <uid>, panel: <id>}`, or
`dashboard: false` for none; `aye check` refuses a uid or panel id that no module or project
dashboard has (rule `alert-dashboard`). Grafana refuses to provision a rule with
`__dashboardUid__` and no `__panelId__`, and with it every other rule, so a link always names a
panel: a bare `<uid>`, or a panel this manifest does not render, links the panel of that
dashboard that draws the alert's metrics, else its first panel.

Image versions were the newest stable releases at least two weeks old when the slice was cut;
every one is published for `linux/amd64` and `linux/arm64`, which CI verifies.

## metrics

VictoriaMetrics `v1.157.0` single-node, vmagent `v1.157.0` and, with `ingest_auth`, vmauth
`v1.157.0`.

| Setting | Default | Meaning |
|---|---|---|
| `role` | `server` | `server` runs storage and vmagent; `agent` runs only vmagent |
| `retention` | `30d` | `-retentionPeriod` of storage |
| `scrape_interval` | `30s` | global scrape interval of vmagent, `1s` to `2m` (rule `scrape-interval`): the alerts judge a host by a sample younger than three minutes and rates over five |
| `queue_max` | `1GB` | on-disk buffer per remote_write URL while the target is unreachable; each target has its own |
| `remote_write` | none | `{host: <name>}`, or `{url: <url>}` with `token_env: <VAR>` for a bearer token or `user` and `password_env: <VAR>` for basic auth; required for `agent`, see [two targets](#two-targets) |
| `mirror` | none | a second target in the same forms, with its own queue, see [two targets](#two-targets) |
| `ingest_auth` | `false` | `server` only: vmauth answers port `8428` and writes need a token, see [authenticated ingest](#authenticated-ingest) |
| `ingest_hosts` | `[]` | `server` with `ingest_auth` only: names of the hosts that write here and that no `{host: <this server>}` names, those of another manifest and those of this one that ship through a `url`, each with a token of its own, see [authenticated ingest](#authenticated-ingest) |
| `without_auth` | none | the reason a `server` that exposes `8428` takes writes without `ingest_auth`, or why the `token_env` of a URL target opens another store than the servers of this manifest, or `{reason, until}`; silences the warnings of rule `metrics-ingest-auth`, see [waivers end](rules.md#waivers-end) |
| `networks` | `[]` | existing docker networks vmagent joins besides its own, e.g. the default network of your application's compose project, so a scrape job reaches its services by name without a published port; declared `external`, so the application stack never depends on this one |
| `backup` | `false` | `server` only: a daily snapshot archive of the store and a weekly restore test of it, see [backup of the store](#backup-of-the-store); needs [`backups`](#backups) on the host |
| `backup_hour` | `2` | UTC hour from which the daily archive runs |
| `backup_keep_days` | `2` | archives older than this many days are deleted after a new one is written |
| `backup_dir` | `/var/backups/ayeops/metrics` | host directory of the archives, mounted at `/backups`; host-init creates it, root only |
| `restore_test_days` | `7` | days between passing restore tests |
| `budget` | `{}` | `server` only: `disk` (`20GB`, powers of ten as VictoriaMetrics reads sizes) for the store's size and `series` for its active series, see [store budget](#store-budget-and-drop-list) |
| `drop` | `[]` | metric name patterns, or `{metric, labels}` entries, whose series or labels never reach the store, see [drop list](#store-budget-and-drop-list) |

vmagent labels every sample with `host=<host name>` and `project=<manifest project>`, and with
`group=<group>` when the host has a [group](manifest.md#host) (its `group`, else its `profile`).
Each host's own vmagent adds them on its way out, so an agent's samples carry the agent's
labels, not those of the host it writes to. They replace a label of the same name that a scraped
target exposes; with [`ingest_auth`](#authenticated-ingest) the server forces them once more, by
the token of the host. Samples written straight to VictoriaMetrics (the reports of `aye report`, the
GitHub importer, the recording rules of `delivery`) do not pass vmagent and keep their own
labels; their `project` is the reporting project. With `remote_write: {host: central}` it
writes to `http://<central address>:8428/api/v1/write`; the central host must run `role: server`
and expose `8428` on a private `public_bind` address. VictoriaMetrics single-node has no
authentication of its own, so without [`ingest_auth`](#authenticated-ingest) that private
address is all that protects the store. A laptop that sleeps keeps its samples on disk and
replays them on wake.

While storage is out of reach, vmagent buffers to `/vmagent-data` up to `queue_max`, then drops
the oldest blocks. With `-remoteWrite.inmemoryQueues=1` it sends freshly scraped samples ahead of
that backlog, so a host that reconnects reports at once and its backlog fills in behind; samples
arrive out of order, which VictoriaMetrics accepts, and so must a `remote_write: {url: ...}`
store, as it already must for vmagent's parallel queues. During an outage the newest blocks wait
in the in-memory queue, a few hundred blocks, before they move to disk, so a hard crash of the
host loses them; `docker compose stop` writes them to disk first.

Alerts: `target-down`; `metrics-shipping-backlog` (warning) when for 15 minutes the queue of a
target holds more than 30 minutes of its host's traffic, compressed bytes as
`rate(vmagent_remotewrite_block_size_bytes_sum[1h])` measures them, or more than half of its
room; `metrics-shipping-dropped` (critical) when in the last hour the full queue of a target
dropped blocks or its store rejected one with `400` or `409`. Both fire per target, with the
label `url` that vmagent gives the series of each queue: `1:secret-url` for `remote_write` (or
the local store of a server), `2:secret-url` for the `mirror`; vmagent hides the URL itself,
which may hold a key. The free room and the dropped blocks of a queue carry it as `name`, which
the alerts copy to `url`. The queue's own gauges travel through the queue:
while a host cannot reach storage at all, `host-down` fires and holds both back, and the drops
of such an outage show once the host reports again. The store's own alerts,
`metrics-store-budget` and `metrics-store-forecast`, are described below.

VictoriaMetrics, vmagent, vmauth and the vmalert of [delivery](#delivery) serve Go's profiler
under `/debug/pprof/` next to their metrics, to anyone who reaches the port. The modules close it
for everyone with `-pprofAuthKey=file:///proc/sys/kernel/random/uuid`: the kernel answers each
read of that file with a new random value, so no request can name the key, and there is no key to
store. To profile one, start a copy with a `-pprofAuthKey` of your own.

### Authenticated ingest

VictoriaMetrics single-node answers every request on `8428`: writes, queries, but also
`/api/v1/admin/tsdb/delete_series`, `/snapshot/*` and `/internal/force_merge`. Its only switch,
`-httpAuth.username` and `-httpAuth.password`, guards all of them with one password, so every
reader (Grafana, the portal, the sentinel, the MCP hub, the backup, the scrape of its own
`/metrics`) would need it, and so would every agent host, which could then delete as well as
write. So a server with `ingest_auth: true` keeps VictoriaMetrics off the host's ports and puts
vmauth `v1.157.0`, the proxy of the same project, on `8428` in front of it:

```yaml
metrics:
  role: server
  expose: [8428]
  ingest_auth: true
```

| Service | Limit | Role |
|---|---|---|
| `vmauth` | 128 MiB, 0.5 CPU | listens on `8428` (published on `public_bind` when exposed, else `127.0.0.1`), its own `/health` and `/metrics` on `8426` inside the compose network only; read-only root, no capabilities; config `metrics/vmauth.yaml` |

| Who | Credential | May reach |
|---|---|---|
| `agent-<host>` | `Authorization: Bearer <token of the host>` | `/api/v1/write`, as that host only: the vmagent of an agent, or of another server that mirrors here |
| `reports` | `Authorization: Bearer <AYE_METRICS_REPORT_TOKEN>` | `/api/v1/import/prometheus`: [`aye report`](delivery.md#where-the-samples-go) and `ci/deploy.sh` from a runner on the private network |
| anyone else, or a wrong token | none | `/health` (of VictoriaMetrics), the query API (`/api/v1/query`, `query_range`, `query_exemplars`, `series`, `labels`, `label/<name>/values`, `metadata`), `/api/v1/status/buildinfo`, `tsdb`, `top_queries`, `active_queries`, and `/vmui`: what the [sentinel](#sentinel) and a person at vmui read, as before |

Everything else answers `401` on the network: a write without its token, deletes, snapshots,
force merges, `/metrics` of the store. Reads stay as open as the private address makes them;
a token of one role cannot use the path of the other. The services of the server's own compose
project (vmagent, Grafana, the GitHub importer, the delivery recording rules, the backup)
reach `victoriametrics:8428` inside the compose network as before and need no token, and so
does vmui through an ingress route to `victoriametrics:8428`. On the host itself, the store's
admin calls go through the container:
`docker compose exec victoriametrics wget -qO- http://127.0.0.1:8428/snapshot/list`.

**A token per host.** Every host of the manifest whose `remote_write` or `mirror` names the
server (`{host: central}`, or a `url` with the server's own address and port) has a token of its
own there, `AYE_METRICS_INGEST_TOKEN_<HOST>` (the host's name in
capitals, `-` as `_`: `AYE_METRICS_INGEST_TOKEN_WEB_1`), and vmauth sends what comes with it to
`/api/v1/write?extra_label=host=<host>&extra_label=project=<project>`, with the host's `group`
when it has one. VictoriaMetrics puts these labels over whatever the sample carries, so root on
one host can write nonsense about that host and nothing about another: it can neither refresh the
backup metrics of the database server nor resolve its `host-down`. A host of another manifest
that writes here goes into `ingest_hosts` by name: it gets a token and the forced `host` label
the same way, keeps the `project` it sends, and names the variable in its own manifest with
`remote_write: {url: ..., token_env: <VAR>}`.

A host of this manifest that reaches the server through another URL (a DNS name, a TLS proxy, a
tunnel) goes into `ingest_hosts` too, since the manifest cannot tell where that URL leads:

```yaml
hosts:
  central:
    modules:
      metrics: {role: server, expose: [8428], ingest_auth: true, ingest_hosts: [edge]}
  edge:
    modules:
      metrics:
        role: agent
        remote_write: {url: https://metrics.example.com/api/v1/write, token_env: AYE_CENTRAL_TOKEN}
```

It gets the token `AYE_METRICS_INGEST_TOKEN_EDGE` on `central`, whose value goes into
`AYE_CENTRAL_TOKEN` on `edge`, all its labels are forced (`host`, `project`, `group`), and
`host-down` watches it like the agents that name the server. A host that already has a token
through its `remote_write` or `mirror`, and the server itself, are refused there. `aye check`
**warns** (rule `metrics-ingest-auth`) for a URL target with a `token_env` on a host that reports
to no store of the manifest while another host of it runs `ingest_auth`: list the host, or, when
the URL leads to another store, say so with `without_auth: <why>` on the host.

Four things this does not cover. A query that neither selects nor groups by `host`, such as a
service alert on `max(container_last_seen{name="web"})`, reads the series of every host: name
the host in it. The `reports` token may import any series, so it belongs on the runner that
reports deliveries and on no agent. A host that [probes links](#links-between-hosts) is trusted
with what it says about its peers. And no token limits how many series a host sends: watch
`budget.series`.

The tokens are generated values of the server (`aye secrets gen --manifest <file> --host
<server>` writes them, 32 random bytes as hex) and reach vmauth through its environment; the
rendered `metrics/vmauth.yaml` holds placeholders such as `%{AYE_METRICS_INGEST_TOKEN_EDGE}` and
`%{AYE_METRICS_REPORT_TOKEN}`, which vmauth fills from it. A host whose `remote_write` names
that server sends its token from its own `.env` as `AYE_METRICS_WRITE_TOKEN`, and one whose
`mirror` names it as `AYE_METRICS_MIRROR_TOKEN`, each a copy of the server's
`AYE_METRICS_INGEST_TOKEN_<HOST>`. The variable reaches vmagent through its `environment`, and its
command line holds the placeholder `-remoteWrite.bearerToken=%{AYE_METRICS_WRITE_TOKEN}`, which
vmagent fills itself, so neither the process list of the host nor `/debug/pprof/cmdline` shows
the token; the `token_env` and `password_env` of a URL target travel the same way.
`aye permissions` and `aye secrets gen` list each as a copy with its source
(`AYE_METRICS_INGEST_TOKEN_EDGE on central`), and `aye up` stops until it is set; a host whose
target has no `ingest_auth` needs neither. To rotate the token of a host, write the new value on
the server and on that host, then deploy both; until they match, the agent gets `401`, keeps its
samples in its queue and ships them afterwards.

Up to 0.5 one `AYE_METRICS_INGEST_TOKEN` was shared by every agent of a server, and it opens
nothing any more. No token is valid both before and after the deploy of the server: an agent that
has its new token is refused (`401`) from its own deploy until the server is deployed, which a
[rollout](deploy.md#fleets) does last, and an agent that still has the old one is refused from
then on. Agents queue their samples meanwhile, up to `queue_max`, and ship them afterwards, but
`host-down` (critical) fires for each about five minutes after its samples stop. The critical rules
that also fire on silence follow where every host that feeds them is such an agent:
`backup-missing` and `offsite-stale` about 15 minutes after the samples stop, `objectstore-down` or
`reststore-down` about 10, when no server or other host reports the same series. Every alert
declared under [`services`](manifest.md#alert) whose series come only from such agents fires too,
about five minutes plus its `for` after the samples stop. So:

1. Name in `ingest_hosts` every host that used the shared token and whose target the manifest does
   not recognise as the server: hosts of another manifest, and hosts of this one that ship through
   a DNS name, a proxy or a tunnel.
2. Set all the new tokens on the server before the first agent is deployed: `aye secrets gen`
   makes them. The deploy of the server stops while one is missing, and until it goes through
   the updated agents stay refused. Do not give the old shared value to several hosts: vmauth does
   not start with the same token twice.
3. On each agent replace `AYE_METRICS_WRITE_TOKEN` (and `AYE_METRICS_MIRROR_TOKEN`, or the
   `token_env` of a URL) by the copy of its own token. `aye secrets gen` cannot notice the old
   value, since the variable is already set.
4. Silence these rules in Grafana for the time of the rollout, with one matcher on `alertname`, the
   title of the rule: `alertname` =~
   `Host down|Backup job missed its schedule|No off-site backup within 26 hours or the rpo|Object store down|Append-only backup store down`.
   Add the titles of the alerts of your own `services` that only such agents feed. Copy them from
   the alert rules in Grafana, not from the manifest: the alert of a check without a `title` is
   called `Check <id> failing`, and a [flow baseline](#flow-baselines) becomes several rules with a
   suffix each, such as `<title>: stopped`, which is critical even where the alert is a warning and
   fires later, once its window is empty. Drop the titles whose series the server reports too. A
   `maintenance` window in the manifest does not help: it reaches Grafana only with the deploy of
   the central host, the last step.
5. Roll out, the agents and then the server. A higher `--parallel` makes the gap shorter.
6. If the rollout stops half way, fix the failed host and run it again, or deploy the server at
   once with `aye deploy --host <server>`: that ends the gap of the agents already updated, and
   the others are refused until their own deploy.
7. When every host reports, end the silence and delete `AYE_METRICS_INGEST_TOKEN` from the
   server's `.env`. A `host-down` that still fires now names an agent without its own token.

`aye check` **warns** (rule `metrics-ingest-auth`) for a `role: server` that exposes `8428` on a
`public_bind` that is not a loopback address without `ingest_auth`: anyone who reaches that
address may write, delete and snapshot the store. `without_auth: <why>`, or
`{reason, until}`, states the reason and silences the warning, a [waiver that ends](rules.md#waivers-end)
like the others; `ingest_auth` on an `agent` fails the same rule. vmauth is scraped as job
`vmauth`; `target-down` covers it, and while it is down the agents' queues grow
(`metrics-shipping-backlog`).

### Two targets

`mirror` gives vmagent a second `-remoteWrite.url`: every sample, after the drop list, goes to
both, each through its own on-disk queue of up to `queue_max` under
`/vmagent-data/persistent-queue/<n>_<hash>`. vmagent pushes to the queues side by side, so a
target that is down fills its own queue and the other one keeps shipping; vmagent would block
only with `-remoteWrite.disableOnDiskQueue`, which the module never sets. A server mirrors its
own vmagent (the local store stays the first target); an agent mirrors what it sends to its
`remote_write`.

```yaml
metrics:
  role: agent
  remote_write: {host: central}
  mirror:
    url: https://prometheus.example.net/api/prom/push
    user: "123456"
    password_env: AYE_MIRROR_PASSWORD
```

The mirror is another AyeOps metrics server, `{host: <name>}` (with its token when that server
has `ingest_auth`), or any store that takes the Prometheus remote_write protocol,
`{url: <url>}`, with `token_env` naming the `.env` variable of a bearer token, or `user` and
`password_env` for basic auth. vmagent takes one value per target for each credential flag, in
the order of the URLs, and applies a lone value to every URL, so the module always writes one
per target, empty for a target without it: a credential never reaches the other store. vmagent
splits these values at commas, so a URL or user with a comma is refused by the schema, and a
secret must not hold one. `aye check` refuses (rule `remote-write-target`) a mirror that names
the host itself or repeats `remote_write`, and checks a `{host}` mirror like a `remote_write`
host. The portal draws it as a second `write` edge.

Only what passes the host's vmagent is mirrored: the reports of `aye report`, the GitHub
importer and the recording rules of `delivery` write to the server's VictoriaMetrics directly
and stay there. Grafana and the alerts read the server of the fleet, so the queue gauges of a
mirror reach them like every other sample of the host, through the first target.

### Store budget and drop list

A metrics store fills its disk slowly and then all at once: one exporter that puts a request
path, a user id or a pod name into a label adds series on every scrape, and the store's size and
memory follow. The module gives the store a declared room and a way to keep such series out.

```yaml
metrics:
  role: server
  retention: 90d
  budget:
    disk: 40GB
    series: 300000
  drop:
    - "go_.*"
    - metric: http_request_duration_seconds_bucket
      labels: [path]
```

**What the store reports.** The vmagent of a `role: server` host renames the store's own
`vm_app_version` series, by `metric_relabel_configs` of the `victoriametrics` scrape job, to
`ayeops_metrics_store_info`, with the labels `retention_seconds` (`retention` in seconds, a year
as 365 days like VictoriaMetrics), `budget_disk_bytes` and `budget_series` when declared, next
to its `version` and `short_version`. The declared numbers live in the store, so alerts and
panels read them with MetricsQL's `label_value()` and need no render-time constants; no extra
scrape and no extra container. Usage comes from VictoriaMetrics `v1.157.0` itself, as its own
Grafana dashboard reads it: `vm_data_size_bytes` summed over its types (the disk the store
uses), `vm_cache_entries{type="storage/hour_metric_ids"}` (series that got a sample in the
current hour, the active series), `vm_new_timeseries_created_total` (churn),
`vm_rows{type!~"indexdb.*"}` and `vm_rows_added_to_storage_total` (stored and ingested samples)
and `vm_free_disk_space_bytes` minus `vm_free_disk_space_limit_bytes` (room left on its disk).

**Alerts.** `metrics-store-budget` (warning, for 30 minutes) fires per declared budget, with the
label `budget="disk"` or `budget="series"`, while usage is above it. It is rendered only when
some host declares a `budget`. `metrics-store-forecast` (warning, for 6 hours) runs on every
fleet with a metrics server and needs nothing declared: the store's bytes per stored sample
times its ingest rate over the last day times `retention` plus 31 days is the size it reaches
at its peak (VictoriaMetrics deletes a monthly partition only on the first day of the next
month, so it holds up to `retention` plus one month); the alert fires when that is more than
the disk budget, or, with no `disk` budget, more than the store's size plus the free room on its
disk. It is the estimate the VictoriaMetrics capacity guidance makes (size after a day times
the days of retention), early in the store's life a little high, since the index of the first
day weighs more than it will later. Both link the "Store size and its room" panel of the
health dashboard. Runbooks: [metrics-store-budget](runbooks/metrics-store-budget.md),
[metrics-store-forecast](runbooks/metrics-store-forecast.md).

**Dashboard.** The row "Metrics store" of the health dashboard draws the store size, the disk
budget, the room on disk and the peak at full retention; active series against the series
budget; and new series per hour. The top metric names by series count are not drawn: they come
from `/api/v1/status/tsdb`, which the Prometheus datasource of Grafana cannot query, and the
PromQL alternative, `count by (__name__)` over every series, is too heavy for a panel that
refreshes every minute; VictoriaMetrics' own vmui shows them under "Explore cardinality" at
`http://<server>:8428/vmui/`.

**The drop list.** Each entry is a regular expression that must match a metric name in full,
the way relabeling anchors it, or `{metric, labels}`: with `labels`, the series stay and lose
those labels, only on metrics `metric` matches, or on every series without `metric`. A string
or a `metric` alone becomes `action: drop` on `__name__`, an entry with labels becomes
`action: labeldrop` with `if: '{__name__=~"<metric>"}'`. The rules go to `metrics/relabel.yaml`:

- on `role: server`, VictoriaMetrics reads it with `-relabelConfig` and applies it to every
  sample it ingests: from every host's vmagent, from `aye report` and from the GitHub importer;
- on `role: agent`, and on a server whose vmagent also writes elsewhere (a `remote_write` or a
  `mirror`), its vmagent reads it with `-remoteWrite.relabelConfig` and drops before it ships,
  which also spares the link and the queues; the flag applies to every target, so both
  targets of a [mirror](#two-targets) receive the same series.

A server's list therefore covers the whole fleet; an agent's covers what it ships. A series
dropped never existed for the store: what it held before stays until retention ends. Dropping
a label merges series that differed only in it into one, whose samples then interleave, so drop
a label only from a metric where that is meant (a histogram bucket per path), or drop the
metric. `aye check` refuses an entry that drops a metric, or a label, an alert, a dashboard
panel or a portal query of the fleet reads, and a pattern RE2 reads otherwise than Python (rule
[`metrics-drop`](rules.md#host-and-module-rules)).

### Backup of the store

The store holds the history every dashboard, baseline, forecast and incident reads, and a copy
of its live directory is no backup: VictoriaMetrics merges and deletes parts while it runs, so a
plain copy can miss files or hold a mix of two moments. With `backup: true` the module takes
the copy the way VictoriaMetrics supports, from an instant snapshot, and proves weekly that the
copy opens. It is off by default because it costs disk, not a surprise: every archive is a
full copy of the store on the host's disk, `backup_keep_days` of them plus one during the
restore test, and 512 MiB more in the host's [memory budget](rules.md). `aye check` warns
(rule `metrics-backup`) for a `role: server` host that runs `backups` for its other dumps but
not this one, and fails when `backup` is set on an `agent` or on a host without `backups`.

```yaml
metrics:
  role: server
  backup: true
backups: {}
```

| Service | Limit | Role |
|---|---|---|
| `victoriametrics-backup` | 512 MiB, 0.5 CPU | `metrics/backup.sh` on the pinned `victoria-metrics` image itself (its busybox `sh`, `wget` and `tar`, and the `victoria-metrics-prod` binary for the test), read-only root, no capabilities, the store's volume mounted read-only |

**The archive.** Every 5 minutes, and first 2 minutes after the container starts, the script
looks for today's archive; when there is none and the UTC hour has reached `backup_hour`, or
when no archive exists at all, it

1. asks the store for a snapshot, `GET /snapshot/create` on `victoriametrics:8428`, which
   answers `{"status":"ok","snapshot":"<name>"}`. A snapshot is instant and takes no space at
   first: hard links to the immutable parts below `<storage>/snapshots/<name>`, with relative
   links from `data/small`, `data/big` and `data/indexdb` to the parts' own snapshot
   directories and a copy of `metadata`;
2. writes `tar -ch` of that directory to a dot-file in `/backups`, so `-h` stores the files the
   links point to, not the links: VictoriaMetrics warns that `cp` or `rsync` of a snapshot
   misses data, because they copy the links as links;
3. deletes the snapshot with `GET /snapshot/delete?snapshot=<name>`, also when `tar` failed,
   and renames the dot-file to `victoriametrics-<YYYYmmddTHHMMZ>.tar` only when it is complete
   and not empty;
4. deletes archives older than `backup_keep_days`.

All of it runs through [`backups/backup_run.sh`](#backups), so each attempt reports as the
backup job `metrics` (schedule `0 <backup_hour> * * *` UTC, threshold `93600`, 26 hours) with
the same metrics and the same `backup-failed` and `backup-missing` as every other dump. The
archive is not compressed: the parts are compressed already, and an uncompressed tar of the
mostly unchanged parts deduplicates well in restic. A snapshot is never left behind for long:
its name sits in `/backups/.snapshot` until the delete succeeded, the next pass deletes it when
a run was killed, and VictoriaMetrics deletes snapshots older than `-snapshotsMaxAge` (3 days by
default) on its own; `vm_snapshots` counts them.

**Off-site.** The archives are files in `backup_dir` on the host, so [offsite](#offsite) copies
them like any dump, as an entry of `source` (a tar has no `pg_dump` header):
`metrics: {files: /var/backups/ayeops/metrics/victoriametrics-*.tar, verify: none}`, with a
`schedule` after `backup_hour` plus the archive's duration and `settle_minutes`. The off-site restore test then proves the bytes; the
restore test below proves the store.

**The restore test.** After the first archive and then every `restore_test_days`, the script
unpacks the newest archive into `/backups/.restore`, starts a second VictoriaMetrics from the
same image on it, listening on `127.0.0.1:8438` inside the container only, so nothing writes to
it, with `-retentionPeriod=100y`, so it deletes nothing of the restored data, waits up to 10
minutes for `/health`, and asks
`count(last_over_time(up[1h]))` at one minute after the archive's time. The test passes when
the answer is a number above 0: the archive opens as a store and holds the samples of the hour
before it was taken. Then it stops the instance and deletes `/backups/.restore`, also after a
failure; a failed test retries after 6 hours. It proves the archive restores into the pinned
VictoriaMetrics; restoring it into the live store is the
[runbook](runbooks/metrics-restore-test.md#restore-the-store-from-an-archive).

Metrics in the node textfile directory (`ayeops_backup_restore_metrics.prom`), each with the
label `backup="metrics"`: `ayeops_backup_restore_test_ok`,
`ayeops_backup_restore_test_last_attempt_timestamp_seconds`,
`ayeops_backup_restore_test_last_success_timestamp_seconds` (0 until the first pass),
`ayeops_backup_restore_test_duration_seconds`, `ayeops_backup_restore_test_series` (the series
of `up` found), `ayeops_backup_restore_test_backup_timestamp_seconds` (the time of the archive
tested) and `ayeops_backup_restore_test_deadline_timestamp_seconds`, when a pass is due at the
latest: the last pass, or the first start, plus `restore_test_days` plus one day. The textfile
is also the test's state. They are a sibling of the off-site `ayeops_offsite_restore_test_*`,
which has no `backup` label because it tests the one copy of its host; the `backup` label leaves
room for restore tests of other dumps.

Alert `metrics-restore-test` (warning, also on silence): the last test failed, or the deadline
passed. It exists only while some host has `backup: true`. Runbook:
[metrics-restore-test](runbooks/metrics-restore-test.md). The container touches
`/tmp/backup.alive` on every pass and every minute of an archive or a test, which its
healthcheck watches. Its variables: `AYE_BACKUP_DIR`, `AYE_STORAGE_DIR`, `AYE_TEXTFILE_DIR`,
`AYE_VM_URL`, `AYE_BACKUP_HOUR`, `AYE_BACKUP_KEEP_DAYS`, `AYE_RESTORE_TEST_DAYS`, and for tests
`AYE_BACKUP_ONCE=1` (one pass, no start delay), `AYE_BACKUP_CLOCK` (as for the
[secrets](#secrets) dump), `AYE_RESTORE_CLOCK` (replaces `date +%s`), `AYE_BACKUP_FETCH`
(replaces `wget -q -T 60 -O -`) and `AYE_VM_BINARY`.

## logs

Loki `3.7.10` single binary on local disk, Alloy `v1.22.1` and, with `ingest_auth`, vmauth
`v1.157.0`. Needs `metrics` on the same host,
which scrapes both.

| Setting | Default | Meaning |
|---|---|---|
| `role` | `server` | `server` runs Loki and Alloy; `agent` runs only Alloy |
| `retention` | `30d` | `retention_period` of Loki, enforced by its compactor |
| `push` | none | `{host: <name>}`, or `{url: <url>}` with `token_env: <VAR>` for a bearer token; required for `agent` |
| `projects` | none | compose projects to ship instead of the declared ones |
| `journald` | `false` | also ship the systemd journal of the host |
| `ingest_auth` | `false` | `server` only: vmauth answers port `3100`, pushes and queries need a token each, see [authenticated logs](#authenticated-logs) |
| `without_auth` | none | the reason a `server` that exposes `3100` answers without `ingest_auth`, or `{reason, until}`; silences rule `logs-ingest-auth`, see [waivers end](rules.md#waivers-end) |

Alloy reads the docker socket read-only and tails running containers only. Every line carries
`host`, `project`, `compose_project`, `compose_service`, `container` and `job` (`docker` or
`journald`), and `group` when the host has one, the same values as on its metrics.
It ships only the compose projects of its host: the AyeOps stack itself (`<project>-<host>`)
and every entry of the host's `compose` list, by its `name`, else the `name:` of the file, else
the directory of the file, as docker compose names it. A host shared with other stacks therefore
ships nothing of theirs. `projects` replaces the `compose` list; the AyeOps stack stays. A
one-shot `docker run` belongs to no compose project and is not shipped.

With `journald: true` Alloy also reads `/var/log/journal` and `/run/log/journal`, labels lines
with `unit` and `level`, and drops the entries of containers that log through the journald
driver, which Alloy already ships from docker.

With `push: {host: central}` Alloy pushes to `http://<central address>:3100/loki/api/v1/push`;
the central host must run `role: server` and expose `3100` on a private `public_bind` address.
Loki has no authentication of its own, so set [`ingest_auth`](#authenticated-logs) there. Grafana gets a `Loki` datasource (uid `loki`) when a logs
server exists in the fleet: `http://loki:3100` on its own host, the server's address otherwise.
Loki and Alloy log at `warn`, so their own request logs do not loop back into Loki; the Alloy of
the server drops the two lines Loki still logs about [refused deletes](#authenticated-logs) with
every query.

Alerts: `target-down` for both, `logs-ingestion-errors` when Loki discards lines,
`logs-shipping-failing` when Alloy drops lines it could not push. A full Loki volume shows as
`disk-full` of the docker root filesystem.

### Authenticated logs

Loki answers everyone who reaches `3100`. Without `ingest_auth`, a host or a container on the
private network reads every log line of the fleet with whatever secrets applications print,
pushes lines under the labels of any host (the [autopilot](#autopilot) reads logs as evidence and
the reconciler's lines as proof of a fix), fills the disk of the central host and stops Loki with
`GET /ingester/shutdown`. A server with `ingest_auth: true` keeps Loki off the host's ports and
puts vmauth, the proxy that guards the [metrics store](#authenticated-ingest), on `3100`:

```yaml
logs:
  role: server
  expose: [3100]
  ingest_auth: true
```

| Service | Limit | Role |
|---|---|---|
| `loki-auth` | 128 MiB, 0.5 CPU | listens on `3100` (published on `public_bind` when exposed, else `127.0.0.1`), its own `/health` and `/metrics` on `8426` inside the compose network only; read-only root, no capabilities; config `logs/loki-auth.yaml` |

| Who | Credential | May reach |
|---|---|---|
| `agents` | `Authorization: Bearer <AYE_LOGS_INGEST_TOKEN>` | `/loki/api/v1/push`: the Alloy of every agent, and [`aye report`](delivery.md#where-the-samples-go) from a runner on the private network |
| `readers` | `Authorization: Bearer <AYE_LOGS_QUERY_TOKEN>` | the query API that Grafana uses: `/loki/api/v1/query`, `query_range`, `series`, `labels`, `label/<name>/values`, `patterns`, `index/stats`, `index/volume`, `index/volume_range`, `detected_labels`, `detected_fields`, `status/buildinfo` |
| anyone else, or a wrong token | none | `/ready` |

Deletes, `/ingester/shutdown`, `/config`, `/metrics` and live tail pass for nobody. Unlike the
queries of the metrics store, those of Loki need a token, since logs hold what applications print.

Both tokens are generated values of the server (`aye secrets gen`). An agent whose `push` names
the server carries `AYE_LOGS_WRITE_TOKEN`, a copy of its `AYE_LOGS_INGEST_TOKEN`; a Grafana or
autopilot on another host than the log server carries `AYE_LOGS_READ_TOKEN`, a copy of
`AYE_LOGS_QUERY_TOKEN`. `aye permissions` lists each copy with its source and `aye up` stops until
it is set. Grafana, the autopilot and Alloy on the server itself reach `loki:3100` inside the
compose network and need none. An agent with a wrong token gets `401`, and Alloy drops the lines
refused this way instead of keeping them. So to turn `ingest_auth` on, set the tokens in every
`.env` and deploy the agents first, the server last: Loki without vmauth ignores the token, and no
line is lost.

What the token does not do: it is the same for every agent and names no host, so a compromised
agent can still push lines under another host's labels. The services of the server's own compose
project, and processes on that host, which reach the container's address without a published port,
still talk to Loki directly.

With or without `ingest_auth`, `deletion_mode: disabled` makes Loki refuse every delete request;
`retention` still removes old lines. Loki 3.7 then logs a warning and an error, `deletion is not
available for this tenant`, for every part it splits a query into: about 10 lines for a query over
an hour, 140 over a day and 1000 over a week. They say nothing about the health of Loki and stay in
its docker log (at most 3 files of 10 MB). Alloy on the server drops them before they are stored:
in Loki they would fill the 500 lines the [autopilot](#autopilot) reads for an alert of that host
and push the real errors out.

`aye check` **warns** (rule `logs-ingest-auth`) for a `role: server` that exposes `3100` on a
`public_bind` that is not a loopback address without `ingest_auth`. `without_auth: <why>`, or
`{reason, until}`, silences it, a [waiver that ends](rules.md#waivers-end) like the others;
`ingest_auth` on an `agent` fails the same rule. vmauth is scraped as job `loki-auth`.

## node

node-exporter `v1.13.1` with the host root mounted read-only and `pid: host`. It runs on the
compose network, so its network interface metrics describe the container, not the host; the
[network](#network) module reads the host's.

| Setting | Default | Meaning |
|---|---|---|
| `battery` | `false` | run the battery textfile collector (busybox `1.38.0`) |
| `battery_interval` | `60` | seconds between battery readings |
| `textfile_dir` | none | absolute host directory bind-mounted as the textfile directory instead of the `node-textfile` volume |
| `reboot` | `false` | run the reboot textfile collector (busybox `1.38.0`) |
| `reboot_interval` | `600` | seconds between reboot checks |
| `rslave` | `true` | mount the host root into node-exporter with `rslave` propagation, so a filesystem mounted after the start shows up without a restart; `false` for Docker Desktop on macOS, which refuses that mount (`path / is mounted on / but it is not a shared or slave mount`) |

The battery collector reads `/sys/class/power_supply` and writes
`ayeops_battery_capacity_percent{battery}`, `ayeops_battery_status{battery,status}` and
`ayeops_power_on_ac` (only when a Mains or USB supply exists) to a volume that node-exporter
reads. Its variables: `AYE_POWER_SUPPLY_DIR`, `AYE_TEXTFILE_DIR`, `AYE_BATTERY_INTERVAL`, and
`AYE_BATTERY_ONCE=1` to write once and exit.

The reboot collector mounts the host root read-only and writes
`ayeops_reboot_required{reason="flag"}`, 1 while `/run/reboot-required` exists (Debian and
Ubuntu put it there after an update that needs a restart), and
`ayeops_reboot_required{reason="kernel"}`, 1 while `/usr/lib/modules` (or `/lib/modules`) holds a
kernel newer than the running one, which is how Fedora, RHEL and Arch show it. Versions are
compared field by field, numbers as numbers. Its variables: `AYE_HOST_ROOT`,
`AYE_OSRELEASE_FILE`, `AYE_TEXTFILE_DIR`, `AYE_REBOOT_INTERVAL`, and `AYE_REBOOT_ONCE=1`.

Without `textfile_dir` the battery collector, the reboot collector, the script check runners and node-exporter share
the `node-textfile` named volume, which nothing outside compose can reach. With
`textfile_dir: /var/lib/ayeops/textfile` the same three mount that host directory instead, so a
host job, a cron or systemd unit, can write its own `*.prom` file there and node-exporter serves
it on the next scrape. Create the directory before `docker compose up`, world-readable, since
node-exporter runs as `nobody`; a host job writes its file to a temporary name in the same
directory and renames it, so a scrape never reads half a file.

node-exporter reads a second textfile directory, `<dir>/.aye-deploys` of the compose project
mounted read-only at `/deploys`, where every `aye deploy` leaves its
[deploy record](deploy.md#deploy-record): `ayeops_deploy_timestamp_seconds{at,baseline,build_time,by,changed,commit,removed,result}`,
one series per deploy, the last 20 of them, its value the time its `docker compose up` returned. The
`AyeOps / Hosts` dashboard draws each as an annotation, `Deploys`, titled with the commit and
tagged with the host and the result. A host deployed by other means serves an empty directory.

Alerts: `host-down` (no fresh `up{job="node"}` for three minutes, using MetricsQL `lag`, or the
exporter answering `up == 0`; judged per host with `max by (host)`. The rendered rule names every
host of the manifest that runs `node` and ships to the store Grafana reads, so it fires for a
host that never reported and keeps firing for as long as a host is away, on one series with the
labels `host`, `project` and `group`. Any other host with node series in the store, one that left
the manifest or ships here from another one, is judged by the expression in `module.yaml`, on
the series seen in the last day, and drops out a day after its last sample; while the host is
down it [holds back](#grafana) its other alerts; a host marked
[`volatile`](manifest.md#volatile-hosts-and-maintenance-windows) is left out), `host-gone`
(warning, rendered only when some host is volatile: no successful node scrape of a volatile host
for its `volatile` duration, a day by default, or ever, `for` 5m; the expression in `module.yaml`
is the shape for one day over every host, the rendered rule names the volatile hosts and their
durations and fires until the host reports or leaves the manifest), `disk-full` (> 80 % for
15m), `memory-low` (< 10 % available for
10m), `swap-out-sustained` (`rate(node_vmstat_pswpout[5m])` above 256 pages per second, about
1 MiB/s, for 10m), `battery-low` (< 20 % and not on AC), `reboot-pending` (info, a reboot has
waited for 7 days).

Dashboard `AyeOps / Hosts`, one host at a time, picked from the hosts that report
`node_uname_info`: state, uptime, cores, memory, clock sync, OS and kernel; CPU by mode, load
against cores, pressure (PSI) and hardware temperatures; memory, swap and OOM kills; filesystem
fill, free space now and in 7 days at the pace of the last day, disk throughput and busy time.
Rows that need another module appear only when that module runs on some host: network traffic
and errors with [network](#network), drives with [smart](#smart), the battery with `battery`, the
reboot flag with `reboot`, pending images with [image-updates](#image-updates), vulnerabilities
with [vulns](#vulns) and the days left of support with [eol](#eol). On a host that does not run
vulns or eol, the panels of its row say so instead of showing no data.

`memory-low` misses a host that keeps enough memory available by swapping out; a large host with
a database sized close to its RAM does exactly that, which is what `swap-out-sustained` catches.
Host network interfaces are the job of the [network](#network) module.

## containers

cAdvisor `v0.61.1` from `ghcr.io/google/cadvisor`, privileged, docker containers only.

| Setting | Default | Meaning |
|---|---|---|
| `housekeeping_interval` | `30s` | cAdvisor housekeeping interval |

Alerts: `container-restarting` (more than two starts in 15 minutes), `container-throttled` (a container
that used more than 80 % of its CPU limit on average over 30 minutes). It does not count throttled
CFS periods: a collector that sleeps and wakes for a short burst is throttled in most of the few
periods it runs at all while it uses a few percent of its limit, which only slows the burst.

## smart

[smartctl_exporter](https://github.com/prometheus-community/smartctl_exporter) `v0.15.0` from
`prometheuscommunity/smartctl-exporter`, privileged and as root, since SMART needs raw access to
the drives. It scans for drives itself and skips drives in standby (`--smartctl.powermode-check`
defaults to `standby`), so it does not spin up sleeping disks.

| Setting | Default | Meaning |
|---|---|---|
| `interval` | `60s` | how often smartctl runs |
| `devices` | `[]` | explicit devices such as `/dev/sda`; empty means scan |
| `ignore_temperature` | `[]` | `device` labels such as `nvme0` whose temperature sensor reads wrong; their temperature and critical warning series get `temperature_sensor="ignored"` and the temperature alerts skip them |

Alerts: `smart-failing` (the drive's own health verdict fails, critical; not for an NVMe
critical warning that carries only the temperature bit), `smart-sectors-growing`
(`Reallocated_Sector_Ct`, `Current_Pending_Sector` or `Offline_Uncorrectable` raw values, or NVMe
media errors, grew within a day), `nvme-wear` (`percentage_used` above 80 % for 1h),
`disk-temperature-high` (above 60 °C for 15m; one threshold for HDD and NVMe, between the HDD
comfort zone and the NVMe throttling point), `nvme-temperature-warning` (the drive's own
temperature warning, bit 1 of the NVMe critical warning, held for 1h; info).

USB enclosures often hide SMART behind their bridge chip; add them to `devices` once
`smartctl -d <type>` works for them, or accept that they are not watched.

SMART health, drive temperature, NVMe wear and power-on time fill the drives row of
`AyeOps / Hosts`. Its SMART health panel, which both `smart-failing` and
`nvme-temperature-warning` link to, reads «Passed», «Failing» or, for a drive whose health check
fails only on the NVMe temperature bit, «Temperature warning» in orange.

## gpu

[nvidia_gpu_exporter](https://github.com/utkuozdemir/nvidia_gpu_exporter) `2.2.0` from
`utkuozdemir/nvidia_gpu_exporter`, started with `--collect.backend=exec`. It runs `nvidia-smi`,
which the NVIDIA Container Toolkit injects into the container through a device reservation with
the `utility` capability; the host needs the NVIDIA driver and the toolkit
(`nvidia-ctk runtime configure --runtime=docker`). The healthcheck runs `nvidia-smi -L` in the
container, so it fails when the driver is out of reach.

| Setting | Default | Meaning |
|---|---|---|
| `vendor` | `nvidia` | the only vendor so far |

Why not `dcgm-exporter`: DCGM supports data-center GPUs; on GeForce cards most of its fields are
unsupported, and consumer GPUs are the common case in a small fleet. `nvidia-smi` answers the
same way on every card. Since `2.0.0` the exporter reads the driver library through NVML by
default, which also counts XID errors; the module passes `--collect.backend=exec` to stay on
`nvidia-smi`. With NVML an exporter that cannot load `libnvidia-ml.so.1` exits at startup,
so a host that lost its driver would show a restarting container instead of
`nvidia_smi_last_collect_success 0`, and the collection status metric would change from
`nvidia_smi_command_exit_code` to `nvidia_smi_nvml_return_code`. The other metrics keep their
names on both backends. XIDs are therefore not collected yet; `gpu-collect-failing` covers the
worst of them (XID 79 makes `nvidia-smi` fail).
AMD GPUs are planned; `aye discover` lists them as suggested, not enabled.

Alerts: `gpu-temperature-high` (above 85 °C for 10m), `gpu-memory-full` (above 95 % for 15m),
`gpu-collect-failing` (`nvidia_smi_last_collect_success == 0` for 5m, critical).

## network

A second node-exporter `v1.13.1`, `net-exporter`, with only the `netdev`, `netclass` and
`textfile` collectors, and a Wi-Fi collector (the same node-exporter image).

| Setting | Default | Meaning |
|---|---|---|
| `interfaces` | required | the interfaces to watch, e.g. `[enp3s0, wlan0]`; nothing else is collected or alerted on |
| `wifi` | `false` | run the Wi-Fi collector |
| `wifi_interval` | `30` | seconds between Wi-Fi readings |
| `wifi_port` | `19102` | the `127.0.0.1` port of the Wi-Fi collector's own node-exporter on the host |

The exporter stays on the compose network, so vmagent reaches it by name and its port binds to
`127.0.0.1`, but it reads the host's namespace: `--path.procfs=/host/proc/1` makes `netdev` read
`/proc/1/net/dev`, the counters of the host's init process and so of the host network namespace
(netlink, which would answer for the container, is switched off), and `--path.sysfs=/host/sys`
makes `netclass` read the host's `/sys/class/net`. A host that mounts `/proc` with `hidepid` hides
`/proc/1` and leaves the job without traffic counters.

The Wi-Fi collector runs node-exporter's `wifi` collector, which asks the kernel over nl80211.
nl80211 answers for the network namespace it is asked in, so the service runs with
`network_mode: host`; its node-exporter listens on `127.0.0.1:<wifi_port>` only and publishes no
port. Every `wifi_interval` seconds a shell loop in the same container reads it and writes an
allowlist of series into the textfile that `net-exporter` serves, so the series arrive with
`job="network"` and the declared-interface filter: `node_wifi_station_signal_dbm`, receive and
transmit bitrate, `node_wifi_station_info{ssid,bssid}`, `node_wifi_interface_frequency_hertz`,
connected seconds, beacon losses, retries and failed transmits, plus
`ayeops_wifi_signal_dbm{device}` for the alert. Kernels without wireless extensions have no
`/proc/net/wireless`, which an earlier version read; nl80211 works on every kernel with cfg80211.
The service runs as root because the shared textfile volume belongs to root; if its
node-exporter dies, the loop exits and the container restarts. Its variables:
`AYE_TEXTFILE_DIR`, `AYE_WIFI_INTERVAL`, `AYE_WIFI_PORT`, `AYE_WIFI_RETRIES` (unread
answers before it gives up, 10), and `AYE_WIFI_ONCE=1`.

Alerts: `interface-down` (`operstate` down, lowerlayerdown, dormant or notpresent for 5m),
`wifi-signal-weak` (below -75 dBm for 15m), `network-errors` (errors plus drops above 1 % of
packets for 15m), `link-speed-degraded` (a wired link negotiated less than its maximum of the last
7 days, e.g. 1 Gbit/s down to 100 Mbit/s, for 10m). The scrape job keeps only the declared
interfaces, so a stopped container's veth never pages. An interface that disappears completely
(an unplugged USB adapter) stops reporting instead of firing.

The traffic and errors of these interfaces fill the network row of `AyeOps / Hosts`, and their
carrier, speed, traffic and Wi-Fi signal the link row of `AyeOps / Internet`.

## disk-forecast

No container: one alert on node-exporter metrics, so it requires `node` on the same host.

Alerts: `disk-full-forecast` fires when a filesystem that is more than half full runs out within
7 days at the pace of the last day (`predict_linear(node_filesystem_avail_bytes[1d], 7 * 86400)`
below 0, for 1h). The half-full condition keeps young, empty volumes with a burst of writes quiet.

## probes

blackbox-exporter `v0.30.0` with an `http_2xx` module (IPv4, follows redirects), an `http_route`
module for the names of an [ingress](#ingress), which does not, and an RDAP exporter: a stdlib Python script on `python:3.13.18-alpine3.25` that picks the registry of each
domain from the IANA bootstrap file and reads the `expiration` event.

| Setting | Default | Meaning |
|---|---|---|
| `http` | `[]` | URLs probed for a 2xx answer, or on an ingress name for the [answer of the route](#probes-of-ingress-routes); HTTPS URLs also report certificate expiry |
| `internet` | `false` | ping `internet_targets` and ask `dns_servers` from this host |
| `internet_targets` | `[1.1.1.1, 8.8.8.8]` | addresses pinged for the `internet` layer |
| `dns_servers` | `[1.1.1.1, 8.8.8.8]` | resolvers asked for `dns_query` for the `dns` layer |
| `dns_query` | `example.com` | the name asked for, an A record |
| `gateway` | none | the router's IPv4 address, pinged for the `gateway` layer; `aye discover` suggests it from the default route |
| `internet_interval` | `15s` | scrape interval of the ping and DNS probes, `1s` to `2m` (rule `scrape-interval`) |
| `links` | `[]` | hosts whose `address` this host pings over the private network, by name, or `true` for every other host with an `address` that is not `volatile`; see [links](#links-between-hosts) |
| `domains` | `[]` | domains whose expiry is looked up over RDAP |
| `rdap_bootstrap_url` | IANA `dns.json` | bootstrap file |
| `rdap_refresh_seconds` | `21600` | how often RDAP is asked |

RDAP exporter metrics: `ayeops_domain_expiry_days{domain}`,
`ayeops_domain_expiry_timestamp_seconds{domain}` and `ayeops_domain_rdap_success{domain}`; a
failed lookup is reported as `0`, not dropped. Its variables: `AYE_RDAP_DOMAINS`,
`AYE_RDAP_BOOTSTRAP_URL`, `AYE_RDAP_REFRESH_SECONDS`, `AYE_RDAP_PORT`.
`ayeops_rdap_poll_timestamp_seconds` is when the last complete poll began; when it is older than
`ayeops_rdap_poll_max_age_seconds` (three intervals and ten minutes), `/health` answers 503 and
[`rdap-exporter-stale`](runbooks/rdap-exporter-stale.md) fires, because the other numbers are frozen.

Alerts: `probe-failing` (5m), [`route-backend-down`](runbooks/route-backend-down.md) (warning,
5m), `tls-expiring` (< 14 days), `domain-expiring-60d` (info),
`domain-expiring-30d` (warning), `domain-expiring-7d` (critical), `domain-expiry-unknown` (RDAP
silent for a day), `rdap-exporter-stale` (10m), [`link-down`](runbooks/link-down.md) (critical, with `links`). Dashboard:
`AyeOps / Probes`.

### Probes of ingress routes

A URL of `http` whose host name is a route of an ingress in the manifest, `auth.<domain>`
included, is probed without following redirects, and 200, 204, 301, 302, 303, 307, 308 and 401
count as an answer. A route behind [auth](#auth) answers a visitor without a session with a
redirect to the identity provider; following it would report the provider's status and
certificate as those of the route. `probe_success` therefore says that Traefik and the sign-in
answer, and `probe_ssl_earliest_cert_expiry` is the certificate Traefik serves.

Two redirects come from Traefik before the service is asked: the one to the sign-in, and the one
from the root of a `victoriametrics` route to `/vmui/`, which a route without the sign-in has
too. So on a host with `ingress` and a blackbox-exporter the job `blackbox-route` also opens a
TCP connection to the `<service>:<port>` of every route behind the sign-in and of every
`victoriametrics` route (labels `route` and `instance`), and `route-backend-down` fires when one
accepts none for 5 minutes.

Routes in `auth.open`, routes to Grafana and the routes of an ingress without `auth` answer their
URL themselves, except for that root, so probe that URL. Its first answer counts, and a redirect
or a 401 of the service is one: when the root redirects, probe the page it leads to, such as
`https://grafana.<domain>/login`, or a health path that answers 200. The rule `ingress-probe`
wants one `https://` URL of a route on the host of the ingress, and any path of it will do: the
certificate is the same. It refuses an `http://` URL of an ingress name, because Traefik answers
it with the redirect to HTTPS whatever the service does.

### Probes of the internet connection

The internet probes run on the host whose connection they describe, usually one at home or in an
office, so enable `probes` there with `internet: true`. blackbox-exporter pings without raw
sockets: the container gets `net.ipv4.ping_group_range` for every group. The jobs are
`blackbox-icmp` (label `layer`: `gateway` or `internet`) and `blackbox-dns` (`layer: dns`), so a
break shows where it is: the router, the provider, or name resolution. Dashboard
`AyeOps / Internet`, per host: what answers now, minutes offline and outages in 24 hours, ping
and lost pings, DNS answer time, minutes offline per day, and with [network](#network) the
carrier, Wi-Fi signal, link speed and traffic of the declared interfaces. Outages and minutes
offline are counted at 15-second steps.

There is no internet-down alert on purpose: while the link is down the host cannot ship the
failing probes to the central host, so an alert there would fire late, after the link is back.
vmagent keeps the samples in its queue and sends them on reconnection, so the dashboard shows
the outage afterwards.

### Links between hosts

Hosts reach each other over a private network, a WireGuard tunnel, Tailscale or any VPN, at the
`address` the manifest gives them. AyeOps does not run that network and does not care which one
it is: `links` pings the addresses, so it sees what the fleet depends on, whatever carries it.
When a tunnel or a whole site drops, the central host stops receiving the metrics of every host
there and each of them fires `host-down`; with `links` that wave is one alert per zone:

```yaml
hosts:
  central:
    arch: arm64
    address: 10.8.0.1
    modules: {metrics: {role: server}, node: {}, probes: {links: true}}
  shop-1:
    arch: amd64
    zone: shop
    address: 10.8.0.11
    modules: {metrics: {role: agent, remote_write: {host: central}}, node: {}}
  shop-2:
    arch: amd64
    zone: shop
    address: 10.8.0.12
    modules: {metrics: {role: agent, remote_write: {host: central}}, node: {}}
```

The job `blackbox-link` pings each peer through the blackbox module `link` (ICMP, IPv4, falling
back to IPv6 for an IPv6 address, 5 s timeout) at the host's scrape interval, without raw
sockets, as the internet probes do. Its series carry `peer` (the host pinged) and `zone` (the
peer's `zone`, else the peer's name, so a host without a zone is a zone of its own); `host` is
the prober, as on every series. `link-down` (critical, 3 minutes) is
`max by (host, project, group, zone) (probe_success{job="blackbox-link"}) == bool 0`: no probed
host of the zone answers. While that holds, `host-down` of the zone's probed hosts is held back
(see [grafana](#grafana)), so the alert that pages is the one that names the zone. A probed host
whose zone still answers, or that answers ping itself, keeps its `host-down`: the link is up and
the host stopped reporting. A peer in an open `maintenance` window drops out of `link-down`, so
a site rebooted in its window does not page; a `volatile` host is not probed at all (`true`
skips it, a list naming one fails rule `probe-links`), since it is expected to disappear.

Ping from the host that runs the metrics server, usually the central one: its probe results do
not cross the link they test. From another host the results of a broken link queue in its
vmagent and arrive after the link is back, too late for the alert. Probing every host of a zone
(`true`) folds the whole wave; a list may name one host per site, and then only that host's
`host-down` is held. The peers must answer ICMP echo on their private address; a peer that
filters it fires `link-down` while everything works. Dashboard `AyeOps / Probes`: reachability
and round-trip time of every link.

## checks

The runners of the [checks](checks.md) declared under `services.<name>.checks`: HTTP, TCP,
SMTP and DNS through blackbox-exporter, scripts in a sandboxed runner, read-only SQL queries
against a Postgres datasource. An [`smtp`](checks.md#smtp) check greets a mail server, with
`STARTTLS` on 25 and 587 or TLS from the first byte on 465, instead of only opening its port. Requires `metrics` on the same host; script and SQL checks also need
`node`, whose textfile directory serves their results.

| Setting | Default | Meaning |
|---|---|---|
| `dns_server` | `1.1.1.1` | resolver of `dns` checks without `server` |
| `expose` | `[]` | `9116` publishes the check blackbox on `public_bind` |

It renders only what the checks of its host need: `check-blackbox`, `check-scripts`,
`check-scripts-net` and `check-sql`. Every check gets its own alert; the module adds
`target-down` for the blackbox,
[`check-tls-expiring`](runbooks/check-tls-expiring.md) when the certificate an `https` or TLS
`smtp` check sees expires in less than 14 days, and
[`check-runner-stale`](runbooks/check-runner-stale.md) when a runner has not written results
for 5 minutes. Fields, sandboxes and metrics of each check type:
[the checks module](checks.md#the-checks-module).

## hygiene

A nightly prune of what docker leaves behind, with numbers. One small container
(`python:3.13.18-alpine3.25`, the image the script check runners already pull) talks to the
docker socket through the Engine API, without a network, read-only, all capabilities dropped,
and at `schedule` host time (it mounts `/etc/localtime`) runs, in this order. The API rather
than the `docker` CLI because the API answers with exact byte counts and the CLI prints rounded
decimal units (`9.431GB`), and because it lets the runner pick the build-prune parameter the
daemon understands:

| Step | Engine API | Same as |
|---|---|---|
| stopped containers | `POST /containers/prune` with `until=containers_until` | `docker container prune --filter until=24h` |
| unused images | `POST /images/prune` with `dangling=false`, `until=images_until` | `docker image prune -a --filter until=168h` |
| build cache | `POST /build/prune` with `all`, `max-used-space=build_cache_keep` | `docker buildx prune --all --max-used-space 10gb` |
| anonymous volumes | `POST /volumes/prune`, only with `volumes: true` and on Docker Engine 23 or newer | `docker volume prune` |

| Setting | Default | Meaning |
|---|---|---|
| `schedule` | `03:30` | daily run, `HH:MM` host time |
| `images_until` | `168h` | an unused image must have been created this long ago to go |
| `containers_until` | `24h` | a stopped container must have been created this long ago to go |
| `build_cache_keep` | `10g` | build cache BuildKit may keep, least recently used goes first |
| `volumes` | `false` | also prune anonymous volumes no container uses; needs Docker Engine 23 (API 1.42) |
| `dry_run` | `false` | prune nothing, write what a run would free |
| `disk_path` | `/var/lib/docker` | directory whose filesystem `disk_used_percent` describes |
| `journal_dir` | `/var/log/journal` | journal directory to measure, `null` to skip |

What it never touches: an image any container uses, running or stopped, is not unused, so
`image prune -a` keeps it; a running or paused container is not stopped. The `until` of images
is the image's creation time, not when it was pulled: a release built a month ago and pulled
yesterday is old, and goes as soon as no container uses it. That is the rollback window to
think about. A stopped container created more than a day ago goes, and with it its local logs;
`docker compose up` recreates it, and the [logs](#logs) module has already shipped what it said.

Build cache: `build_cache_keep` is BuildKit's `max-used-space` (docker 28 renamed
`--keep-storage`; against an API older than 1.48 the runner sends `keep-storage`). On a host
with a CI runner that bounds its own cache after each job, set `build_cache_keep` to the same
size, so the nightly prune removes nothing the jobs would keep and their next build stays warm.

Volumes stay off by default. A volume prune is data loss by design: an anonymous volume is the
only copy of whatever a container wrote to a `VOLUME` path it never named, a database image's
data directory for one. The volumes of the stopped containers the same run prunes go with them,
and a dry run counts them. Turn it on for hosts where every volume that matters is named.

A volume prune spares named volumes only from Docker Engine 23 (API 1.42); an older engine, such
as the 20.10 of Debian 12's `docker.io`, deletes every volume without a container. There the
runner refuses the volume step: it prunes the rest, sets `ayeops_hygiene_volume_prune_refused 1`,
logs `volumes not pruned` with the API version and counts the run as failed, a dry run included,
so `hygiene-stale` fires until the engine is upgraded or `volumes` is off.
[`aye doctor`](deploy.md#doctor) warns of an engine older than 23.

Run it now, or try a dry run, with
`docker compose exec -e AYE_HYGIENE_ONCE=1 hygiene python -I /app/hygiene_runner.py` (add
`-e AYE_HYGIENE_DRY_RUN=1` for the estimate). Each run logs one JSON line.

Metrics, in `ayeops_hygiene.prom` in the [node](#node) textfile directory:

| Metric | Meaning |
|---|---|
| `ayeops_hygiene_last_success_timestamp_seconds` | last run that finished without an error; a fresh runner starts the clock at its first start |
| `ayeops_hygiene_last_run_timestamp_seconds`, `_last_run_success`, `_run_duration_seconds` | the last run, good or not |
| `ayeops_hygiene_reclaimed_bytes{kind}`, `ayeops_hygiene_removed{kind}` | what the last run freed, per `containers`, `images`, `build_cache`, `volumes` |
| `ayeops_hygiene_reclaimable_bytes{kind}`, `ayeops_hygiene_removable{kind}` | the same, estimated, when `dry_run` is on (`ayeops_hygiene_dry_run 1`) |
| `ayeops_hygiene_images{phase}`, `ayeops_hygiene_build_cache_bytes{phase}`, `ayeops_hygiene_disk_used_percent{phase}` | `before` and `after` the run |
| `ayeops_hygiene_volume_prune_refused` | 1 when `volumes: true` was not carried out because the engine would delete named volumes too |
| `ayeops_hygiene_build_cache_keep_bytes` | `build_cache_keep` in bytes |
| `ayeops_hygiene_journal_bytes` | allocated size of the journal directory |

The image estimate subtracts each image's shared size from its size, the way
`docker system df` does, but never below zero per image: with the containerd image store a
shared size above the size is common, and the two figures part ways (13.5 GB against
`docker system df`'s 9.4 GB on one host). Neither is what a prune frees; a real run reports that
in `reclaimed_bytes`.
`build_cache_bytes` leaves out records shared with images, which no prune can free; it equals
the reclaimable column of `docker system df` when no build is running.

Alerts: `hygiene-stale` (no successful run for two days), `build-cache-oversized` (build cache
still above twice `build_cache_keep` after a run), `disk-critical` (a filesystem above 90 % for
5m, critical; the 80 % warning is [node](#node)'s `disk-full`, the trend is
[disk-forecast](#disk-forecast)).

### Journald

The journal is the host's, not a container's, so AyeOps does not prune it; it only measures it.
journald keeps up to 10 % of the filesystem, at most 4 GB, by default. A fixed bound, in
`/etc/systemd/journald.conf.d/size.conf`:

```ini
[Journal]
SystemMaxUse=1G
```

then `systemctl restart systemd-journald`, and `journalctl --vacuum-size=1G` to apply it to what
is already there. `ayeops_hygiene_journal_bytes` shows the effect after the next run.

## reconciler

The first layer of the [incident path](autopilot.md): a declared container that is not running
and that Docker will not bring back by itself is started again, without a model, a confirmation
or a person. A host rebooted at night and one container did not come up; a one-shot worker
without a restart policy crashed. Nobody should be woken for that.

### What Docker already does, and what is left

Most of the job is Docker's own, and the module leans on it instead of redoing it:

| Case | Who handles it |
|---|---|
| a container of the rendered project exits, crashes or is OOM-killed | Docker: the renderer sets `restart: unless-stopped` on every service |
| the host reboots | Docker: on start the daemon starts every `always` and `unless-stopped` container that nobody stopped |
| a person runs `docker stop` or `docker compose stop` | Docker remembers the manual stop and leaves an `unless-stopped` container down, through reboots too |
| the start after a reboot or a restart fails: a port on an address that comes up later (a VPN `public_bind`), a bind mount on a disk not mounted yet, a dependency network not there | **reconciler**: the daemon tries once, logs it and leaves the container `exited` with `State.Error` set |
| a declared compose service without a restart policy (compose's default is `no`) crashes, or stays down after a reboot | **reconciler** |
| an `on-failure:N` service used up its retries | **reconciler** |
| a container keeps failing | **reconciler**: a back-off and an alert instead of a loop |

[docker-autoheal](https://github.com/willfarrell/docker-autoheal) (MIT) was considered: it
restarts containers whose healthcheck reports `unhealthy`, which is not this case (a container
that is not running has no health), it restarts without a back-off or a journal, and it sees
commits a few times a year. Restarting an unhealthy container is a diagnosis, the
[hypotheses](autopilot.md#hypotheses) of a later layer, so it is not reused here.

So the code that is ours is what neither covers: the desired state from the manifest, the
decision which down container is fair game, the back-off, the journal and the metrics.

### Desired state

The render, not the running containers, says what should run. `aye render` passes the agent
`AYE_RECONCILER_PROJECTS`, a JSON object of compose project name to service names: the host's
own project (`<project>-<host>`, every rendered service) and every `compose` file the manifest
declares for the host, named as compose names it (the entry's `name`, else the file's `name:`,
else the lowercased folder). From a declared file it leaves out what compose itself would not
keep running: `restart: "no"`, a service behind `profiles`, `replicas: 0` or `scale: 0`.
`exclude` drops more, as `<service>` or `<project>/<service>`. The agent matches containers by
the compose labels `com.docker.compose.project` and `com.docker.compose.service` and ignores
one-off `docker compose run` containers and every project the render did not name.

### Deliberate stops

Docker records a manual stop but does not show it in the API, so the agent reads the decision
from what Docker shows, conservatively:

| Container | Verdict |
|---|---|
| `running`, `restarting`, `paused`, `removing` | up, nothing to do |
| `exited` or `created` with `State.Error` (a failed start) | **start**, whatever the restart policy |
| restart policy `always` or `unless-stopped`, no error | left alone: Docker restarts these itself unless a person stopped them |
| policy `no` or `on-failure`, OOM-killed or an exit code other than 0, 137, 143 | **start**: it crashed and nothing else will start it |
| policy `no` or `on-failure`, exit code 0, 137 (SIGKILL after the stop timeout) or 143 (SIGTERM) | left alone: a clean exit or a stop, unless it was running when the reconciler last looked before the host rebooted, then **start** |
| `dead`, or no container at all | counted in `missing`, not touched: only a recreate helps, see below |

The reboot rule is what makes a container without a restart policy come back after a reboot
without overriding a stop: the agent keeps the set of containers it saw running, keyed to the
kernel's boot id (`/proc/sys/kernel/random/boot_id`), in its volume. After a new boot only the
containers of that set are started, and a container leaves the set as soon as it is seen
running again, so a stop later in the same boot is respected. An app that exits with another
code on SIGTERM looks like a crash when stopped; give it `restart: "no"` in its compose file or
put it in `exclude`. The first pass waits one `interval` after the agent starts, so after a
boot the daemon has started its own containers first.

### The action, and why not `docker compose up -d`

The agent calls the Engine API, `POST /containers/<id>/start`, for each container to start, in
the order of the `com.docker.compose.depends_on` label, and waits up to `timeout` for a
`service_healthy` or `service_started` dependency first, as compose does. A dependency that is
itself stopped on purpose is not waited for: the attempt fails at once with that reason. Then it
waits, again within `timeout`, until the started containers run and their healthcheck left
`starting`. The attempt succeeds when every started container runs and is not `unhealthy`.

`start` runs the container exactly as the last deploy created it. `docker compose up -d` from
inside a container would need every project's directory mounted at its host path, its `.env`
and the environment the operator deployed with; any difference recreates containers with
another configuration, which is a deploy, not a repair. It would also need the compose CLI next
to Python in one image. So the agent does not recreate: a container that is gone or `dead`
counts in `ayeops_reconciler_missing`, the alerts of the service notice it is down, and
`aye deploy` (or `docker compose up -d` in the project) brings it back. The
[hygiene](#hygiene) module prunes stopped containers after `containers_until`, so a container
the reconciler left alone for a day may end up missing.

### Back-off and journal

A project the agent started `attempts` times (default 3) within `window` (default 1 hour) is
given up on: nothing more is started there, `ayeops_reconciler_given_up` goes to 1 and
`reconciler-gave-up` fires. It stays given up, also across restarts of the agent, until a pass
finds nothing to start in the project (a person started it, or removed it), which logs a
`recovered` line.

Every attempt is one JSON line on stdout, shipped by the [logs](#logs) module like any other
container log:

```json
{"event": "attempt", "project": "acme-apps", "attempt": 1, "of": 3, "reasons": {"acme-apps-web-1": "start-failed"}, "before": [...], "started": ["acme-apps-web-1"], "errors": [], "after": [...], "success": true, "seconds": 4.2}
```

`before` and `after` list each container of the project with its status, exit code, error and
health. The other events are `gave-up`, `recovered`, `would-start` (with `dry_run`, once per
change of the plan) and `error` (the socket did not answer).

### Drift: what runs but is not declared

The other side of the desired state is a container that runs on the host although the manifest
does not declare it: a `docker run` by hand that nobody removed, a project started with
`docker compose up` from a folder the manifest does not list, a leftover after a service moved
to another host. [`aye portal --discovered`](#portal) shows those once, when someone passes a
report of `aye discover`; the reconciler measures them on every pass, read-only.

`aye render` passes the agent `AYE_RECONCILER_DECLARED` too, a JSON list of the compose projects
the host declares: its own project and every `compose` entry, named as above. Unlike
`AYE_RECONCILER_PROJECTS` it keeps a project whose services are all in `exclude` or not kept
running, because such a project is still declared. Each pass lists the running containers
(`GET /containers/json`, no `all`, so stopped ones do not count: the [hygiene](#hygiene) module
prunes those) and counts a container as undeclared when its `com.docker.compose.project` label
names none of the declared projects, or when it has no such label at all. The check is per
project: a container of a declared project counts as declared whatever its service, one-off
`docker compose run` containers included. Names that match a pattern in `ignore` are left out,
as shell globs (`*`, `?`, `[...]`) matched case-sensitively against the container name, for
containers that are meant to stay outside the manifest: a CI runner's job containers, a BuildKit
builder (`buildx_buildkit_*`).

The names go into a series each, with the image and the compose project, so a panel can say
which; to keep a host full of job containers from flooding the metrics store, at most 50 are
listed (the first by name), and the rest only counted. `host-drift` fires when a host has run
an undeclared container for an hour, as a warning: it pages nobody, at night or by day. Its
[runbook](runbooks/host-drift.md) walks through removing, declaring or ignoring what was found.

### Settings

| Setting | Default | Meaning |
|---|---|---|
| `interval` | `30s` | time between passes |
| `attempts` | `3` | starts of one project within `window` before it is given up on |
| `window` | `1h` | the back-off window |
| `timeout` | `2m` | the longest one attempt waits for dependencies and for the started containers |
| `exclude` | `[]` | services never touched, `<service>` or `<project>/<service>` |
| `ignore` | `[]` | container names never counted as undeclared, shell globs such as `buildx_buildkit_*` |
| `dry_run` | `false` | start nothing, log what would be started |

One small container (`python:3.13.18-alpine3.25`, the image [hygiene](#hygiene) already pulls)
without a network, read-only, all capabilities dropped, 32 MB. It needs the [node](#node)
module for its textfile and keeps its state in the volume `reconciler-data`. Run one pass now
with `docker compose exec -e AYE_RECONCILER_ONCE=1 reconciler python -I /app/reconciler.py`.

**It mounts the Docker socket read-write**, because starting a container is a write; a
read-only mount would not stop it anyway, since `:ro` protects the socket file, not the API
behind it. Whoever can write to the socket is root on the host. The agent only lists and
inspects containers and calls `start` (and `restart` for the [executor](#executor-for-the-autopilot));
it never creates, removes, pulls or executes anything, and it has no network to receive orders
from. A socket proxy was considered and rejected: the
one the [vulns](#vulns) module uses (Tecnativa's) lets a `POST` through only
with `POST=1`, and listing containers needs `CONTAINERS=1`, which together allow
`POST /containers/create` too, so it would add a container without taking a privilege away.

### Executor for the autopilot

With the [autopilot](#act-mode) in `mode: act` on the same host, the render opens a narrow
executor in this agent, so the autopilot needs no Docker socket of its own. A thread listens on
the Unix socket `/executor/executor.sock` in the volume `autopilot-executor`, which only the
autopilot mounts besides, read-only. Each request is one JSON line with a body and its
HMAC-SHA256 signature under `AYE_AUTOPILOT_EXECUTOR_SECRET` (the executor does not start with
a secret shorter than 32 characters; `aye secrets` generates 64), and the executor refuses,
with the reason in its answer and in its log line (`action-refused`):

| Reason | When |
|---|---|
| `bad-request`, `bad-signature` | not a signed request with every field |
| `stale`, `replay` | its time is more than 60 seconds off, or its id was seen before |
| `unknown-action` | not in `AYE_RECONCILER_ACTIONS`; only `restart-container` exists |
| `undeclared`, `not-a-target` | the service is not declared in the project it names, or not one of the targets: the manifest's services on this host, never the kit's modules |
| `rate-limit-hour`, `rate-limit-day` | the autopilot's `actions_per_hour` or `actions_per_day` for that service are used up |

Otherwise it restarts the service's containers (`POST /containers/{id}/restart`, 10 seconds to
stop), waits up to 60 seconds for them to run, and answers with the state before and after;
each action is an `action` log line. The ids it has seen and the times of its actions are kept
in `executor.json` in `reconciler-data`, so a restart of the reconciler resets no limit. The
design and the trust model are in
[the autopilot doc](autopilot.md#level-2-first-slice-restart-a-container).

### What it measures

In `ayeops_reconciler.prom` in the [node](#node) textfile directory, per declared compose
project in the label `compose_project` (`project` is the manifest project that vmagent sets on
every series):

| Metric | Meaning |
|---|---|
| `ayeops_reconciler_last_run_timestamp_seconds` | the last pass that could read Docker |
| `ayeops_reconciler_attempts_total`, `_successes_total`, `_failures_total` | attempts and their outcome since the volume was created |
| `ayeops_reconciler_given_up` | 1 while the project is given up on |
| `ayeops_reconciler_missing` | declared services without a container, plus `dead` containers |
| `ayeops_reconciler_stopped` | containers left alone as deliberately stopped |
| `ayeops_reconciler_projects`, `ayeops_reconciler_dry_run` | projects declared, and whether `dry_run` is on |
| `ayeops_undeclared_containers` | running containers of no declared project, not ignored, all of them |
| `ayeops_undeclared_container_info` | 1 per undeclared container, labels `name`, `image` and `compose_project` (empty for a container without compose labels); at most 50 per host |
| `ayeops_undeclared_containers_overflow` | undeclared containers beyond the 50 listed |

Alerts: `reconciler-gave-up` (a project given up on, warning; the alerts of the service itself
decide whether someone is paged), `reconciler-stale` (no finished pass for 5 minutes) and
`host-drift` (undeclared containers for an hour, warning). With `grafana`, `AyeOps / Health`
lists the undeclared containers of every host in the panel "Containers the manifest does not
declare".

## image-updates

Renovate opens pull requests for images whose version is written in git. A tag that floats,
`latest`, a bare major such as `postgres:18` or `redis:7`, or no tag at all, changes under the
same name whenever the publisher rebuilds it, usually for a security fix, and nothing in git moves:
the container keeps the image it was created from. This module finds those containers.

Three containers, none with a published port:

- `image-updates-proxy` (`python:3.13.18-alpine3.25`, read-only, no network) mounts the docker
  socket and answers exactly `GET /containers/json`, `GET /images/sha256:<id>/json` and
  `GET /_ping`; any other path gets `403` and any other method `501`, so it never hands out a
  container's environment, logs or files. It listens on a unix socket, mode `600`, in the volume
  `image-updates-socket` that only the agent shares: no port exists for a process on the host or
  another container to reach.
- `image-updates-agent` (`python:3.13.18-alpine3.25`, read-only, no internet: its network is
  internal) lists the running containers every `interval` seconds, keeps those whose image floats,
  writes them for Diun to `/data/images.json` with the platform each one runs, receives Diun's
  webhook with the digest each tag points to now and Diun's run reports, and writes the textfile.
- `diun` (`crazymax/diun` `4.34.0`) reads that list at `schedule` in `timezone`, and once at start,
  asks each registry for the current digest of every tag with HEAD requests (`compareDigest`) and
  reports new and changed digests and each finished run to the agent. It has no docker access.

Which containers are watched:

| Image reference | Watched |
|---|---|
| tag with a full version, `13.2.9`, `v0.61.1`, `3.13.18-alpine3.25` | no, Renovate's |
| any `@sha256:` digest | no |
| `latest`, no tag, a bare major or major.minor (`18`, `18-alpine`, `3.13`), a word (`stable`) | yes |
| an image that only exists locally (no repo digest, a local build) | no, counted as `local` |
| label `io.ayeops.image-updates=true` / `=false` | always / never |

Two numbers are not a full version on purpose: official images rebuild `postgres:18.7-alpine3.24`
or `python:3.13` under the same tag when their base image gets a security fix, and Renovate only
proposes the next version, never the rebuild.

A container counts as `pending` when the digest Diun last reported for its tag is not among the
repo digests of the image it runs, `current` when it is, and `unknown` until Diun has reported the
tag once (right after the first start, or a private image without credentials).

| Setting | Default | Meaning |
|---|---|---|
| `schedule` | `04:15` | daily Diun run, `HH:MM` in `timezone` (Diun adds up to 5 minutes of jitter) |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | time zone of `schedule` |
| `interval` | `60` | seconds between two reads of the running containers, 10 to 3600 |
| `ghcr_username` | `null` | GitHub user for private `ghcr.io` images; the token goes in `AYE_IMAGE_UPDATES_GHCR_TOKEN` (`read:packages`) |

Docker Hub limits anonymous pulls per IP, shared with every `docker pull` from the same address.
Diun's digest check is a HEAD request, which Docker Hub does not count, and one run a day over a
few dozen tags stays far below any limit; keep the schedule daily on a host behind a shared NAT.
Without `ghcr_username` a private `ghcr.io` image stays `unknown` and Diun logs `unauthorized` for
it; nothing fires.

Metrics, in `ayeops_image_updates.prom` in the [node](#node) textfile directory:

| Metric | Meaning |
|---|---|
| `ayeops_image_update_available{container,image,tag}` | 1 when the tag points to a newer image than the container runs, 0 when it runs the current one; absent while `unknown` |
| `ayeops_image_updates_containers{state}` | running containers by `current`, `pending`, `unknown`, `pinned`, `local`, `skipped` |
| `ayeops_image_updates_last_scan_timestamp_seconds` | last read of the running containers |
| `ayeops_image_updates_last_check_started_timestamp_seconds`, `_success_`, `_failed_` | start, finish and failure of the last Diun run |
| `ayeops_image_updates_tags{result}` | tags of the last Diun run by `new`, `update`, `unchange`, `skip`, `error` |
| `ayeops_image_updates_notifications_total` | digests Diun has reported since the state volume was created |

The Images row of `AyeOps / Hosts` lists the pending containers and the counts per state.

Alerts: `image-update-available` (a pending container on the host for 12h, one alert per host),
`image-updates-scan-stale` (no read of the containers for 15 minutes), `image-updates-check-stale`
(no finished Diun run for 2 days).

## updates

New versions of what the project runs and builds with, as pull requests, from a Renovate CLI
that runs on your own host: no hosted app, no GitHub App, only a token. Two containers share a
volume:

- `updates` is the pinned `ghcr.io/renovatebot/renovate` image (amd64 and arm64) running
  `updates_loop.sh`. It waits for a request file, runs `renovate` over `repositories` under a
  `timeout_minutes` limit, then writes the start, end and exit code next to Renovate's JSON
  report (`reportType: file`). Clones and the tools Renovate installs on demand (`uv` for
  `uv.lock`, for example) live in the `updates-cache` volume, so the next run starts warm.
- `updates-agent` (`python:3.13.18-alpine3.25`, no network, read-only) asks for a run at
  `schedule` in `timezone`, and for one right away on a host that has never run, and turns
  every finished run into textfile metrics.

What a run does is up to each repository's own `renovate.json`: managers, grouping,
`minimumReleaseAge`, schedule, automerge. A `minimumReleaseAge` over container images needs two
exceptions, or updates stay out without a pull request or an alert: GHCR and Quay give no push
date, nor does Docker Hub past the newest 1000 tags of an image, and an update without one waits
for ever unless `minimumReleaseAgeBehaviour` is `timestamp-optional`; Docker Hub dates a tag by
its last push, so the wait of an official image (`postgres`, `python`) starts again with every
rebuild. AyeOps' own `renovate.json` has both. A repository without one gets Renovate's onboarding
pull request first, which since Renovate 45 proposes a config that extends `config:recommended`.
The schedule in a repository's config is read in its `timezone`; set the
module's `schedule` inside that window, or the daily run only refreshes the metrics and the
dependency dashboard issue.

| Setting | Default | Meaning |
|---|---|---|
| `repositories` | required | `owner/name` of every repository to check |
| `platform` | `github` | `github`, `gitlab`, `gitea`, `forgejo` or `bitbucket` |
| `endpoint` | `null` | API URL of a self-hosted forge, for example `https://git.example/api/v1` |
| `schedule` | `06:00` | daily run, `HH:MM` in `timezone` |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | time zone of `schedule` |
| `timeout_minutes` | `120` | a run that takes longer is stopped and counts as failed |
| `dry_run` | `null` | `extract`, `lookup` or `full`: look, open nothing |
| `git_author` | `null` | `Name <address>` Renovate commits as, e.g. `Acme Bot <123+acme-bot@users.noreply.github.com>` |
| `platform_commit` | `enabled` | GitHub only: `enabled` commits through the API, `auto` does so only with the token of a GitHub App, which cannot run this module, so with the token of a bot user it pushes with git like `disabled` |
| `allowed_commands` | `[]` | Renovate's `allowedCommands`: regular expressions, each anchored with `^` and `$`, of the `postUpgradeTasks` commands a repository may run; empty runs none |

On GitHub the commits go through the API (`platformCommit`), so GitHub signs them and shows them
as Verified, made by the account that owns the token. Set `git_author` to that account too, with
its noreply address (`<id>+<login>@users.noreply.github.com`; the id is in
`https://api.github.com/users/<login>`): without it Renovate keeps its default
`renovate@whitesourcesoftware.com`, which on github.com belongs to a user of Mend, and warns
about it on every run.

The token goes in `AYE_UPDATES_TOKEN`. On GitHub a fine-grained token limited to the listed
repositories needs Contents, Pull requests, Issues (the dependency dashboard), Commit statuses and
Workflows (to bump pinned actions) with read and write, and Metadata read; Dependabot alerts
read is optional. A fine-grained token covers the repositories of one owner only: repositories
of a user and of an organization together need a classic token with `repo` and `workflow`, or
one module per owner on different hosts. On Gitea, Forgejo and GitLab the token of
a bot user with write access to the repositories. On GitHub the bot user of an organization's
repository has to be a member of the organization: a fine-grained token does not reach the
repositories of an outside collaborator.

Memory is 1 GB: Renovate is a Node.js process that holds each repository's dependency tree and
the lookups, and on a lock file it runs the package manager beside it. A run that hits the
limit ends with exit code 137 and fails `updates-stale`; raise it with `resources`.

Run it now with
`docker compose exec updates-agent python -I /app/updates_agent.py` with
`-e AYE_UPDATES_ONCE=1`; the loop picks the request up within 15 seconds. Each finished run logs
one JSON line from `updates-agent`; Renovate itself logs JSON to the container log.

Metrics, in `ayeops_updates.prom` in the [node](#node) textfile directory:

| Metric | Meaning |
|---|---|
| `ayeops_updates_last_success_timestamp_seconds` | last run with exit code 0 in which every repository was reached without an error; a fresh agent starts the clock at its first start |
| `ayeops_updates_last_run_timestamp_seconds`, `_last_run_success`, `_last_run_exit_code`, `_run_duration_seconds` | the last run, good or not; exit code 124 is the timeout |
| `ayeops_updates_repository_ok{repository}` | 1 when the repository is in the report without an error-level problem |
| `ayeops_updates_open_prs{repository}` | open update pull requests |
| `ayeops_updates_pending_updates{repository,datasource}` | dependencies with a newer version that passed the repository's filters, per datasource (`docker`, `pypi`, `github-tags`, ...) |
| `ayeops_updates_oldest_pending_release_timestamp_seconds{repository}` | release time of the oldest version still waiting; absent when nothing waits |
| `ayeops_updates_dependencies{repository}` | dependencies Renovate tracks |
| `ayeops_updates_problems{repository,level}` | Renovate's own warnings and errors for the repository |

`updates-pending-old` counts from the release of the version, not from the pull request: with
a 14-day `minimumReleaseAge` the pull request is at most 16 days old when the alert fires.

### Post-upgrade commands

A repository can ask Renovate to run a command on its branch after the bump and before the
commit (`postUpgradeTasks`), for files that follow from the bumped ones: a generated file, a
committed render, a lock file of a tool Renovate has no manager for. Renovate runs none of them
unless the admin config lists the command in `allowedCommands`, which `allowed_commands` sets.
Each entry is a regular expression that must match the whole command, so the module refuses one
without `^` at the start and `$` at the end; write out the exact command with its dots escaped
rather than a prefix like `^uv run`. A `$` in a pattern is escaped for compose by the render.

Nor does Renovate run `./gradlew` or `./mvnw` of a repository on its own: it would only when the
admin config named them in `allowedUnsafeExecutions`, which the module does not set. An update of
the Gradle or Maven Wrapper therefore raises the version and leaves the scripts, the JAR and the
checksums of the wrapper as they are, and an update of a Gradle dependency leaves the lock files
and the verification metadata; regenerate them by hand on the branch.

An allowed command runs the repository's own code inside the `updates` container, as the
Renovate user, with the network, the clones of every repository in `repositories` and
`AYE_UPDATES_TOKEN` within reach (the environment Renovate hands the command is trimmed, but
the process runs as the same user as the loop that starts Renovate and can read the token in
the loop's environment through `/proc`).
Renovate's branches start from the default branch and it stops touching a branch someone else
pushed to, so whoever can merge into the default branch can make the next run do anything the
token allows, in every repository the token covers. So can the author of any package the command
installs or builds with: a lock file covers the packages, not the build backend of a project the
command builds, which resolves to its newest release on each run unless it is pinned. Allow only
commands of repositories whose default branch only trusted people can change and that install
locked wheels and build nothing (`uv sync --frozen --no-build`), keep the token limited to
`repositories`, and leave the module on a host away from production secrets. Give the token to a
bot user with write access and nothing more: the token of an administrator also passes every rule
that lets administrators through. The token of a GitHub App does not work here, because it expires
after an hour and the module does not renew it. Renovate runs the command with its argument list split like a shell
would but without a shell (`allowShellExecutorForPostUpgradeCommands` stays off), so pipes,
`&&` and `$VAR` do not work and cannot be smuggled in through a template.

The tools such a command needs are installed by Renovate on demand, through Containerbase in
the pinned image, when the repository names them in `postUpgradeTasks.installTools` (for
example `uv`, which then downloads the Python the project asks for), and the command shares
the container's memory limit with Renovate. AyeOps itself uses this: an image bump changes more of the committed
`examples/rendered` than the `image:` lines Renovate edits (the image lists of the `vulns` and
`eol` agents, the portal, the render index), so its `renovate.json` renders the example again on
every image branch and commits only `examples/rendered/**`. It takes two commands: the first
installs the wheels `uv.lock` names by hash, without the project and with source builds refused,
the second runs the checkout itself with them. The host that runs Renovate for it allows exactly
these two:

```yaml
updates:
  repositories: [AyeOps/ayeops]
  allowed_commands:
    - '^uv sync --frozen --no-dev --no-install-project --no-build$'
    - '^uv run --no-sync --directory src python -m ayeops render \.\./examples/acme\.yaml -o \.\./examples/rendered --build-time "2026-01-01 00:00 UTC" --commit example$'
```

Without it the pull request still comes, with the `image:` lines bumped and Renovate's
"Artifact update problem" comment naming the command it was not allowed to run; render the
example by hand on the branch then. A host that does not want to run repository code at all
can leave `allowed_commands` empty and let a workflow of the repository render and push to
the Renovate branch instead, which needs a token with contents write in the workflow, and on
GitHub a push made with the workflow's own `GITHUB_TOKEN` starts no new checks.

## vulns

Known vulnerabilities in the images the host runs, from [Trivy](https://trivy.dev) once a day.
`image-updates` and `updates` say that a newer image exists; this module says why it matters:
which running image carries a critical flaw that a newer package already fixes.

```yaml
hosts:
  edge:
    modules:
      node: {}
      vulns:
        schedule: "05:00"
        exclude: [ghcr.io/acme/legacy]
```

Three containers, none with a published port:

- `vulns-proxy` (`tecnativa/docker-socket-proxy` `v0.5.0`) mounts the docker socket read-only
  and answers only `GET` for image inspect and export (`IMAGES=1`, `PING=1`, `VERSION=1`; the
  container list, every other endpoint and every `POST` refused). It sits alone with Trivy on
  the internal network `vulns-docker`: no other container reaches it, but a process on the host
  can, by the address of the container, and may read the images of the host, not its containers.
- `vulns` (`aquasec/trivy` `0.77.0`, pinned by the digest of its multi-arch index since the
  tags of Trivy were pushed again with malicious images in March 2026, CVE-2026-33634; amd64
  and arm64, read-only) runs `vulns_loop.sh`: it waits
  for a request file, refreshes the vulnerability database once (`--download-db-only`), then
  scans each requested image with `--skip-db-update` under a `timeout_minutes` limit and writes
  one JSON report per image and its exit code. Trivy reads the image from the local docker
  images through the proxy (`TRIVY_IMAGE_SRC=docker,remote`), so it scans exactly what runs,
  private and locally built images included, without registry credentials; only an image that
  is not on the host is pulled from its registry. The database (`trivy-db`, and the Java
  database when an image has jar files) and the exported images while they are scanned live
  in the `vulns-cache` volume; count about 1 GB of disk for it, more while a large image is
  scanned.
- `vulns-agent` (`python:3.13.18-alpine3.25`, no network, read-only) asks for a run at
  `schedule` in `timezone`, at once on a host that has never run and whenever the list of
  images it was rendered with differs from the last run's, and turns each finished run into
  textfile metrics. It reads the database date from the cache volume, mounted read-only.

Which images: `aye render` writes into `AYE_VULNS_IMAGES` of `vulns-agent` every image of the
host's rendered project, the AyeOps modules and the host's `compose` files together, of every
service that is kept running (no `profiles`, no `replicas: 0`, no `restart: "no"`). An image
whose reference holds a `${VARIABLE}` is skipped: it is only known on the host. An `aye deploy`
that changes the list recreates `vulns-agent`, which then asks for a scan right away.

| Setting | Default | Meaning |
|---|---|---|
| `schedule` | `05:00` | daily run, `HH:MM` in `timezone` |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | time zone of `schedule` |
| `timeout_minutes` | `15` | limit of the database download and of each image scan, 1 to 120; a scan that takes longer counts as failed |
| `exclude` | `[]` | images not to scan: an exact reference (`nginx:1.29.2-alpine`) or a name for every tag (`ghcr.io/acme/legacy`) |

Trivy counts a finding per vulnerability and package: the same CVE in `libssl` and `libcrypto`
counts twice, as Trivy's own table does, and a finding is `fixed="true"` when the advisory
names a `FixedVersion`. Only the `vuln` scanner runs; secrets, misconfigurations and licenses
are not scanned. Memory is 1 GB for Trivy, which holds the database and the package list of one
image at a time; raise it with `resources` for very large images. The database is published
about every 6 hours on `mirror.gcr.io` and `ghcr.io`; one download a day stays far below their
limits.

Kernel headers are not counted: a finding in `linux-libc-dev` (Debian, Ubuntu) or
`kernel-headers` (RPM distributions, on Amazon Linux 2023 also `kernel6.12-headers` and the
like) is in none of the metrics and fires no alert. These packages hold the C header files
programs are compiled against, no code that runs, and a container runs on the kernel of its
host: a kernel flaw is fixed by updating the host, not the image, and `reboot` of
[node](#node) tells when a host still runs its old kernel. An image with a compiler would
otherwise carry hundreds of findings nobody can act on. The reports in `/state/reports` still
list them.

Run it now with
`docker compose exec -e AYE_VULNS_ONCE=1 vulns-agent python -I /app/vulns_agent.py`; the loop
picks the request up within 15 seconds. Each finished run logs one JSON line from `vulns-agent`
with `success`, `db_update`, the `failed` images and `critical_fixable` per image; the reports
stay in `/state/reports` until the next run.

Metrics, in `ayeops_vulns.prom` in the [node](#node) textfile directory:

| Metric | Meaning |
|---|---|
| `ayeops_vulns_vulnerabilities{image,severity,fixed}` | findings of the last scan of the image by `critical`, `high`, `medium`, `low`, `unknown` and `fixed` `true` or `false`; every combination is written, 0 included; without kernel headers; absent for an image whose scan failed |
| `ayeops_vulns_image_scan_success{image}` | 1 when the last run wrote a report for the image, 0 when it did not |
| `ayeops_vulns_image_os{image,family,version}` | 1 per scanned image whose report names the system inside it (Trivy's `Metadata.OS`: `debian` `12.7`, `alpine` `3.20.3`); [eol](#eol) on the same host reads it |
| `ayeops_vulns_images{result}` | images of the last run by `ok` and `failed` |
| `ayeops_vulns_last_run_timestamp_seconds` | end of the last run, good or not; a fresh agent starts the clock at its first start |
| `ayeops_vulns_last_success_timestamp_seconds` | last run with the database refreshed and every image scanned |
| `ayeops_vulns_last_run_success`, `_run_duration_seconds` | the last run |
| `ayeops_vulns_db_update_success`, `_db_updated_timestamp_seconds` | the database step of the last run, and when the database in the cache was built |

The Vulnerabilities row of `AyeOps / Hosts` lists each image with its critical and high findings,
how many of them have a fix and whether its scan worked, the totals of the host and the age of
the last scan; each alert of the module links to the panel that draws it.

Alerts: `vulns-critical-fixable` (an image with a critical finding that has a fix, for 1h, one
alert per image), `vulns-scan-failed` (the last run wrote no report for an image, one alert per
image; all of them at once when the database did not download), `vulns-scan-stale` (no run
finished for 2 days). All three are `warning`: a known vulnerability is work for the day, not a
reason to wake anyone.

## eol

Until when the products a host runs get support and security fixes, from
[endoflife.date](https://endoflife.date) once a day. [`updates`](#updates) and
[`image-updates`](#image-updates) say that a newer version exists; this module says when staying
on the current one stops being safe: PostgreSQL 14, Ubuntu 22.04 or Node 20 losing security
fixes in N days.

```yaml
hosts:
  central:
    modules:
      node: {}
      eol:
        schedule: "05:30"
        exclude: [ghcr.io/acme/legacy]
        components:
          - name: acme web app
            product: django
            cycle: "5.2"
```

One container, without a published port: `eol-agent` (`python:3.13.18-alpine3.25`, read-only,
all capabilities dropped) runs `eol_agent.py`, a standard-library script. At `schedule` in
`timezone`, at once on a first start or when the cache is more than a day old, and every hour
after a failed attempt, it asks `GET <api>/products/<product>` of the
[endoflife.date API v1](https://endoflife.date/docs/api/v1/) once per tracked product, with
`If-None-Match` and `If-Modified-Since` from the last answer, and keeps each answer in the
`eol-cache` volume. A failed fetch (an HTTP error, a timeout, no JSON, no `releases`) keeps the
last cached answer, so the days left stay right while the API is away; only the success
timestamp stops. The agent rewrites the textfile from the cache every hour, so the days count
down without a fetch. It reaches the internet over the project network and nothing else.

What it tracks:

- **Images.** `aye render` takes the same list of images as [vulns](#vulns) (every image of the
  host's rendered project and its `compose` files that is kept running, without `${VARIABLE}`
  references and without `exclude`) and maps each to an endoflife.date product and cycle with
  the table below, in `src/ayeops/eol.py`. The cycle comes only from a tag that carries it:
  `postgres:16.4` is PostgreSQL 16, `redis:7` and `postgres:latest` are not mapped. The tag's
  base is tracked too: `-alpine3.23` is Alpine 3.23, `-bookworm` Debian 12, `-noble` Ubuntu
  24.04. Images that map to nothing are listed in `ayeops_eol_unmapped`. `aye render` writes the
  result into `AYE_EOL_COMPONENTS` and `AYE_EOL_UNMAPPED` of `eol-agent`, so a deploy that
  changes the images recreates it.
- **The base inside an image.** Where [vulns](#vulns) runs on the same host, `aye render` points
  `AYE_EOL_VULNS` at its textfile, `ayeops_vulns.prom` in the same directory, and the agent reads
  the `ayeops_vulns_image_os` lines of it: the system Trivy found inside each image it scanned.
  An image of the agent's own list (by its reference without the digest) gets that system as a
  second component under its name: `alpine` 3.20.3 is `alpine-linux` 3.20, `debian` 12.7
  `debian` 12, `ubuntu` 24.04, `redhat` (as `rhel`), `centos`, `rocky`, `alma`, `oracle`,
  `fedora`, `amazon` (major), `opensuse-leap` 15.6. So `redis:7` and `nginx:latest`, whose tags
  say nothing, still count down to the end of their Debian base, and an image that mapped to
  nothing leaves `ayeops_eol_unmapped`. A base the tag already names (`-alpine3.23`) is not
  added twice. A product found this way is fetched at the next hourly rewrite. Without vulns, or
  before its first scan, nothing changes; Trivy does not see the version of a product built from
  source (the `redis` of `redis:7`), so the cycle of the product itself still needs a tag that
  carries it.
- **The host OS.** With `os: true` the host's `/etc/os-release` is mounted read-only and its
  `ID` and `VERSION_ID` become `component="os"`: `ubuntu` 22.04, `debian` and `raspbian` 12,
  `alpine` 3.20 (from 3.20.3), `rhel`, `rocky`, `almalinux`, `centos`, `fedora`, `amzn` (major),
  `opensuse-leap` 15.6. Any other distribution, or one without `VERSION_ID`, is unmapped. The
  agent reads the file itself rather than joining `node_os_info` of node-exporter centrally:
  node-exporter reads the same file, and this keeps each host's verdict on its own host,
  without a recording rule and with the same alerts as the images.
- **Manual entries.** `components` lists what neither covers, such as a framework inside an
  application image: `name` (the `component` label), `product` (the endoflife.date name, lower
  case) and `cycle` exactly as endoflife.date lists it.

| Image | Product | Cycle from the tag |
|---|---|---|
| `postgres` | `postgresql` | major from 10 (`16`), `9.x` before |
| `redis`, `valkey/valkey`, `mariadb`, `mysql`, `mongo` | `redis`, `valkey`, `mariadb`, `mysql`, `mongodb` | `X.Y` |
| `node` | `nodejs` | major |
| `python`, `golang`, `php`, `ruby` | `python`, `go`, `php`, `ruby` | `X.Y` |
| `nginx`, `nginxinc/nginx-unprivileged`, `traefik`, `haproxy`, `caddy` | `nginx`, `traefik`, `haproxy`, `caddy` | `X.Y`, `caddy` major; a leading `v` is fine |
| `grafana/grafana`, `grafana/grafana-oss`, `grafana/loki`, `prom/prometheus` | `grafana`, `grafana-loki`, `prometheus` | `X.Y` |
| `alpine`, `debian`, `ubuntu` | `alpine-linux`, `debian`, `ubuntu` | `3.22`; `12` or `bookworm`; `24.04` or `noble` |
| `rabbitmq`, `memcached`, `tomcat`, `eclipse-temurin` | the same names | `X.Y`, `eclipse-temurin` major |
| `elasticsearch`, `kibana` (Docker Hub or `docker.elastic.co`), `quay.io/keycloak/keycloak` | `elasticsearch`, `kibana`, `keycloak` | `X.Y` |
| any image whose tag carries `alpine3.Y`, a Debian or an Ubuntu codename | `alpine-linux`, `debian`, `ubuntu` | from that part of the tag |

`docker.io/` and `library/` are ignored. A test checks every product of the table against the
product list of endoflife.date.

| Setting | Default | Meaning |
|---|---|---|
| `schedule` | `05:30` | daily fetch, `HH:MM` in `timezone` |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | time zone of `schedule` |
| `api` | `https://endoflife.date/api/v1` | base URL of the API, HTTPS, for a mirror |
| `os` | `true` | track the host's operating system from `/etc/os-release` |
| `components` | `[]` | manual entries `{name, product, cycle}` |
| `exclude` | `[]` | images not to track, as in [vulns](#vulns): an exact reference or a name for every tag |

Dates: support ends on the cycle's `eoasFrom` (end of active support, bug fixes) where the
product has one, otherwise with security support; security support ends on `eolFrom`. Extended
support that is sold (`eoesFrom`: Ubuntu Pro, Debian ELTS, commercial Node support) is not
counted. Days are whole days from today in UTC to that date, 0 on the date itself and negative
after it; a cycle the API marks `isEol` counts as ended even without a date.

Run a fetch now with
`docker compose exec -e AYE_EOL_ONCE=1 eol-agent python -I /app/eol_agent.py`; it prints the
JSON line every fetch logs, with `success`, the `failed` products and their reason, the `soon`
components (under 90 days) with their days, and the `ended` and `unknown` ones, and exits 1 when
a product failed.

Metrics, in `ayeops_eol.prom` in the [node](#node) textfile directory:

| Metric | Meaning |
|---|---|
| `ayeops_eol_security_days_left{component,product,cycle,date}` | days until the end of security support on `date`; absent when endoflife.date has no date |
| `ayeops_eol_support_days_left{component,product,cycle,date}` | days until the end of active support, or of security support for a product without that phase |
| `ayeops_eol_security_ended{component,product,cycle}` | 1 when security support has ended |
| `ayeops_eol_cycle_known{component,product,cycle}` | 1 when the product's data lists the cycle, 0 when it does not; absent while the product has never been fetched |
| `ayeops_eol_unmapped{component}`, `ayeops_eol_unmapped_components` | images (and `os`) that map to no product, and how many |
| `ayeops_eol_fetch_success{product}`, `ayeops_eol_data_timestamp_seconds{product}` | the last fetch of the product, and when its cached data was last confirmed |
| `ayeops_eol_last_fetch_timestamp_seconds`, `ayeops_eol_last_fetch_success` | the last attempt over every product |
| `ayeops_eol_last_success_timestamp_seconds` | last attempt in which every product was fetched; a fresh agent starts the clock at its first start |

The End of support row of `AyeOps / Hosts` lists each component with the days left of security
support and of support and whether endoflife.date knows its cycle, soonest first, next to the
soonest end on the host, the components past security support, of an unknown cycle or not
mapped, and the age of the data; each alert of the module links to the panel that draws it.

Alerts, all `warning` (an end of support is daytime work, nobody is paged for it at night):
`eol-soon` (security support of a component ends in under 90 days, one alert per component and
cycle, with the date), `eol-passed` (it has ended), `eol-cycle-unknown` (the product lists no such
cycle, so neither of the first two could fire) and `eol-data-stale` (no successful fetch for 3
days, although the agent retries hourly).

## cloudflare

Optional. An exporter that polls the Cloudflare
[GraphQL Analytics API](https://developers.cloudflare.com/analytics/graphql-api/) and serves the
numbers to vmagent, so a project behind Cloudflare sees what happens at the edge, before its
own origin: traffic, cache, the statuses visitors got, origin time, and how close the account
is to the free limits of R2, Workers and D1. Like the RDAP exporter it is one stdlib Python
script on `python:3.13.18-alpine3.25`; nothing else in the kit depends on it.

| Setting | Default | Meaning |
|---|---|---|
| `zones` | `[]` | zone names; each is looked up once (`GET /zones?name=`) for its id, account and plan |
| `accounts` | `[]` | account ids whose R2, Workers and D1 usage is read; a zone's account id is in `ayeops_cloudflare_zone_info` |
| `refresh_seconds` | `300` | how often the API is asked |
| `window_seconds` | `900` | length of the window the edge gauges describe |
| `lag_seconds` | `180` | how far before now the window ends, so Cloudflare has ingested it |
| `top_hosts` | `20` | hostnames kept as labels; the rest is `hostname="other"` |
| `top_countries` | `10` | countries kept as labels; the rest is `country="other"` |
| `limits` | free plan | overrides of the limits below for a paid plan |

At least one zone or account is required (rule `module-settings`). The token comes only from
`AYE_CLOUDFLARE_ANALYTICS_TOKEN` and is never logged. It needs read permissions only:

| Permission | On | For |
|---|---|---|
| `Zone > Zone > Read` | the zones | the zone lookup |
| `Zone > Analytics > Read` | the zones | edge traffic |
| `Account > Account Analytics > Read` | the accounts | R2, Workers, D1 |

Create it under My Profile, API Tokens, Create Token, Custom token; a user token may span
several accounts, an account-owned token only its own.

### What it asks and what it serves

Every poll sends one GraphQL query per dataset: four per zone and five per account, against a
budget of 300 queries per 5 minutes per user. The `start` log line prints this exporter's share
and every poll logs a `poll` line with the queries sent and failed.

| Dataset | Window | Metrics |
|---|---|---|
| `httpRequestsAdaptiveGroups` by hostname, status, cache status | `window_seconds` | `ayeops_cloudflare_requests{zone,hostname,status_class,cache_status}`, `ayeops_cloudflare_edge_bytes{zone,hostname,cache_status}`, `ayeops_cloudflare_origin_errors{zone,hostname,status}` for 520-526 |
| same, by country | `window_seconds` | `ayeops_cloudflare_country_requests{zone,country}`, top N plus `other` |
| same, uncached, `avg.originResponseDurationMs` | `window_seconds` | `ayeops_cloudflare_origin_response_seconds_avg{zone,hostname}`, `ayeops_cloudflare_origin_requests` |
| `httpRequests1dGroups` | UTC day so far | `ayeops_cloudflare_day_requests`, `_day_cached_requests`, `_day_bytes`, `_day_cached_bytes`, `_day_threats` |
| `workersInvocationsAdaptive` | UTC day so far | `ayeops_cloudflare_workers_requests_day{account,script}`, `_workers_errors_day`, `_workers_cpu_seconds{quantile}` |
| `r2OperationsAdaptiveGroups` | UTC month so far | `ayeops_cloudflare_r2_operations_month{account,bucket,class}`, class `a`, `b`, `free` as in R2 pricing |
| `r2StorageAdaptiveGroups` | latest point of the last day | `ayeops_cloudflare_r2_storage_bytes{account,bucket}`, `ayeops_cloudflare_r2_objects` |
| `d1AnalyticsAdaptiveGroups`, `d1StorageAdaptiveGroups` | UTC day so far, latest size | `ayeops_cloudflare_d1_rows_read_day{account,database}`, `_d1_rows_written_day`, `_d1_queries_day`, `_d1_storage_bytes` |

The three `httpRequestsAdaptiveGroups` queries keep only `requestSource: "eyeball"`, the
requests visitors sent. Cloudflare also logs its own fetches in the same dataset, and its Early
Hints cache lookups end in 504 with no origin status: on one zone they were 1318 of 1323 5xx in
a day, enough to hold `cloudflare-edge-5xx` pending while every visitor got a page.

The window gauges are counts over the window, not counters: divide by
`ayeops_cloudflare_window_seconds` for a rate, as the dashboard does. The HTTP hostname is the
label `hostname` because vmagent writes `host` as the AyeOps host that scraped it.

Each account also gets `ayeops_cloudflare_usage{account,resource}` and
`ayeops_cloudflare_free_limit{account,resource}`, so one ratio covers every limit:

| `resource` | Free limit |
|---|---|
| `workers_requests_day` | 100 000 |
| `r2_class_a_month` | 1 000 000 |
| `r2_class_b_month` | 10 000 000 |
| `r2_storage_bytes` | 10 GB, compared with the current size, while Cloudflare bills the monthly average |
| `d1_rows_read_day` | 5 000 000 |
| `d1_rows_written_day` | 100 000 |
| `d1_storage_bytes` | 5 GB |

`ayeops_cloudflare_query_success{target,dataset}` is `0` after a failed query, and
`ayeops_cloudflare_dataset_available{target,dataset}` is `0` when Cloudflare refused it
(`authz`, HTTP 401/403): a permission the token lacks or a dataset the plan does not offer.
Origin time is optional, since plans differ in what they expose: a refusal marks it
unavailable and raises no alert. Metrics of a failed query are dropped, not kept stale. A
request that ends in a network error or a cut response is a failed query like any other.
`ayeops_cloudflare_poll_timestamp_seconds` is when the last complete poll began; when it is older than
`ayeops_cloudflare_poll_max_age_seconds` (three intervals and ten minutes), `/health` answers 503 and
[`cloudflare-exporter-stale`](runbooks/cloudflare-exporter-stale.md) fires, because the other numbers are frozen.

Alerts: `cloudflare-edge-5xx` (more than 2 % 5xx at the edge in the window, at least 100
requests, for 10m), `cloudflare-origin-errors` (any 520-526, 5m), `cloudflare-cache-ratio-drop`
(cache hit ratio, counting `hit`, `stale`, `updating` and `revalidated`, below half of the same
time a day earlier, 30m, info), `cloudflare-free-limit` (any resource above 80 % of its limit,
15m), `cloudflare-query-failing` (a query failing for 30m), `cloudflare-exporter-stale` (no
complete poll, 10m). Dashboard: `AyeOps / Cloudflare`.

## delivery

Optional, on the host that runs the metrics server. vmalert `v1.157.0` evaluates recording rules
over the samples that [`aye report`](delivery.md) pushes from CI and deploy scripts and writes
the results back to storage, so dashboards and alerts read cheap pre-computed series. It does
not notify anyone itself (`-notifier.blackhole`); the alerts are Grafana rules like every other.

| Setting | Default | Meaning |
|---|---|---|
| `branches` | `[main]` | branches whose reports count for the medians and alerts; reports without a branch (a deploy script) always count. A report imported from a GitHub-hosted runner carries the branch or tag of its run, so a deploy from a tag or release does not count, see [delivery](delivery.md#deploys-from-a-tag) |
| `expect` | `[]` | `{step, every, project?}`: a `step` report of `project` (default: the manifest `project`) is expected at least every `every` (`6h`, `2d`); `delivery-silent` fires when it is late or has never come |
| `evaluation_interval` | `1m` | vmalert evaluation interval |

Recorded series, all per `project`, `repo`, `branch`, `pipeline`, `job` and `step` where they
apply: `aye:step_duration_seconds:median30d`, `:median3d`, `:last` (successful runs only),
`aye:step_ok_runs:30d`, `aye:step_runs:1d`, `aye:step_failure_ratio:7d`, `aye:step_success:last`,
`aye:coverage_lines_percent:last` and `:median30d`, `aye:mutation_score_percent:last` and
`:median30d`, `aye:pr_lead_time_seconds:median30d`, and with `expect`
`aye:delivery_last_report_age_seconds` and `aye:delivery_overdue`. The medians need the raw
samples for 30 days; keep `metrics.retention` at `100d` or more.

Alerts: `deploy-failed` (the latest deploy failed, critical), `deploy-slow` (latest deploy more
than twice the 30-day median, at least five deploys), `ci-slower` (3-day median of `ci` 50 %
above the 30-day one for 1h, at least ten runs), `coverage-dropped` (more than 2 points below
the 30-day median), `mutation-score-dropped` (more than 3 points below), `delivery-silent`
(an expected report is late, 15m). Dashboards: `AyeOps / Delivery` (deploys, CI, pull requests,
Actions minutes) and `AyeOps / Quality` (tests, flaky and slowest tests, coverage, mutation
score and survivors by module). Rule `delivery-single`: one host only.

## github

Optional, on the host that runs the metrics server. One stdlib Python script on
`python:3.13.18-alpine3.25`, like the Cloudflare exporter, that does two jobs with one token:

- polls `GET /organizations/{org}/settings/billing/usage?year=&month=` (or `/users/{user}/...`)
  for this month's billed usage and serves it to vmagent;
- lists the `aye-report*` artifacts of the repositories in `reports`, which the
  [GitHub action](delivery.md#use-it) uploads from GitHub-hosted runners that cannot reach
  storage, and imports each one once into VictoriaMetrics, unless the run belongs to a fork, see
  [delivery](delivery.md#where-the-samples-go).

| Setting | Default | Meaning |
|---|---|---|
| `accounts` | `[]` | `{org: <name>}` or `{user: <name>}`, each with `included_minutes` (default `2000`, the Free plan; Pro `3000`, Team `3000`) |
| `reports` | `[]` | `owner/repo` whose report artifacts are imported |
| `refresh_seconds` | `300` | how often both are polled |
| `lookback_hours` | `72` | artifacts and samples older than this are skipped |

At least one account or repository is required (rule `module-settings`). The token comes only
from `AYE_GITHUB_TOKEN` and is never logged. A classic token needs `read:org` for an
organization's usage (the token's user must be an owner or billing manager), `user` for a
user's usage (GitHub answers `404` without it), and `repo` to read the artifacts of a private
repository. A fine-grained token needs `Administration: read` on the organization for billing
and `Actions: read` on the repositories. Check with `gh api organizations/<org>/settings/billing/usage`.

Metrics: `ayeops_github_usage{account,product,sku,repo,unit}` (this month's quantity),
`ayeops_github_usage_gross_dollars{account,product}` and `_net_dollars` (net is what is billed
after the included quota), `ayeops_github_included_minutes{account}` and
`ayeops_github_included_minutes_used{account}`. The used minutes count as GitHub counts them
against the quota: Actions minutes of private and internal repositories (visibility is looked up
once a day per repository), Windows twice, macOS ten times, without larger runners, which are
always billed, and without self-hosted runners, which are free and absent from the report. The
importer serves `ayeops_github_report_import_success{repo}`,
`ayeops_github_reports_imported_total{repo}`, `ayeops_github_reports_refused_total{repo}` (runs
of forks), `ayeops_github_reports_unreadable_total{repo}` (archives that cannot be read, skipped
for good) and `ayeops_github_report_lines_rejected_total{repo}`. The import success of a
repository is 0 while its artifacts cannot be listed or imported, after an unreadable archive
until a report made after it is imported or the archive is older than `lookback_hours` (a restart
of the exporter does not clear it), and for the rest of the UTC day once lines were dropped by the
[daily series limit of the repository](delivery.md#where-the-samples-go).
`ayeops_github_poll_timestamp_seconds` is when the last complete poll began; when it is older than
`ayeops_github_poll_max_age_seconds` (three intervals and ten minutes), `/health` answers 503 and
[`github-exporter-stale`](runbooks/github-exporter-stale.md) fires, because the other numbers are frozen.

Alerts: `github-minutes-limit` (more than 80 % of the included minutes used, 15m),
`github-query-failing` (a billing query failing for 30m), `github-report-import-failing`
(artifacts of a repository not listed, not imported or over the daily series limit for 30m), `github-exporter-stale` (no
complete poll, 10m). The minutes are on `AyeOps / Delivery`.

## ai-usage

An exporter (`python:3.13.18-alpine3.25`, `ai-usage-exporter`, port 9147) for what the AI
providers of the project cost and allow: the spend of the month and of the day by model, the
tokens behind it, the configured rate limits and the expiry of API keys, read from the
providers' own admin reports, the same numbers as their consoles' usage and cost pages.

| Setting | Default | Meaning |
|---|---|---|
| `providers` | required | `anthropic`, `openai` or both |
| `monthly_budget_usd` | `{}` | per provider, e.g. `{anthropic: 50}`; without one there are no budget alerts for it |
| `spike_floor_usd` | `1` | a day below this never counts as a spike |
| `refresh_seconds` | `900` | poll interval, at least 300 |

Each listed provider needs its admin key in the host's `.env`; a provider whose key is empty
is reported as `ayeops_ai_provider_enabled 0` and sent no request.

| Provider | Key | Endpoints |
|---|---|---|
| Anthropic | `AYE_ANTHROPIC_ADMIN_KEY`, an Admin API key `sk-ant-admin01-…` (`platform.claude.com/settings/admin-keys`, organization admins only; individual accounts have no Admin API) | `GET /v1/organizations/cost_report` grouped by `description`, `GET /v1/organizations/usage_report/messages` grouped by `model`, `GET /v1/organizations/rate_limits`, `GET /v1/organizations/api_keys?status=active` |
| OpenAI | `AYE_OPENAI_ADMIN_KEY`, an Admin key `sk-admin-…` (`platform.openai.com/settings/organization/admin-keys`, organization owners) | `GET /v1/organization/costs` grouped by `line_item`, `GET /v1/organization/usage/completions` grouped by `model` |

A normal API key is refused by these endpoints. The key goes only in the provider's own
header (`x-api-key` for Anthropic, `Authorization: Bearer` for OpenAI) and never into logs,
URLs or metrics.

Days and months are UTC, as both providers bucket them: each poll asks for daily buckets from
the first of the UTC month or seven days back, whichever is earlier, so the month-to-date and
the median of the last seven days come from one answer. Anthropic reports cost in cents as a
decimal string and OpenAI in dollars; both arrive as `*_usd`. Anthropic costs carry the model;
OpenAI's carry a line item such as `gpt-5-mini, input`, and the model is the part before the
first comma. Costs without a model (web search, code execution) get their cost type or line
item as `model`. Reports lag the requests by about five minutes; Anthropic asks for at most one
poll per minute.

| Metric | Labels | Meaning |
|---|---|---|
| `ayeops_ai_cost_month_usd`, `ayeops_ai_cost_day_usd` | `provider`, `model` | cost of the UTC month and day so far |
| `ayeops_ai_cost_daily_median_7d_usd` | `provider` | median daily cost of the seven UTC days before today, days without cost count as 0 |
| `ayeops_ai_tokens_month`, `ayeops_ai_tokens_day` | `provider`, `model`, `kind` | `input_uncached`, `input_cache_read`, `input_cache_write`, `output` |
| `ayeops_ai_requests_month` | `provider`, `model` | model requests, OpenAI only (Anthropic does not report them) |
| `ayeops_ai_rate_limit` | `provider`, `limit_group`, `limit` | Anthropic organization limits, e.g. `output_tokens_per_minute` of `Claude Opus 5.5` |
| `ayeops_ai_api_key_expiry_timestamp_seconds` | `provider`, `key` | active Anthropic keys that have an expiry date |
| `ayeops_ai_budget_usd`, `ayeops_ai_spike_floor_usd` | `provider` | the settings above |
| `ayeops_ai_query_success` | `provider`, `dataset` | 1 when the last query of that report answered |
| `ayeops_ai_last_success_timestamp_seconds` | `provider` | the last poll in which every report of the provider answered |
| `ayeops_ai_poll_timestamp_seconds`, `ayeops_ai_poll_max_age_seconds` | | when the last complete poll began, whether its reports answered or not, and the age (three intervals and ten minutes) past which `/health` answers 503 |

Alerts: `ai-budget-80` (month-to-date above 80 % of the budget, warning), `ai-budget-exceeded`
(above 100 %, critical), `ai-spend-spike` (today above three times the median day and above
the floor, for 30m), `ai-query-failing` (a report failing for 3h), `ai-key-expiring` (an
active key expires within 14 days), [`ai-usage-exporter-stale`](runbooks/ai-usage-exporter-stale.md)
(no complete poll, the numbers are frozen, 10m). The dashboard `AyeOps / AI` puts the providers side by
side, including the actual cost per million tokens of each model: the month's cost divided by
all its tokens, cache reads included, which is what a model really costs you with your cache
hit rate, not its list price.

## sentinel

Who watches the watcher. Every alert of the kit leaves through the Grafana of the central host,
so when that host dies, nobody hears about it. The sentinel is one stdlib Python script on
`python:3.13.18-alpine3.25` (48 MB limit) that runs on **another** host, checks the central
one every minute and talks to Telegram itself, or to Slack with `alerting.contact: slack`.

```yaml
hosts:
  web:
    modules:
      sentinel:
        watch: central
```

| Setting | Default | Meaning |
|---|---|---|
| `watch` | required | the host to watch; it must exist, must not be the sentinel's own host and must not share its `zone` (rule `sentinel-watch`) |
| `checks` | derived | overrides of the derived checks by `name`, see below |
| `failures_before_alert` | `3` | rounds in a row with at least one failing check before the first message |
| `reminder` | `6h` | how often a message repeats while the host stays down |
| `interval` | `60s` | time between rounds |
| `timeout` | `10s` | per check |
| `digest` | `null` (off) | `{at, timezone, url}`: the daily [backup digest](#backup-digest); `at` (`HH:MM`) is required, `timezone` defaults to the manifest's [`timezone`](manifest.md#top-level), `url` to the `url` of the `samples` check (rule `sentinel-digest`) |

Without `checks`, the watched host's own modules give the defaults:

| Name | Kind | From | Passes when |
|---|---|---|---|
| `grafana` | `http` | `grafana.root_url` over HTTPS, set or [derived from its ingress route](#grafana), else `http://<address>:3000` if exposed | `/api/health` answers 2xx with `"database": "ok"` |
| `victoriametrics` | `http` | `metrics` server exposing `8428` | `/health` answers 2xx |
| `samples` | `fresh` | the same | `time() - max(timestamp(up))` is at most `max_age_seconds` (180): vmagent still writes into storage |
| `delivery` | `fresh` | the same, with a grafana [`drill`](#alert-drill) on the watched host | `time() - max(ayeops_grafana_reader_delivery_last_success_timestamp_seconds)` is at most the drill period (36 or 8 days): Grafana still delivers to its contact point |

An entry with a known name changes that check (`{name: samples, max_age_seconds: 300}`),
`enabled: false` drops it, and a new name adds one. Kinds:

| Kind | Fields | Passes when |
|---|---|---|
| `http` | `url`, optional `contains` | 2xx without following redirects, the body contains `contains`; a redirect to a sign-in page is a failure |
| `fresh` | `url` of `/api/v1/query`, optional `query`, `max_age_seconds` | the query returns a number at most `max_age_seconds` |
| `tls` | `host`, optional `port` (443), `min_days` (7) | a TLS 1.2 or newer handshake succeeds, the certificate verifies and is valid for at least `min_days` |

A watched host without Grafana or a metrics server has no defaults and needs `checks` (rule
`sentinel-checks`). The same rule fails when the watched host runs Grafana and no `grafana` check
comes out, for example with an `http://` `root_url` and `3000` not exposed: Grafana sends every
alert, so its loss would be silent. List a check named `grafana`, or drop it on purpose with
`{name: grafana, enabled: false}`. The Traefik certificate is not checked by default, since the HTTPS
`grafana` check already fails on a bad one; add `{name: tls, kind: tls, host: grafana.<domain>}`
for an early warning on expiry.

### Messages

After `failures_before_alert` failing rounds it sends **one** message naming every failing
check and the time of the first failure, then one every `reminder` while it stays down, and an
all-clear with the length of the outage when a round passes again. A message that Telegram did
not accept is sent again next round; an all-clear that did not arrive keeps the alert open, so a
relapse is not announced twice. Messages are plain text to `AYE_TELEGRAM_BOT_TOKEN` and
`AYE_TELEGRAM_CHAT_ID`, the same chat as the Grafana contact point. With
[`alerting.contact: slack`](manifest.md#slack) they go to the Grafana contact point's incoming
webhook in `AYE_SLACK_WEBHOOK_URL` instead, as plain text with `&`, `<` and `>` escaped, and the
host needs no Telegram bot; with `email` or `none` the sentinel stays on Telegram.

The sentinel shares the fate of its own host. When it and the host it watches sit with one
provider (or in one zone of it), turn on the status Worker's [notices](status.md#notices) as
well: the Worker runs on Cloudflare, sees the same outage through its probes and push gaps, and
still pages when the provider is down. With no second host at all, the Worker is the watch
instead of the sentinel, limited to what is public or pushed.

### Backup digest

Backups are heard from only when they fail, so silence reads as success; but a dead dump job,
a dead alerting path or a dead notifier are silent too. With `digest`, the sentinel also sends
one message a day that says every backup is fine, and a missing message becomes a signal of its
own:

```yaml
sentinel:
  watch: central
  digest:
    at: "08:00"
```

At `at` in `timezone` the round asks the VictoriaMetrics of the watched host (`url`, the
`/api/v1/query` of the `samples` check unless set) for one instant query over the
[backups](#backups) and [offsite](#offsite) metrics of every host, and sends:

```text
💾 acme: backup digest, 2026-01-01 06:00 UTC
🟠 1 of 3 backups stale or failed: edge/acme-db
• edge/acme-db: stale, last run failed, last success 1d 2h ago, limit 1d 1h, 1.2 GiB
• central/glitchtip-db: last success 5h 12m ago, 50.0 MiB
• edge off-site copy: last copy 2h 0m ago, restore test passed 2d 1h ago
Read from central by the AyeOps sentinel on edge, every day at 08:00 Europe/Kyiv.
```

The summary line is `✅ All N backups fresh` when nothing is wrong, names at most five
problems, and the stale and failed lines come first. The verdicts are those of the alerts:

| Line | Fresh when |
|---|---|
| a dump job (`host/job`, every series of `ayeops_backup_max_age_seconds`) | the last success, or the declaration while there is none, is at most `ayeops_backup_max_age_seconds` old (`backup-missing`) and `ayeops_backup_last_run_success` is not `0` (`backup-failed`); the size is `ayeops_backup_last_size_bytes` |
| an off-site copy (`host off-site copy`) | the last snapshot is at most `ayeops_offsite_max_age_seconds` (26 hours without one) old (`offsite-stale`), and the restore test passed within 8 days and did not fail since (`offsite-restore-test`) |

When the query fails, the digest still goes out and names the reason (`Cannot read the backup
metrics from central: HTTP 503`); with no backup series at all it says `No backups reported`.
A digest longer than Telegram allows (4096 characters, kept with Slack too) drops lines from
the end, the fresh ones first, and says `• and N more`. With contact `slack` it goes to the same
webhook as the other messages, with `&`, `<` and `>` escaped. The query reads up to 1 MiB, about 4000 series.

A digest that Telegram or Slack did not accept is sent again next round, and counts in
`ayeops_sentinel_last_notice_ok` like any other message (`sentinel-notify-failing`). The time
of the next digest is `ayeops_sentinel_digest_due_timestamp_seconds`; it moves to the next day
only once a digest is delivered, and `sentinel-digest-overdue` fires when it is 2 hours in the
past, 26 hours after the last one. A restart counts from the next `at`, so a sentinel restarted
just after `at` skips one day without an alert.

### Dead-man ping

When a whole round passes, the sentinel fetches `AYE_SENTINEL_PING_URL`. If the sentinel's host
dies, or loses the network, or the central host stays down, the pings stop and the service
behind the URL tells you by its own channel. With [healthchecks.io](https://healthchecks.io):

1. New check, name `<project> sentinel`, schedule **Simple**, period **1 minute**, grace
   **5 minutes**.
2. Integrations: email (on by default), and Telegram if you want both; email keeps working when
   Telegram or the bot token is the problem.
3. Copy the ping URL (`https://hc-ping.com/<uuid>`) into `AYE_SENTINEL_PING_URL` in the `.env`
   of the sentinel's host.

Empty turns the ping off. A placeholder or a wrong URL does not stop the watch: the ping fails,
`ayeops_sentinel_ping_success` is `0` and `sentinel-ping-failing` fires on the central host.

### Reachability

The sentinel must reach what it checks. When the central host publishes Grafana and
VictoriaMetrics on a private address (a Tailscale `100.x` address, a WireGuard tunnel), the
sentinel's host has to be on the same network. Two ways:

| Option | What it watches | Cost |
|---|---|---|
| join the private network (`tailscale up`) | Grafana, VictoriaMetrics and the freshness of samples, the same paths the fleet uses | one more agent on the host (tailscaled, 30-50 MB resident) |
| probe public endpoints only (`checks` with public URLs, e.g. the status page) | only what is public; a dead VictoriaMetrics behind a live website goes unseen | nothing on the host |

Joining is the only option that can tell "the monitoring is dead" from "the site is up". A
broken tunnel from the sentinel's side also fires: the message then names every check with a
connection error while the central host's own alerts keep arriving.

### Metrics and alerts

`/metrics` on `9134`: `ayeops_sentinel_check_success{watch,check}`,
`ayeops_sentinel_check_duration_seconds`, `ayeops_sentinel_failure_streak{watch}`,
`ayeops_sentinel_alerting`, `ayeops_sentinel_last_round_timestamp_seconds`,
`ayeops_sentinel_last_notice_ok`, `ayeops_sentinel_notices_total{kind}`,
`ayeops_sentinel_notice_failures_total{kind}`, `ayeops_sentinel_ping_success`, and with
`digest` `ayeops_sentinel_digest_due_timestamp_seconds`,
`ayeops_sentinel_digest_last_sent_timestamp_seconds` and the `kind="digest"` counters. With
`metrics` on the sentinel's host vmagent scrapes it and ships it to the central storage, so the
central Grafana watches the sentinel in turn: `target-down`, `sentinel-notify-failing` (the
last message did not reach Telegram or Slack), `sentinel-ping-failing` (15m),
`sentinel-stalled` (no finished round for 5 minutes), `sentinel-digest-overdue` (with
`digest`, 2 hours past its time). `/health` answers 503 once rounds stop. `node` on the same
host adds `host-down` for the sentinel's machine.

Each check logs one JSON line when it starts failing, when its error changes and when it
passes again, not every minute.

### Without Docker

The script needs nothing but Python 3.12 or newer, so a small host without Docker can run the
rendered `sentinel/sentinel.py` under systemd with the environment of the compose service:

```ini
[Service]
ExecStart=/usr/bin/python3 -I /opt/ayeops/sentinel/sentinel.py
EnvironmentFile=/opt/ayeops/sentinel.env
DynamicUser=yes
MemoryMax=48M
Restart=always
```

`sentinel.env` holds the `AYE_SENTINEL_*` lines of the rendered `compose.yaml` plus the two
`AYE_TELEGRAM_*` values (or `AYE_SLACK_WEBHOOK_URL`) and `AYE_SENTINEL_PING_URL`. `aye deploy`
and the config hash do not cover this path.

## oncall

On-call escalation for the alerts that must not wait for someone to glance at a chat. Grafana
keeps sending every alert to the ops channel as before; `critical` and `page` alerts also go to
[GoAlert](https://goalert.me) `v0.35.0`, which keeps each alert, who acknowledged it and when,
and runs the escalation steps of the manifest. A bridge (stdlib Python on
`python:3.13.18-alpine3.25`) messages the person on call in Telegram with an acknowledge
button and repeats until someone presses it. It runs on the host of `grafana`, next to
`metrics` and `containers` (cAdvisor watches GoAlert's PostgreSQL, which has no exporter).

```yaml
hosts:
  central:
    modules:
      ingress:
        routes:
          oncall: goalert:8081
      oncall:
        url: https://oncall.ops.acme.example
        person:
          username: oncall
          name: Acme On-call
          email: oncall@acme.example
          telegram_chat_id: "100200300"
        quiet_hours: {start: "23:00", end: "08:00"}
```

| Setting | Default | Meaning |
|---|---|---|
| `url` | required | the public `https://` address of GoAlert, the ingress route above |
| `person` | required | `username` (the GoAlert admin), `name`, `email`, `telegram_chat_id`, optional `phone` in E.164 |
| `language` | `en` | `en` or `uk`, the language of the Telegram messages |
| `repeat_minutes` | `5` | time between repeats of an unacknowledged alert |
| `max_repeats` | `12` | repeats after the first message, then the bridge stops; GoAlert still shows the alert |
| `quiet_hours` | `23:00` to `08:00` in the manifest's [`timezone`](manifest.md#top-level) | `start`, `end`, optional `timezone`; `null` switches quiet hours off |
| `escalation` | one step, the person | the GoAlert escalation steps, see below |
| `email` | `true` | an email contact method for the person, when the manifest has `mail` |
| `twilio` | `false` | a Twilio voice call to `person.phone`, `voice_after_minutes` (default `10`) after the alert; needs `url` reachable from the internet, see below |
| `ops_chat_id` | none | the id of the ops group in Telegram, a supergroup, so it starts with `-100` |
| `topics` | `false` | one forum topic per incident in `ops_chat_id`, see below; needs `ops_chat_id` |

**Routing.** The rendered notification policy has two child routes: `severity=~"critical|page"`
to the `oncall` contact point with `continue: true`, then a catch-all to the ops contact. So a
critical alert reaches both, and a stopped GoAlert, bridge or Telegram bot never means silence:
the ops channel still gets it. `aye check` refuses the module with `alerting.contact: none`
(rule `oncall-fallback`). `warning` and `info` never reach GoAlert. With
[`alerting.contact: slack`](manifest.md#slack) the ops channel is Slack, while the messages to
the person on call and the topics stay in Telegram: the acknowledge button needs a bot.

**How a message travels.** Grafana posts to `http://oncall-bridge:8080/grafana` with
`Authorization: Bearer $AYE_ONCALL_WEBHOOK_SECRET`. The bridge adds `dashboard_url` from
Grafana's `panelURL` or `dashboardURL` when the rule has no such annotation and forwards to
GoAlert's Grafana integration. GoAlert `v0.35.0` opens one alert per Grafana alert, so the
bridge first folds a [notification group](#grafana) into one: its fingerprint is a hash of
Grafana's `groupKey`, it stays firing while any alert of the group fires, and with more than
one firing its summary names the count, the scope and the hosts
(`14 x Host down in workers: worker-01, worker-02, ...`; GoAlert cuts a summary at 256
characters). Every notification of the group reaches GoAlert's open alert, so a host that joins
an open group does not page again; the Telegram contact point lists it. GoAlert notifies the
person's contact methods; the webhook one goes back to
`http://oncall-bridge:8080/goalert/$AYE_ONCALL_WEBHOOK_SECRET`. GoAlert does not
sign webhooks, so the secret in the path and `Webhook.AllowedURLs` are the check. The bridge
sends the Telegram message with the summary, the dashboard, runbook and GoAlert links and an
Acknowledge button. The button press arrives by long polling; the bridge acknowledges in GoAlert
with an API key whose only allowed query is the acknowledge mutation, and GoAlert's status
update removes the button. Grafana resolving the alert closes it in GoAlert, and the message
gets a Resolved reply. No service of the module publishes a port; GoAlert's web UI is reachable
only through the ingress route, behind the `auth` sign-in and GoAlert's own login (with
`twilio` two callback paths are not, see below).

**Several alerts at once.** By default GoAlert replaces two or more notifications waiting for
the same contact method with one bundle that has a number and a link, but no alert. The setup
switches that off (`General.DisableMessageBundles`), so every alert of a large outage gets a
message with its own button and repeats. GoAlert limits email to one message a minute, and
voice to one call a minute and three in 15 minutes, so those come later when many alerts start
together. If a bundle arrives anyway, the bridge reads the unacknowledged alerts of the service
with the alert log key and sends each; when it cannot read them it sends one message with the
number and the link and counts `failures_total{op="bundle"}`. GoAlert sends no status update for
an alert it only announced in a bundle, so the bridge reads the open alerts of GoAlert every
15 seconds until each of these is acknowledged or closed, and its topic closed; a failed read
counts as `bundle` too, and the repeats go on. A restart of the bridge ends that watch: after
one, an acknowledgement in GoAlert no longer stops the repeats of such an alert, so press its
button, and close its topic in Telegram by hand, see
[oncall-failing](runbooks/oncall-failing.md).

**Repeats and quiet hours.** GoAlert notifies once per step (`repeat: 0` on the policy); the
repeats are the bridge's, because they depend on the time of day:

| Alert | During the day | During quiet hours |
|---|---|---|
| `critical` | a message with sound, then every `repeat_minutes` | one silent message (`disable_notification`), no repeats; when quiet hours end, the repeats start with sound if nobody acknowledged |
| `page` | as `critical` | as during the day: sound and repeats |

A day alert still open when quiet hours begin pauses and resumes at their end. No module maps an
alert to `page`; set `severity: page` on the few alerts worth waking up for. A Telegram message
cannot break through a phone's do-not-disturb, so real night wake-up needs `twilio: true` and a
voice call; Twilio calls ignore quiet hours.

**Voice calls.** Twilio asks GoAlert what to say when a call is answered, so with `twilio: true`
the address of `url` must be reachable from the internet. The ingress then gets one more router
for `POST` to exactly `/api/v2/twilio/call` and `/api/v2/twilio/call/status` without the `auth`
sign-in; everything else of GoAlert stays behind it. What protects the two paths is GoAlert:
it answers `400` to any request under `/api/v2/twilio/` without a valid `X-Twilio-Signature`,
an HMAC of the address and the form with `AYE_ONCALL_TWILIO_AUTH_TOKEN`. On an ingress whose
host `address` is private, Twilio can never fetch the call, so `aye check` refuses `twilio: true`
there (rule `oncall-twilio`); a firewall in front of a public address, or a proxy of your own
in front of `url`, is yours to open for these paths. GoAlert creates the voice method disabled:
open your profile in GoAlert once, let it call the phone and enter the code. Until then
`oncall-method-disabled` fires.

**A separate bot.** A Telegram bot token can be long-polled by one process only. The token of
the alerting contact point (`AYE_TELEGRAM_BOT_TOKEN`) is often the product's own bot, polled by
the product; the bridge therefore takes its own `AYE_ONCALL_TELEGRAM_TOKEN`. Create a bot with
BotFather, send it `/start` from the person's account and it replies with the chat id for
`person.telegram_chat_id`. If another process polls the same token anyway, Telegram answers
`409 Conflict`; the bridge then stops polling for good instead of fighting over the token,
keeps sending messages without working buttons, and `oncall-telegram-silent` fires.

**A topic per incident.** With `topics: true` the ops group gets one forum topic per incident,
that is per GoAlert alert, so per folded notification group: 14 workers going down are one
topic, not 14. People discuss the incident where its alert is, and the topic is its history
afterwards:

```yaml
oncall:
  ops_chat_id: "-1001234567890"
  topics: true
```

The group must have Topics turned on, and the bridge's bot must be an administrator with the
right to manage topics (`aye permissions` lists it). The bridge creates the topic
`🔴 <summary>` and posts the summary, the dashboard, runbook and GoAlert links and the
Acknowledge button into it. Everything about the incident follows in the topic, silently: each
repeat, a `🔴 Now: <summary>` line whenever a later notification of the group changes which
alerts fire (a host joins or recovers; GoAlert's alert keeps its first summary, so this is the
only place that shows it), who acknowledged and at what time (the time zone of `quiet_hours`,
else the manifest's [`timezone`](manifest.md#top-level)), the diagnosis of an escalation
`webhook:` step when it arrives (below), and the resolve with the incident's duration. On
resolve the bridge renames the topic to `✅ <summary>` and closes it.

The fold gives the alert its group's fingerprint, and the bridge also writes it as annotation
`fingerprint`, which GoAlert passes on in the alert details. A new alert with the same
fingerprint within 6 hours of the close reopens that topic instead of creating one, even when
other hosts of the group fire this time; so a flapping group keeps one topic. An alert that did
not come through the fold (GoAlert metadata `fingerprint`, else the rule name and the summary)
matches the same way. The bridge keeps its topics in its state, so this survives a restart.
The button in the group acknowledges the whole incident like the one in the direct message,
for anyone in the group. The direct messages to the person stay exactly as without topics,
with sound, repeats and quiet hours, so a muted group never silences the escalation; the first
post in the topic is silent only during quiet hours. Grafana's own messages to the group, the
per-host list of each notification included, stay in General.

The bridge checks the group at start and every hour. When the group is not a forum, the bot is
not in it or lacks the right, the bridge sends direct messages only, logs
`oncall-topics-unavailable` once with the reason, and `ayeops_oncall_topics_available` is 0,
which fires the alert `oncall-topics-unavailable`. A failed topic call counts as
`failures_total{op="topics"}` and makes the bridge check the group again.

**Escalation steps and the autopilot.** `escalation` lists GoAlert steps in order, each with an
optional `delay_minutes` before the next one (GoAlert's minimum is 1):

```yaml
escalation:
  - delay_minutes: 5
    webhook: http://responder.example:8080/diagnose
  - notify: person
```

`notify: person` targets the person, and at least one step must have it (rule `oncall-person`);
`webhook:` posts GoAlert's alert notification to that address, which the setup adds to the
webhook addresses GoAlert may call. This is an extension point for an automatic first
responder: it gets the alert first,
diagnoses read-only, and writes its finding back to the alert as GoAlert metadata `diagnosis`
(text) and `diagnosis_url` (a link). The [autopilot](#autopilot) module takes Grafana's own
webhook instead and needs no such step. When the person's step notifies, the bridge reads those
two keys from the alert metadata, and also from rule annotations of the same names, and puts
them into the message. A change of the steps creates a new policy with all its steps at once,
named after a hash of the steps, and moves the service to it. When a policy of that name exists
but holds other steps, the setup adds the right ones before it removes the rest.

**Setup.** GoAlert migrates its database and creates the admin before it starts serving. The
bridge, at every start and so after every change of the module, writes the manifest into GoAlert
over its GraphQL API, retrying with growing pauses until GoAlert answers:
the application config (webhooks allowed only to the bridge and the `webhook:` steps, no
message bundles, SMTP from `mail`, Twilio), the
person's name and email, the contact methods with an immediate notification rule, the policy,
the service with its Grafana integration key, the acknowledge-only API key and, for the
[incident journal](#incidents), an API key that may only read alerts and their log (a new one
when that query changes). The setup succeeds only if the policy of the service has a step that
notifies the person. It verifies the
webhook contact method itself: GoAlert sends the code to the bridge, the bridge leaves it in the
shared volume. Email verification is the person's: GoAlert mails a code, enter it in GoAlert
under the profile's contact methods; until then email stays disabled. The same goes for the
voice call. The bridge reads the state of the methods every 5 minutes, and
`oncall-method-disabled` names one that stays disabled for 30 minutes.

Secrets in `.env`: `AYE_ONCALL_DB_PASSWORD`, `AYE_ONCALL_ENCRYPTION_KEY` (encrypts contact
methods and keys in the database; keep it with the backups), `AYE_ONCALL_ADMIN_PASSWORD`,
`AYE_ONCALL_WEBHOOK_SECRET`, `AYE_ONCALL_TELEGRAM_TOKEN`, with `incidents` on the host
`AYE_ONCALL_ACKS_SECRET` (the journal's key to `GET /acks`, see
[Acknowledgements](#incidents)), and with `twilio` also
`AYE_ONCALL_TWILIO_ACCOUNT_SID`, `AYE_ONCALL_TWILIO_AUTH_TOKEN`, `AYE_ONCALL_TWILIO_FROM_NUMBER`.

Metrics from the bridge (job `oncall-bridge`): `ayeops_oncall_messages_total{kind,quiet}`,
`ayeops_oncall_relayed_total{code}`, `ayeops_oncall_acks_total`,
`ayeops_oncall_finished_total{state}`, `ayeops_oncall_failures_total{op}` with `op` one of
`telegram`, `goalert`, `relay`, `poll`, `setup`, `topics`, `acks`, `state`, `tick`, `bundle`,
`unknown`, `ayeops_oncall_open_alerts`, `ayeops_oncall_contact_method_disabled{method}`,
with `incidents` `ayeops_oncall_acks_reads_total`,
`ayeops_oncall_last_poll_timestamp_seconds`, `ayeops_oncall_last_tick_timestamp_seconds`,
`ayeops_oncall_poll_conflict`, and with `topics`
`ayeops_oncall_topics_available`, `ayeops_oncall_topics_total{kind}` (`created`, `reopened`),
`ayeops_oncall_topic_messages_total`; GoAlert's own on
`goalert:9105` (job `goalert`). Alerts: `oncall-telegram-silent` (no Telegram poll for 10
minutes), `oncall-repeats-stalled` (the repeat loop has not finished for 5 minutes; `/health`
answers `503` then too), `oncall-failing` (more than two failures of one kind in 15 minutes),
`oncall-method-disabled` (GoAlert keeps a contact method disabled),
`oncall-topics-unavailable` (the ops group cannot hold the incident topics), `target-down` of
both jobs; `ayeops_oncall_setup_ok` is 0 while the setup has not got through, and every failed
attempt counts as `failures_total{op="setup"}`. The module does not dump the GoAlert database;
the bridge rebuilds everything in it except the alert history. A new PostgreSQL major for
`goalert-db` is a [major upgrade](runbooks/postgres-major-upgrade.md) by dump and restore.

## incidents

The incident journal: what happened, for how long, to which service and at what time of day,
measured before anything tries to fix it. It is the baseline of the
[autopilot](autopilot.md)'s north star, downtime weighted by what the service is worth. One
stdlib Python agent (`incidents-agent`, `python:3.13.18-alpine3.25`, port 9136) on the host of
`grafana`; it changes nothing and pages nobody.

```yaml
hosts:
  central:
    modules:
      incidents: {}
```

| Setting | Default | Meaning |
|---|---|---|
| `refresh_seconds` | `60` | how often the alert state history is read |
| `backfill_days` | `30` | how far back the first start reads, so the journal starts with history |
| `downtime_severities` | `[critical, page]` | incidents of these severities count as downtime; others are still incidents |
| `degraded_severities` | `[warning]` | incidents of these severities count as degraded minutes, apart from downtime |
| `host_alerts` | `[host-down, {alert: target-down, job: node}]` | module alerts that are about a whole host: their incidents count against every manifest service of that host, see below. An entry is an alert name, or `alert:` with labels the instance must carry, such as `job: node`; an alert no module has fails rule `incidents-host-alert` |
| `night` | quiet hours of `oncall`, else `23:00` to `08:00` | `start`, `end` and optional `timezone` of the hours whose incidents count as night incidents; the zone defaults to the manifest's [`timezone`](manifest.md#top-level) |

**Where the history comes from.** Grafana writes every state change of every alert instance
(`Normal` to `Pending`, `Pending` to `Alerting`, `Alerting` to `Normal`, with a reason such as
`Alerting (NoData)` or `Normal (MissingSeries)`) to its alert state history. In Grafana
`13.2.9` the history is on by default and its backend defaults to `annotations`, rows in
Grafana's own database; the kit sets no `[unified_alerting.state_history]`, so that is where it
is, and it is kept forever unless `[unified_alerting.state_history.annotations]` limits it. The
agent reads it from `GET /api/annotations?type=alert&from=&to=&limit=` with the `Viewer` token
of the [`grafana-reader`](#grafana-reader), not with the Grafana admin: it mounts the
`grafana-reader` volume read-only (`AYE_GRAFANA_READER_TOKEN_FILE=/run/grafana-reader/token`,
group `10470`), waits for the reader to be healthy, reads the file for every request and once
more after a `401` (retrying only when the file holds another token), and never logs it. It
has no Grafana secret in `.env`. It reads in windows of 6 hours, paging backwards through a window of
more than 1000 changes, and re-reading the last 5 minutes so a change written late is not
missed. The labels
of an instance come from the annotation text Grafana writes, `<title> {<labels>} - <values>`,
and from its `key:value` tags when the text does not parse. The Loki backend would need a
setting on Grafana and Loki on the same host; the annotations need neither.

**An incident** is one alert instance from its first `Alerting` to the next `Normal`: one per
fingerprint, a hash of the rule and the instance labels, so a repeat of the same alert while
it fires joins the open incident. `Pending` that never fires is no incident; `Recovering` and
`Error` keep an incident open. The start is when the alert fired, so the duration is the time
to restore as the [design](autopilot.md) defines it, alert to healthy.

**A drill is no incident.** A state change of an instance labelled `drill="true"`, the
[alert drill](#alert-drill), is read and skipped: no record, no open incident, no downtime or
degraded minutes, no lost requests, no money and no time to restore, so a fleet that runs the
drill monthly keeps its downtime at zero. Each change of a drill to `Alerting` counts in
`ayeops_incidents_drills_total` instead. Only the exact value `true` marks a drill.

| Field | Meaning |
|---|---|
| `service` | the `service` label of a service alert; for a module alert the `module` label, e.g. `node` |
| `services` | the services whose downtime the incident counts for: `service`, and for a host alert every manifest service of its host |
| `modules` | for a host alert the other modules enabled on its host, affected but not counted; empty otherwise |
| `host` | the `host` label of the instance, empty for an alert without one |
| `severity`, `criticality`, `weight` | the alert's severity; the service's criticality and its weight, see below |
| `start`, `end`, `start_ts`, `end_ts`, `duration_seconds` | UTC times in ISO 8601 and Unix seconds |
| `downtime` | the severity is in `downtime_severities` |
| `degraded` | the severity is in `degraded_severities` |
| `night` | the incident started in the night hours |
| `acknowledged` | `true` when the GoAlert alert of the incident was acknowledged, `false` when it had no acknowledgement at the read that closed the incident (an acknowledgement after that does not count), `null` without `oncall`, for a severity GoAlert never gets, or when no GoAlert alert matched; see below |
| `acknowledged_at`, `acknowledged_ts`, `acknowledge_seconds` | the first acknowledgement in UTC ISO 8601 and Unix seconds, and the time to acknowledge from the incident's start, never below 0 |
| `acknowledged_by`, `acknowledged_via` | the person (`null` when GoAlert names nobody) and how: `telegram`, `web`, a contact method, or `api-key` |
| `goalert_alert` | the id of the GoAlert alert the incident was matched to |
| `lost_requests` | the requests the incident cost its services behind the ingress, see below; `null` when none of them is behind the ingress or none could be measured |
| `requests` | per service behind the ingress: `served`, `expected`, `lost` and the `weeks` of baseline, or `lost: null` with a `reason`; for a service priced by `monthly_revenue` also the `traffic` of the four weeks before, see [downtime in money](#downtime-in-money) |
| `cost` | for a downtime incident, per service of `services` with a [`cost`](manifest.md#cost): `basis` (`estimated` or `measured`), `money` and for an estimate `by` (`requests` or `minutes`), or `money: null` with a `reason`; empty otherwise |
| `id`, `fingerprint`, `alert`, `rule_id`, `labels`, `timeline` | identity, the rule title, all labels and the state changes in between (at most 50) |

Each closed incident is appended as one JSON line (`schema: 1`, `source: grafana-annotations`)
to `incidents.jsonl` in the volume `incidents-journal`, next to the agent's cursor in
`state.json`; the record is the draft of the postmortem. Read it with
`docker compose exec incidents-agent cat /tmp/incidents.jsonl`; the [autopilot](#autopilot) on
the same host mounts the volume read-only to label its runs. An open incident lives in the
state until it closes. The agent writes the journal and the state before it moves the cursor,
so a failed write is retried on the next round and a restart never records an incident twice.

**Acknowledgements.** With [`oncall`](#oncall) on the host (both run on the host of
`grafana`), an incident of a severity that reaches GoAlert, `critical` or `page`, gets who
acknowledged it in GoAlert and when. GoAlert `v0.35.0` keeps both only in its alert log, behind
its GraphQL API, and an API key there is bound to one GraphQL document and minted by an admin
session, so the kit cannot generate one ahead. The bridge's setup creates a second key next to
the acknowledge key, `oncall-bridge alert log reader`, whose only allowed document reads alerts
with their log (`alerts(input:) { nodes { alertID status summary details createdAt
recentEvents(input: {limit: 100}) { nodes { timestamp message } } } pageInfo { endCursor
hasNextPage } }`): it can read alerts and the 100 newest entries of each log, and do nothing
else. It stays in the bridge's `setup.json` (mode 0600); the journal holds no GoAlert key, and
mounting the bridge's volume would have handed it the acknowledge key too.

The agent asks the bridge instead: `GET http://oncall-bridge:8080/acks?from=&to=` (Unix
seconds, at most 8 days) with `Authorization: Bearer $AYE_ONCALL_ACKS_SECRET`, a secret made
for this one path (hex, 32 bytes, declared by both modules when both run, so
[`aye secrets gen`](#aye-secrets) makes it) that cannot post an alert or acknowledge anything.
The bridge reads GoAlert with the reader key, 100 alerts a page, and answers for each alert
created in the window its id, creation time, the labels of the label table GoAlert writes into
the details, and the first `Acknowledged` entry of its log: when, by whom and how. GoAlert
writes `Acknowledged by <person> (Web)` for its UI and the contact method for a reply to a
notification; an acknowledgement through an API key has no subject in GoAlert's log, so for its
own Telegram button the bridge names the Telegram user who pressed it (`via: telegram`), which
it keeps for 35 days in its state, and any other key shows as `via: api-key` without a name.

The agent asks once per window of at most 6 hours that a round reads, for the `critical` and
`page` incidents that closed in it and, in the newest window, for the open ones nobody has
acknowledged yet, in windows of at most a week. A GoAlert alert belongs to an incident when its `alertname` label is the incident's rule
title, its `host` and `service` labels, where it has them, equal the incident's, and it was
created between 5 minutes before the incident's start and 1 minute after its end (at most 6
hours after the start); the creation closest to the start wins. A [folded](#oncall) group of
several hosts has no common `host` label, so it matches the incident of each host; a host that
joins a group already open in GoAlert does not page again and gets no acknowledgement of its
own (`null`). Two incidents of one GoAlert alert, two probe URLs of a host, share its
acknowledgement. An acknowledgement seen while the incident is open stays in the state, so a
bridge that is down at the close loses nothing; a failed read sets step `acks` to 0 and the
record is written without it, never later. Without `oncall` the agent asks nothing, has no
`acks` step, and the fields are `null` as before. Incidents that closed before the reader key
existed, or while the bridge was down, keep `null`.

**Criticality.** A service may set `criticality: critical | high | normal | low` in the
[manifest](manifest.md#service); without it a service whose [status mark](manifest.md#status-mark)
is public counts as `high`, any other as `normal`, and so does a module. The dashboard weights
downtime minutes by fixed tier weights:

| `criticality` | Weight of a minute down |
|---|---|
| `critical` | 100 |
| `high` | 10 |
| `normal` | 1 |
| `low` | 0.1 |

Downtime of a service is the union of its downtime incidents, so two alerts firing about the
same outage count its minutes once, and splitting an incident cannot lower it.

**Host outages.** A host that is down takes its services with it, while the alert that says so
(`host-down`, a module alert) names only its module, `node`. The incident of an alert in
`host_alerts` therefore counts against every manifest service with the `host:` of the
instance's `host` label. The union above still holds per service, so a `web` outage inside a
host outage counts its minutes once. The incident itself is still one incident of `node` in
`ayeops_incidents_total` and the time to restore; only the downtime is shared.

An entry with labels matches only an instance that carries all of them. `target-down` fires for
any scrape target (`up == 0`), so the default takes it as a host alert only with `job: node`:
node-exporter not answering means the host itself is unreachable. Any other target down, a
single exporter, is an incident of `metrics`, the module whose rule it is, with the exporter in
its `job` label, and costs no service of the host anything. `target-down` is a `warning`, so
with the defaults the node target adds degraded minutes, not downtime.

The modules enabled on the host get no downtime, degraded minutes or lost requests from a host
alert: they are the kit around the services, and counting each of them at its own weight would
multiply one outage by the number of modules. They still count their own incidents from their
own alerts. The record lists them in `modules`, and
`ayeops_incident_affected_module_minutes_total` counts their minutes inside host alerts, as a
union per module like the downtime, without a weight. A record written before `modules` existed
is attributed by the hosts and `host_alerts` of the current manifest.

**Degraded minutes.** A `warning` says the service works, but not well: slow, near a limit,
without a backup. Its minutes are not downtime and are counted apart, as degraded minutes, the
same way: the union per service of the incidents in `degraded_severities`, host alerts shared
with the manifest services of the host. A service that is down and degraded at once has the
minutes in both; the two are separate measures, not parts of one sum.

**Lost requests** need no input. Traefik of the [ingress](#ingress) (`traefik:v3.7.20`) counts
every answer of a route in `traefik_service_requests_total{service="<route>@file", code}`
(service labels are on by default in Traefik 3, router labels are not); the `metrics` module
scrapes it with the `host` label of its host. A route targets a compose service a module
renders, so it counts for that module, or for the manifest service of that name on the host.
When an incident closes, the agent asks VictoriaMetrics on its own host
(`http://victoriametrics:8428`, no credentials) once for all its services behind the ingress:
the successful answers (`code=~"[123].."`) in the incident's window, `increase(...[<duration>])`
at its end, and the same window `offset 1w` to `offset 4w`, the same minutes of the week. The
expected count is the **median** of the weeks that have data, not the mean: with four weeks, one
week that had its own outage or a campaign spike would move a mean by a quarter of its
difference and leaves the median close to a normal week. `lost` is expected minus served, never
below 0. It is `null`, not 0, when the incident is shorter than one scrape interval of the
ingress host (there is no sample inside it), when no week of the baseline has data (a new route,
or a retention under four weeks), or when the query fails; no data during the incident itself
counts as nothing served, since Traefik down serves nothing. The query runs when the close is
read, a minute or so after the end, so the last scrape is usually in. A host alert measures every
routed manifest service of its host, not the routes of its modules. A
[flow baseline](#flow-baselines) alerts on the same median while a flow is low, before anyone
opens an incident.
`ayeops_incident_lost_requests_total` sums the records per service; where incidents of one
service overlap, a later-starting one adds only the share of its lost requests that falls
outside the earlier ones, assuming the loss spread evenly over its window, so the shared minutes
count once.

### Downtime in money

A service with a [`cost`](manifest.md#cost) gets the money its downtime cost, next to the
weighted minutes, for each incident in `downtime_severities`; a host outage prices every
service of its host by that service's own cost. A degraded incident costs no money: a slow
service still earns, and pricing its minutes as full minutes of revenue would overstate them,
so what it lost stays in its lost requests. The design is in
[What downtime costs](autopilot.md#what-downtime-costs); the kit converts no currency, every
figure is in the currency of the manifest's `cost` entries and the dashboards show plain
numbers.

**Estimated**, from `monthly_revenue`, at the close. When the incident's lost requests were
measured (above), the same query also asks for the successful requests of the four weeks
before the incident (`increase(...[4w] offset <duration>s)`), and the money is the revenue of
those four weeks times the share of their requests the incident lost:
`monthly_revenue * 28 days / month * lost / traffic`, a month being a twelfth of 365.25 days.
A minute at the evening peak loses more requests than one at 4 a.m. and so costs more, and an
alert that fired while the requests kept coming costs nothing. Without that share (a service
outside the ingress, a lost count of `null`, no traffic in the four weeks) every minute costs
the same, `monthly_revenue / 43830` (the minutes of a month), times the duration. `by` in the
record says which: `requests` or `minutes`.

**Measured**, from `value_query`, the money per minute the service earns, such as
`sum(rate(shop_paid_amount_total[5m])) * 60`. Some customers come back and pay after the
recovery, so the agent waits two hours after the end, plus a minute for the last scrape, then
asks VictoriaMetrics once: `sum(sum_over_time((<value_query>)[<duration>s:60s]))` over the
incident and over the two hours after it, each also `offset 1w` to `offset 4w`. `earned` is
the incident's own window, `expected` the median of the weeks that have data (the median for
the reason above), `comeback` what the two hours after earned above the median of their own
weeks, never below 0 and 0 when those weeks have no data, and `money` is
`expected - earned - comeback`, never below 0: the loss that did not come back. It is `null`
with a `reason` when the incident is shorter than one minute (one step of the subquery), when
no week has data, or when the query fails; a failed query is not repeated. The record is
written at the close and the journal is append-only, so the record says
`reason: measured two hours after the end, in costs.jsonl`, the wait is kept in `state.json`
(a restart loses nothing), and the result is one line per incident and service in
`costs.jsonl` next to the journal: `schema`, the record's `id`, `service`, `basis`, `start_ts`,
`end_ts`, `earned`, `expected`, `comeback`, `money` and `weeks`, or `money: null` and a
`reason`. A line that appears twice counts once.

`ayeops_incident_cost_total` sums the money per service and basis, closed incidents only, with
overlapping incidents of one service sharing their minutes as the lost requests do;
`ayeops_incident_priced_total` counts the incidents that got a figure, so the dashboard
divides the two for the cost per incident. Every incident's own figure is in its record and
its line.

Metrics (job `incidents`; the `host` label is the host that scrapes the agent, so the incident's
own host is `alert_host`):

| Metric | Labels | Meaning |
|---|---|---|
| `ayeops_incidents_total` | `service`, `severity`, `criticality` | incidents, open ones included |
| `ayeops_incidents_night_total` | `service`, `severity` | incidents that started at night |
| `ayeops_incidents_open` | `service`, `severity`, `alert_host` | incidents open now |
| `ayeops_incident_restore_seconds` | `service`, `severity` | histogram of the time to restore of closed incidents, buckets 1m to 1d |
| `ayeops_incident_acknowledge_seconds` | `criticality`, `period` (`day`, `night`) | with `oncall`: histogram of the time to acknowledge of closed incidents, buckets 30s to 12h; `night` is the night hours above |
| `ayeops_incidents_unacknowledged_total` | `criticality`, `period` | with `oncall`: closed incidents whose GoAlert alert had no acknowledgement when the incident closed, resolved without a person |
| `ayeops_incident_downtime_minutes_total` | `service`, `criticality` | minutes down, growing while an incident is open up to the last read; never lower than before, even across restarts, so a close written late does not look like a counter reset |
| `ayeops_incident_degraded_minutes_total` | `service`, `criticality` | minutes degraded, kept like the downtime minutes |
| `ayeops_incident_affected_module_minutes_total` | `module`, `kind` (`downtime`, `degraded`) | minutes a module of the host spent inside host alerts of that kind, unweighted, kept like the downtime minutes |
| `ayeops_service_criticality_weight` | `service`, `criticality` | the tier weight, for `* on (service) group_left` |
| `ayeops_incidents_step_success` | `step` (`read`, `journal`, with `oncall` `acks`) | 1 when the last read of Grafana, write of the journal or read of the acknowledgements worked |
| `ayeops_incidents_last_round_timestamp_seconds`, `ayeops_incidents_last_sync_timestamp_seconds` | | the last round, and the last one that got through |
| `ayeops_incidents_journal_records`, `ayeops_incidents_transitions_total` | | records in the journal, state changes read |
| `ayeops_incidents_drills_total` | | state changes of a drill to `Alerting`, read and kept out of the journal; never lower than before |
| `ayeops_incident_lost_requests_total` | `service`, `criticality` | lost requests of closed incidents, for services behind the ingress; never lower than before |
| `ayeops_incidents_request_queries_total` | `result` (`ok`, `error`) | queries for lost requests and how they ended |
| `ayeops_incidents_ack_reads_total` | `result` (`ok`, `error`) | with `oncall`: reads of the acknowledgements from the bridge |
| `ayeops_incident_cost_total` | `service`, `criticality`, `basis` (`estimated`, `measured`) | money downtime cost, for services with a `cost`, see [downtime in money](#downtime-in-money); never lower than before |
| `ayeops_incident_priced_total` | `service`, `criticality`, `basis` | incidents that got a money figure |
| `ayeops_service_cost_basis` | `service`, `basis` (`estimated`, `measured`, `tier only`) | 1 for each manifest service: how a minute of its downtime is priced |
| `ayeops_incidents_cost_pending` | | measurements of a `value_query` waiting for the two hours after their incident |
| `ayeops_incidents_value_queries_total` | `result` (`ok`, `error`) | with a `cost` in the manifest: queries of a `value_query` and how they ended |

The `AyeOps / Incidents` dashboard shows the weighted downtime in the range and per week by
service (the north star in tier units), raw downtime minutes, degraded minutes in the range
and per week by service, lost requests in the range and per service, the money downtime cost
in the range by basis, per week by service and per service with how it is priced, the priced
incidents and the cost per incident, the modules affected by
host outages (minutes, unweighted), incidents per service, open incidents, night incidents, the
median, 90th percentile and per-service mean time to restore, with `oncall` next to it the
median and 90th percentile time to acknowledge, its median per criticality by day and night
and the incidents closed without an acknowledgement, the weights, the agent itself,
and, when the [autopilot](#autopilot) is enabled, the hit rate of its hypotheses. Alerts: `incidents-failing` (a step failing for 10 minutes),
`incidents-stale` (no round for 10 minutes, or no metrics), and `target-down`. With the
journal, `AyeOps / Reliability` shows the downtime cost per service over 30 days.

## status

The reporter of the [status page](status.md): the stack side of `POST /api/push`. One stdlib
Python script on `python:3.13.18-alpine3.25` (48 MB limit, read-only, no published port) on the
host of `grafana`, which it requires. Once a minute it reads the alert rules and the silences of
that Grafana, turns them into the state of every public component that waits for pushes and posts
them, signed, to `https://<status_page.hostname>/api/push`.

```yaml
hosts:
  central:
    modules:
      status: {}
```

| Setting | Default | Meaning |
|---|---|---|
| `interval` | `1m` | `1m` or `2m` between pushes; both stay inside the Worker's 5 minute silence threshold, `2m` halves the D1 writes of the pushes |
| `timeout` | `10s` | per request to Grafana and to the Worker, `1s` to `20s` |

`aye check` refuses the module without `status_page.hostname`, and when no public component
waits for pushes (every one has a `probe`), since the reporter would have nothing to send (rule
`status-reporter`).

**What it pushes.** A component waits for pushes when at least one of its services has no
`probe`; it is fed from the alerts of all its services, matched by the `service` label every
service rule carries. Grafana evaluates those rules, so `for`, no data and query errors work as
for the notifications:

| Grafana says | State |
|---|---|
| a `critical` (or `page`) alert of a service is firing | `outage` |
| a `warning` alert is firing | `degraded` |
| an alert fires because its query returned no data or failed, or a service has no rule loaded | `no_data` |
| nothing fires, pending alerts and `info` alerts included | `operational` |
| the rules or the silences could not be read | `no_data` for every component |

A component takes the worst state of its services, ranked `outage` > `degraded` > `no_data` >
`operational`. The body is the compact JSON of the [push contract](status.md#push-contract)
with the components in manifest order; service names never leave the host.

**Maintenance.** An active Grafana silence with a matcher on the label `maintenance` and a
positive matcher on `service` puts the services it names into maintenance, for example the
matchers `service = api` and `maintenance =~ .*` (the second matches every alert, since no alert
carries that label, so the silence still silences the service). A component shows `maintenance`
while all its services are in maintenance; otherwise the services outside the silence decide.
A silence without a `maintenance` matcher only mutes notifications and changes nothing on the
page.

**Retries.** A push that fails on the network, with `429` or with a `5xx` is sent again after 2
and then 4 seconds, at most three attempts, and never when the attempt could not finish within
the interval; the same body is resent, which the Worker treats as a replay. Any other answer
(`400`, `401`, `413`, `422`) is not retried: a wrong secret or an unknown component does not heal
by itself. The next round builds a new push either way.

Secrets in `.env`: `AYE_STATUS_PUSH_SECRET`, the tenant secret the Worker verifies, which
[`aye status deploy`](status.md#deploy) sets in D1 from a variable of the same name. The
reporter has no Grafana user or password: it reads Grafana over the compose network with the
`Viewer` token of the
[`grafana-reader`](#grafana-reader), mounted read-only from the `grafana-reader` volume
(`AYE_GRAFANA_READER_TOKEN_FILE=/run/grafana-reader/token`, group `10470`), and it waits for the
reader to be healthy. It reads the file for every request and once more after a `401`, retrying
only when the file holds another token, so a rotation needs no restart; the token is never
logged. A missing or unreadable file is a failed read like any other.

Metrics on `status-reporter:9136` (job `status-reporter`): `ayeops_status_push_success` (the
last push was accepted), `ayeops_status_last_push_timestamp_seconds` (the last accepted push;
the start time until then), `ayeops_status_pushes_total`,
`ayeops_status_push_failures_total{reason}` with `reason` `transient` (all attempts failed) or
`refused`, `ayeops_status_query_success`, `ayeops_status_component{component,state}` (1 for the
state of the last push), `ayeops_status_notices_ok` (whether Telegram accepts the notices of the
Worker, from its answer to the last accepted push; absent without `status_page.notify`) and
`ayeops_status_last_round_timestamp_seconds`. Alerts:
`status-push-failing` (no accepted push for 5 minutes, which is when the page turns to no data;
it also fires when the metrics are gone), `status-query-failing` (Grafana unreadable for 5
minutes), `status-notices-failing` (Telegram refuses the bot or the chat of the
[status page notices](status.md#notices), or has not been reached for 3 hours) and `target-down`.
`/health` answers 503 once rounds stop. The log has one JSON line per change of the pushed
states, per failed push, per change of the notices and per change of the Grafana read, not one
per minute.

## autopilot

Level 1 of the [autopilot](autopilot.md), in shadow mode: for every critical alert it writes
down, within about a minute, what it thinks broke and what would test it, and it does nothing
else. No action runs, nobody is messaged (unless `post_verdict` is set), and every run lands in
a journal, so the hit rate of its hypotheses can be measured against what the person on call
actually did before any action class is ever switched on. One stdlib Python agent
(`autopilot`, `python:3.13.18-alpine3.25`) on the host of `grafana`, without a published port.

```yaml
hosts:
  central:
    modules:
      autopilot:
        critical_services: [web]
        timezone: Europe/Kyiv
```

| Setting | Default | Meaning |
|---|---|---|
| `runner` | `api` | `api`: the Anthropic Messages API over HTTPS; `claude-code`: `claude -p`, see below; `none`: no model, each run's dossier is only collected, masked and kept, see [Without a model](autopilot.md#what-leaves-your-host) |
| `auth` | `api_key` | `api_key` (`AYE_AUTOPILOT_API_KEY`) or `subscription` (`AYE_AUTOPILOT_OAUTH_TOKEN` from `claude setup-token`, `runner: claude-code` only) |
| `claude_binary` | none | host path of the `claude` binary, required with `runner: claude-code` |
| `model` | `claude-sonnet-5-5` | the diagnosis, effort `medium` |
| `escalation_model` | `claude-opus-5-5` | effort `high`, for an alert of a service in `critical_services`, or the same alert again within 24 hours |
| `critical_services` | `[]` | manifest services whose alerts go to the escalation model at once |
| `lookback_minutes` | `60` | how far back the dossier reads metrics and logs before the alert |
| `dossier_tokens` | `4000` | the cap of the dossier, about four characters a token |
| `run_usd`, `run_seconds` | `0.5`, `180` | the dollar and wall-time cap of one run |
| `runs_per_hour` | `4` | runs started in any hour |
| `day_usd` | `3` | spend per day, from midnight in `timezone` |
| `night_usd` | `2` | spend for the whole of `quiet_hours` |
| `quiet_hours` | `23:00` to `08:00` | `start`, `end`; `null` drops the night cap |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | for the day and the night |
| `post_verdict` | `false` | also post the verdict, silently, to the chat of the [oncall](#oncall) module on the same host |
| `mask` | `[]` | extra Python regular expressions masked as `[masked:custom]` (only the first group when there is one) before anything leaves the host |
| `mask_env` | `[]` | variables of this host's `.env` whose values the agent gets only to mask them |
| `mode` | `shadow` | `act` switches on the [first slice of level 2](autopilot.md#level-2-first-slice-restart-a-container), see [Act mode](#act-mode) |
| `actions` | `{}` | per cause class, the actions that may run and when a person confirms: `{container-down: {restart-container: {confirm: always}}}`; `confirm` is `always` (default), `degraded` or `never` |
| `actions_per_hour`, `actions_per_day` | `1`, `3` | actions per service; the reconciler's executor enforces the same numbers |
| `health_window_seconds` | `90` | how long the agent watches the service after an action |
| `confirm_minutes` | `10` | how long a confirmation waits |
| `confirm_bot`, `confirm_users` | `false`, `[]` | a second Telegram bot (`AYE_AUTOPILOT_TELEGRAM_TOKEN`) for the Confirm button, and the Telegram user ids whose press counts |
| `hit_rate_floor`, `hit_rate_min_runs` | `0.8`, `10` | the rank-1 hit rate and precision a class needs, over at least that many labelled runs each, before it acts |

**Trigger.** The render adds an `autopilot` webhook contact point
(`http://autopilot:8080/grafana`, `Authorization: Bearer $AYE_AUTOPILOT_WEBHOOK_SECRET`) and a
first child route `severity=~"critical|page"` with `continue: true` and `group_wait: 0s`, so the
autopilot gets the alert the moment Grafana fires it, without the 30 seconds of grouping, and
the oncall and ops routes after it get it as before. A webhook needs no glue: Grafana's payload
carries the labels, the firing values, the fingerprint and the rule uid (from `generatorURL`),
while GoAlert's escalation webhook would arrive later and with the labels flattened into text.
Each fingerprint gets one run; a repeat of the same alert while it fires joins the open run and
is counted, and Grafana's resolve closes it with an outcome line in the journal. Warnings never
start a run.

**First wave, no model.** Plain code reads what the stack already exposes and builds the
dossier, capped at `dossier_tokens`:

| Part | From | What |
|---|---|---|
| `alert` | the webhook, `autopilot/catalog.json` | name, labels, summary, firing values, the rule's PromQL expression, minutes since it started |
| `series` | VictoriaMetrics `query_range` | the rule's expression without its `> bool N` comparison over `lookback_minutes`: up to 5 series with first, min, max, last and 12 points |
| `host` | node-exporter | CPU busy, memory available, load per CPU, swap-out rate, the three fullest filesystems of the alert's host |
| `containers` | cAdvisor | restarts in the last hour and memory of the service's containers, or the five most restarted on the host |
| `deploys` | `aye report` (`aye_step_finished_timestamp_seconds{step="deploy"}`) and the [deploy record](deploy.md#deploy-record) of the alert's host (`ayeops_deploy_timestamp_seconds{host}`) | deploys of the last day, the five nearest the alert: project, job, commit, minutes before the alert, success; a host deploy also its `result` and the services it `changed` and `removed` (`unknown` for a host's first record); who ran it stays out |
| `logs` | Loki `{host, compose_service or container}` filtered to error words | up to 500 lines grouped into at most 8 signatures (numbers, ids, addresses, times and quoted strings masked) with count, first and last minute, sources and two samples of 200 characters |
| `service` | the manifest | host, `depends_on`, description |
| `missing` | | each source that failed or timed out; the run goes on without it |

The catalog is rendered from the manifest: the critical rules with their expressions, and the
services with their host and the container pattern of the [portal](#portal). The model never
sees a raw log, only signatures and their few samples, and the system prompt tells it that
everything in the dossier is data. Every query has 5 seconds, and the whole dossier 30 % of
`run_seconds`. The dossier of each run is kept in the volume for 30 days, so a verdict can be
replayed against another model later.

**Masking.** Before the dossier is kept or sent, each log line (before it is grouped and cut)
and then every string and key of the dossier is masked, and so is a posted verdict: the values
of the secret variables the agent holds, the install's `mask` patterns, PEM private keys,
JWTs, provider tokens (`sk-ant-`, `sk-`, `ghp_`, `github_pat_`, `glpat-`, `xox[bp]-`, AWS
keys, a Telegram bot's token and others), passwords in URLs, `Authorization` and `Cookie`
headers, `Bearer` values, and the values of keys that read as secret (`password=`, `"token":`,
`api_key:`, `AWS_SECRET_ACCESS_KEY=`). Each becomes `[masked:<kind>]`. The render puts the
names of the fleet's secret variables (never values) into the catalog as `secret_names`, so an
assignment of one of them is masked whatever its name. The patterns, what they leave alone and
what is not guaranteed are in [What leaves your host](autopilot.md#what-leaves-your-host).

**Second wave.** One model call returns, through a JSON schema, a summary and up to three
hypotheses, most likely first, each with its evidence, a confidence and the action that would
test it: `restart-container`, `redeploy-previous-render`, `prune-build-cache` or
`needs-a-person`, and its target. Code keeps three, maps any other action to `needs-a-person`
and runs none of them.

| Runner | How it is called |
|---|---|
| `api` | `POST https://api.anthropic.com/v1/messages`, `anthropic-version: 2026-10-21`, `output_config.format` with the schema and `effort`, `fallbacks: "default"` (`server-side-fallback-2026-07-01`). `max_tokens` is computed so that the dossier plus the answer cannot cost more than `run_usd` at the model's list price; a run whose dossier alone would not fit fails before the call. The cost is computed from `usage` at the price of the model that answered. |
| `claude-code` | `claude -p --tools "" --strict-mcp-config --permission-mode dontAsk --output-format json --json-schema <schema> --model <model> --max-budget-usd <run_usd> --max-turns 3 --system-prompt <prompt>`, the dossier on stdin, in a new empty working directory with an empty `HOME` that is deleted after the run, so no project settings, hooks or `.mcp.json` load. No built-in tool and no MCP server: the model has nothing to call. The cost is Claude Code's `total_cost_usd`. With `auth: subscription` the process gets `CLAUDE_CODE_OAUTH_TOKEN` and no API key. The image is `python:3.13.18-slim` (Debian trixie, glibc), and the binary is the host's, mounted read-only. That image has no BusyBox `wget`, so its healthcheck asks `/health` with Python's `urllib` (about 2 s of the 10 s timeout at the default 0.25 CPU); on the alpine image of the other runners it is `wget`. |

Neither runner retries. A refusal, a cut-off answer, a timeout or an HTTP error is a failed run.

**Spend limits.** Enforced in the agent's code before a run starts: a run that would cross a cap
does not start and is journaled as `skipped` with `reason: cap:<cap>`. A starting run reserves
`run_usd` against the caps and settles at its real cost when it ends, so parallel runs cannot
cross a cap together. A failed run counts at the cost it reported (a refusal, Claude Code's
`error_max_budget_usd`), at nothing when the provider refused the request with an HTTP error,
and at the full `run_usd` when it timed out, because what it spent is unknown. Spend is rebuilt
from the journal at start, so a restart resets nothing.

| Cap | Default |
|---|---|
| one run | `run_usd` 0.50 USD, `run_seconds` 180 s, no tool calls (the model gets no tools) |
| alert storm | one run per fingerprint, `runs_per_hour` 4 |
| quiet hours | `night_usd` 2 USD for the whole night |
| day | `day_usd` 3 USD |
| month | the provider budget and alerts of [ai-usage](#ai-usage) |

**The journal.** `/tmp/journal.jsonl` in the `autopilot-state` volume, one JSON line per run:

| Field | Meaning |
|---|---|
| `run`, `fingerprint`, `alertname`, `severity`, `labels`, `rule_uid` | which alert |
| `mode`, `status`, `reason` | `shadow`; `ok`, `failed` or `skipped`; the stage and error, or the cap |
| `alert_at`, `received_at`, `dossier_at`, `verdict_at` | the timeline, UTC with milliseconds |
| `first_answer_seconds` | from the start of the alert to the verdict |
| `runner`, `model`, `effort`, `turns` | how it was answered |
| `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_usd` | what it cost |
| `dossier_tokens`, `dossier_missing` | size of the dossier and the sources it lacked |
| `summary`, `hypotheses` | the verdict: `rank`, `cause`, `cause_class`, `confidence`, `evidence`, `action`, `target` |
| `posted` | whether the verdict went to the on-call chat |
| `masked` | how many values were masked in the run, per kind (`env`, `jwt`, `token`, ...); never a value or a hash |

`cause_class` makes a hypothesis comparable by code: `container-down` (crashed, hangs, leaks
memory or did not start), `bad-change` (a deploy or config change), `disk-full`, `host-down`,
`dependency-down`, `cert-or-dns` or `other`. The schema asks the model for it; an unknown class,
and every hypothesis of a journal written before the field existed, takes the class of its
action (`restart-container` is `container-down`, `redeploy-previous-render` is `bad-change`,
`prune-build-cache` is `disk-full`, `needs-a-person` is `other`).

After a run come outcome lines (`"kind": "outcome"`): one when the alert resolves
(`resolved_at`, `minutes_to_resolve`, `repeats`; with `"from": "incidents"` when the
[incident journal](#incidents) closed it, see below), and one per verdict a person gives
(`recorded_at`, `matched_rank`, `cause_class`, `target`, `note`). Then one label line
(`"kind": "label"`) per run with hypotheses: `source`, `fix` (`cause_class`, `targets`, `exact`,
`evidence`), `matched_rank`, or `source: none` with `reason`, and `acknowledged` (`at`, `by`,
`via`, `seconds`) when a person acknowledged the incident in GoAlert.

**Hit rate.** Shadow mode exists to measure it: after an incident, which hypothesis matched what
actually fixed it, and at which rank. Every minute the agent looks at the runs that have
hypotheses and no label yet. A run is labelled 5 minutes after its alert resolved, so the
reconciler's metrics and logs of the last minutes are in; the resolve is Grafana's webhook, or,
when that never came (the agent was down or restarted), the end of the run's incident in the
journal of the [incidents](#incidents) module: the same alert title, the same `host` and
`service` labels, started within 2 minutes of the run's alert. What fixed it, first match wins:

| Source | Signal | The fix |
|---|---|---|
| a person | a verdict, see below | as given; it wins over any label, before or after it |
| `reconciler` | `increase(ayeops_reconciler_successes_total{host}[...])` from VictoriaMetrics over the alert, from 5 minutes before it to its resolve, and with [logs](#logs) the reconciler's own `attempt` lines with `success: true` from Loki | `container-down` on the containers it started (`exact`), or on its compose projects when Loki has no line |
| `deploy` | the [deploy record](deploy.md#deploy-record) of the run's host from VictoriaMetrics: the last `aye deploy` with `result="ok"` whose `docker compose up` returned between the alert and 2 minutes after its resolve and that changed or removed a service, or whose changes are unknown (the host's first record) | `bad-change` on the services it changed and removed (`exact`), or on the class alone when they are unknown |
| `incidents` | a host alert in the incident journal (a record with `modules`, such as `host-down`) on the run's host that ended between 5 minutes before the alert and 5 minutes after its resolve; the run's own incident does not count | `host-down` on the host |
| `none` | nothing of the above (`reason: no-signal`, or `reason: acknowledged` when a person acknowledged the incident in GoAlert), or no resolve within two days (`reason: unresolved`) | none; the run is unexplained, not a miss |

A hypothesis matches when its `cause_class` is the class of the fix and, for an `exact` fix,
its `target` names one of the fix's targets on whole parts of the name: `web` matches
`acme-apps-web-1`, `we` and `web-2` do not. `matched_rank` is the rank of the first one that
matches, `0` when none does. A deploy before the alert is no fix: it may be the cause, and it
reaches the model through the dossier, but only what ended the incident labels it. The record is
written once the deploy has waited for its containers' health, so an alert that fires during that
wait gets a dossier without the deploy, and a deploy still waiting when its run is labelled, 5
minutes after the resolve, labels nothing. The labeller
only reads: VictoriaMetrics, Loki and the incident journal, which the render mounts read-only (`incidents-journal:/incidents:ro`) when incidents
runs on the same host; it writes its own journal and messages nobody.

A person gives a verdict through the agent's authenticated `/outcome` endpoint, from the host:

```sh
docker compose exec autopilot python -I /app/autopilot.py runs [how many]
docker compose exec autopilot python -I /app/autopilot.py outcome <run> <rank> [--cause <class>] [--target <name>] [what was done]
```

`runs` prints the last runs (20 by default), one JSON line each, with their hypotheses and
label. `<rank>` is the hypothesis that matched what fixed it, `0` when none did; `--cause` is
the class of what really fixed it, needed only for `0`, since a rank takes the class of its
hypothesis. A posted verdict ends with its run id.

The hit rate comes from the journal and survives restarts:
`ayeops_autopilot_hit_rate{cause,rank}` is the share of labelled runs whose matching hypothesis
had at most that rank, per class of the fix and for `cause="all"`;
`ayeops_autopilot_labelled_runs{alertname,cause,matched,source}` counts them (`matched` `1` to
`3` or `none`), `ayeops_autopilot_unexplained_runs{alertname,reason}` the runs no signal
explains, and `ayeops_autopilot_label_pending` the runs still waiting. The `AyeOps / Incidents` dashboard shows them in its `Autopilot hypotheses` row
when the autopilot is enabled. An action class is switched on only when its measured hit rate
earns it. A run whose action left its service healthy is labelled `source: autopilot`, as
`container-down` on the service and the containers the executor restarted.

### Act mode

`mode: act` lets plain code restart the container of the first hypothesis when the manifest
allows its class, through an executor in the [reconciler](#reconciler) of the same host. The
design, the refusal rules and the trust model are in
[the autopilot doc](autopilot.md#level-2-first-slice-restart-a-container); what the render
does:

- the agent gets its policy (`AYE_AUTOPILOT_MODE`, `_HOST`, `_ACTIONS`, the limits, the gate),
  `AYE_AUTOPILOT_EXECUTOR_SECRET`, the oncall bot's token and chat for the reports, and the
  `autopilot-executor` volume read-only; it gets no Docker socket and no new capability;
- the reconciler gets the same secret, the volume read-write and `AYE_RECONCILER_ACTIONS`: the
  actions, the rate limits and the targets, which are the services of the manifest on the host
  in exactly one compose project it declares, never the kit's own;
- the catalog gives each service its external probes and, on the agent's host, its compose
  project and service;
- `aye secrets` generates `AYE_AUTOPILOT_EXECUTOR_SECRET`; `confirm_bot` needs
  `AYE_AUTOPILOT_TELEGRAM_TOKEN`, a second bot in the on-call chat.

Shadow mode renders none of it. `aye check` (rule `autopilot-act`) refuses an unknown cause
class, an action that stays a proposal (`redeploy-previous-render`, `prune-build-cache`,
`needs-a-person`) or that does not exist, `confirm_bot` without `confirm_users`, and act mode
without `actions`, without the reconciler or with its `dry_run`, or without oncall on the same
host. It warns, for each allowed class, what may run and under which gate, on `confirm: never`,
and which services of other hosts stay proposals.

The journal gets action lines (`"kind": "action"`): `refused` with `reason`, `pending`,
`confirmed` with `by`, `expired`, `cancelled`, and the result, `done` or `failed`, with
`sent_at`, `before`, `after`, `restarted` and `errors` from the executor, `healthy`,
`healthy_after_seconds`, `window_seconds` and `evidence`, the kept dossier. Pause and resume are
control lines (`"kind": "control"`). Commands, from the host:

```sh
docker compose exec autopilot python -I /app/autopilot.py confirm <run> [action]
docker compose exec autopilot python -I /app/autopilot.py pause [reason]
docker compose exec autopilot python -I /app/autopilot.py resume
```

Metrics: `ayeops_autopilot_actions_total{cause,action,result}` (`healthy`, `unhealthy`,
`failed`), `ayeops_autopilot_actions_refused_total{cause,reason}`,
`ayeops_autopilot_executor_failures_total{reason}` (`unreachable`, `refused`),
`ayeops_autopilot_confirmations_total{result}` (`confirmed`, `denied`, `expired`, `cancelled`),
`ayeops_autopilot_confirmations_pending` and `ayeops_autopilot_paused`, in the `Autopilot
actions` row of `AyeOps / Incidents`. Alerts: `autopilot-action-unhealthy` (an action failed or
left its service unhealthy) and `autopilot-executor-failing` (the executor refused or did not
answer); without act mode the metrics are absent and both stay quiet.

**Posting the verdict.** With `post_verdict: true` the agent sends one silent message
(`disable_notification`) with the summary and the hypotheses to `person.telegram_chat_id` of
the oncall module through its bot (`AYE_ONCALL_TELEGRAM_TOKEN`; sending does not conflict with
the bridge's polling). `aye check` refuses it without oncall on the same host (rule
`autopilot-verdict`).

Secrets in `.env`: `AYE_AUTOPILOT_WEBHOOK_SECRET` (Grafana gets it too), and
`AYE_AUTOPILOT_API_KEY` or, with `auth: subscription`, `AYE_AUTOPILOT_OAUTH_TOKEN`; with
`runner: none` neither. They are read from the environment only, sent only in the provider's
own header and never written to the journal, the logs or the metrics, and their values are
masked in every dossier. When the log server is another host with
[`ingest_auth`](#authenticated-logs), the agent also gets `AYE_LOGS_READ_TOKEN`, a copy of its
`AYE_LOGS_QUERY_TOKEN`: it can query every log line of the fleet, is sent to that server only and
is masked the same way. `aye check` refuses `alerting.contact: none`
(`autopilot-contact`), `runner: claude-code` without `claude_binary` and `auth: subscription`
without it (`autopilot-runner`), a `day_usd` or `night_usd` below `run_usd`
(`autopilot-caps`), and a `mask` pattern that does not compile or matches the empty string or
a `mask_env` entry that is one of the agent's own variables (`autopilot-mask`).

Metrics (job `autopilot`): `ayeops_autopilot_runs_total{status}`,
`ayeops_autopilot_skipped_total{cap}`, `ayeops_autopilot_cap_reached{cap}`,
`ayeops_autopilot_answer_seconds_sum`/`_count` and `ayeops_autopilot_last_answer_seconds` (time
to first answer), `ayeops_autopilot_dossier_seconds_sum`/`_count`,
`ayeops_autopilot_cost_usd_total{model}`, `ayeops_autopilot_tokens_total{model,kind}`,
`ayeops_autopilot_spend_day_usd`, `ayeops_autopilot_spend_night_usd`,
`ayeops_autopilot_runs_last_hour`, `ayeops_autopilot_outcomes_total{matched}`,
`ayeops_autopilot_hit_rate{cause,rank}`,
`ayeops_autopilot_labelled_runs{alertname,cause,matched,source}`,
`ayeops_autopilot_unexplained_runs{alertname,reason}`,
`ayeops_autopilot_label_pending`, `ayeops_autopilot_open_runs`, `ayeops_autopilot_joined_total`,
`ayeops_autopilot_masked_total{kind}`,
`ayeops_autopilot_failures_total{stage}` (`dossier`, `model`, `post`, `journal`, `webhook`,
`label`, `act`, `telegram`),
`ayeops_autopilot_webhooks_total`, `ayeops_autopilot_mode{mode}`, and the act-mode metrics
above. Alerts: `target-down` (the agent is down), `autopilot-failing` (a run failed in the last
hour), `autopilot-cap-reached` (a cap stops the runs until it resets), and the two of act mode.

## grafana

Grafana `13.2.9`. Requires `metrics` with `role: server` on the same host, and runs on at most
one host.

| Setting | Default | Meaning |
|---|---|---|
| `root_url` | none | `GF_SERVER_ROOT_URL`; with `auth` on the host it defaults to the route that targets `grafana:3000` |
| `dashboards` | none | a directory, relative to the manifest, whose `*.json` dashboards go into a folder named after `project`, next to the `AyeOps` folder |
| `datasources` | `[]` | extra datasources for those dashboards, see below |
| `locale` | `portal.locale` | language of the titles and legends of the AyeOps dashboards, `en` or `uk` |
| `drill` | none | `{at, day, every, severity}`: the [alert drill](#alert-drill), `at` (`HH:MM`, UTC) is required, `day` defaults to `mon`, `every` to `month` (`week` or `month`), `severity` to `warning` |

Provisioned: the VictoriaMetrics datasource (uid `victoriametrics`), the dashboards and alert
rules of every module enabled on any host plus the alerts of your services and, with
[`duties`](manifest.md#duties), the rule `duty-overdue` in a group `duties`, and with
`alerting.contact: telegram` a Telegram contact point and the default notification policy.
With `alerting.contact: email` the contact point is an `email` one that sends to
`alerting.emails`; with `alerting.contact: slack` a `slack` one that posts to the incoming
webhook in `AYE_SLACK_WEBHOOK_URL` ([Slack](manifest.md#slack)). All three carry a link to the dashboard panel of the alert, see
[alerts](#modules); the links point at `root_url`, so without one they lead to Grafana's
`localhost`. With [`mail`](manifest.md#mail) Grafana sends through that relay
(`GF_SMTP_*`; `tls: starttls` becomes `GF_SMTP_STARTTLS_POLICY=MandatoryStartTLS`, `tls` and
`none` become `NoStartTLS`, and Grafana itself speaks TLS from the start on port 465).
Grafana expands `$VAR` in provisioning files, so the renderer writes `$` in rule expressions and
summaries as `$$`.

**Notification grouping.** A fleet of a hundred hosts must not send a hundred messages when a
rack loses power. Every rule carries a templated label `scope`: the host's `group` when its
series has one, else its `host`, else none
(`{{ if $labels.group }}{{ $labels.group }}{{ else if $labels.host }}{{ $labels.host }}{{ end }}`;
Grafana `13.2.9` expands label templates per alert instance and drops a label whose value comes
out empty). The notification policy groups by `grafana_folder`, `alertname` and `scope`, not by
`host`: 14 of 20 workers going down is one notification of the group `workers`, a host without
a group still gets its own, and an alert without a host groups by its name alone. The
`duty-overdue` rule sets `scope` to the duty's name instead, so each late duty is a notification
of its own with its summary. Grafana's
defaults hold: it waits 30 seconds after the first alert of a group, sends what joined later
after 5 minutes, and repeats an unchanged group every 4 hours. `scope` is a label of its own
because a rule label wins over a query label of the same name in Grafana, so a rule label
`group` would overwrite the host's group. A notification with more than one alert reads, in
Telegram:

```text
🔴 14 x Host down · workers · runbook · dashboard
worker-01, worker-02, worker-03, ...
```

with the hosts of the firing alerts (their `instance` for an alert without a host), or each
alert's summary when they all are on one host (two full disks of one host name their mount
points), and a `✅ 3 x Host down` part for the alerts that resolved since. A single alert reads
as before. Telegram refuses a whole message over one stray `<`, so alert names, scopes,
summaries, host names and link addresses are escaped (`&`, `<`, `>` and `"`) and a title may read
`Free disk < 10 %`. Grafana cuts a Telegram message at 4096 characters; the template keeps below
that, so the cut never lands inside a tag: a group lists 1800 characters of firing hosts or
summaries, about 150 host names, and 600 of resolved ones, and a single alert shows 2400
characters of its summary. A Slack
message has the same lines with Slack links (`<url|runbook>`) instead of HTML and `&`, `<` and
`>` escaped in alert names, scopes, summaries and host names; its title is the mark, the alert name and, for
a group, the scope (`🔴 Host down · workers`), and links to the alert rule. Slack collapses a text
of more than 700 characters or 5 lines behind "Show more". The email
contact point uses Grafana's default template, which already lists every alert of the group;
[oncall](#oncall) folds the group into one GoAlert alert.

**A down host holds back its other alerts.** With [node](#node) on some host, every rule but
`host-down` itself, of a module or of a service, is rendered as

```text
(<expr>) unless on (host) (max by (host) (<node up>) == 0) or 0 * (<expr>)
```

where `<node up>` is the freshness `host-down` judges by
(`last_over_time(up{job="node"}[1d]) * (lag(up{job="node"}[1d]) < bool 180)`). While a host has
node series but none fresh and up, its series of the rule keep their labels with the value 0, so
they stay normal instead of paging next to `host-down`: an overloaded host whose scrapes time
out does not add a `target-down` per job, and a dying host does not add the alerts of its last
samples. The `or` branch keeps every series, so a rule whose silence fires (`no_data:
alerting`) does not fire when all its series are held back. An alert already firing on the host
resolves when the host goes down and fires again after it is back if its cause remains. A host
without node, or an alert without a `host` label, is never held back; probes of the host's
services from another host carry the prober's `host` and still page, since users see that
outage.

**Volatile hosts and maintenance windows.** A host's
[`volatile` and `maintenance`](manifest.md#volatile-hosts-and-maintenance-windows) fields
add more guards of the same form, each an `unless` before the `or` branch, so the series stay
at 0 instead of vanishing:

| Rule | Guard |
|---|---|
| `host-down` | `unless on (host) (<volatile hosts>)`: the volatile hosts are left out |
| `host-down`, with [`probes.links`](#links-between-hosts) | also `unless on (host) (label_replace(max by (peer) (<link> unless on (zone) (max by (zone) (<link>) > 0)), "host", "$1", "peer", "(.+)"))` with `<link>` `probe_success{job="blackbox-link", host=~"<probing hosts>"}`: the probed hosts of a zone none of whose probes succeed, by the word of the hosts that declare `links` only |
| `link-down` | none from it; with windows its query drops the peers in an open window, `<link> unless on (peer) (<hosts in a window>)` |
| `host-gone` | none from the hold: it judges the volatile hosts itself, by `<volatile hosts> - on (host) group_left () (max by (host) (max_over_time(<up>[<volatile>]) or ...)) or <volatile hosts>` with `<up>` `up{job="node", host=~"<hosts>"}`, one term per duration; a volatile host that ships to another store is judged by the series seen in the last `<volatile> + 7d` |
| every rule, both of these included, but `duty-overdue` | `unless on (host) (<hosts in a window>)` |
| `duty-overdue` | none, neither from the hold nor from a window: a [duty](manifest.md#duties) is done by a person, not on a host, and its series carry no `host` label, so a host guard could never match them |
| `alert-drill` | none, for the same reason: the [drill](#alert-drill) is about the alert path, not a host |
| a service rule of a service whose `host` is volatile | also `unless on () (max by (host) (<node up of that host over <volatile> + 7d>) == 0)` |
| a service rule of a service whose `host` has windows | also `unless on () (<windows of that host>)` |

A window term is `vector(time() - <offset>) % <period> < <duration>`, in seconds: the period is
a day for a window without `days`, else a week, and the offset is the window's start counted
from the epoch (1970-01-01, a Thursday, 00:00 UTC), one term per day. The remainder is the
time since the window last opened, so a window that crosses midnight or the end of the week
needs no second term, and a host's terms join with `or`. `<windows>` exists only while a window
is open; the query depends on nothing but the clock, so it holds through a restart of Grafana
and a window that opened before the rule was provisioned.

A set of hosts is a MetricsQL template per distinct value and one short call per host, so hosts
that share their windows, through a [profile](manifest.md#profiles) for example, share the terms:

```text
WITH (v1(x) = label_set(<windows>, "host", x), ...) union(v1("web-1"), v1("web-2"), ...)
```

The list stands in every rule, and VictoriaMetrics refuses a query longer than
`-search.maxQueryLen`, 16384 bytes by default; a rule whose query is refused is in error and
its alert never fires. With this form a hundred hosts with the same two windows add about two
kilobytes to a rule. With five weekday windows of its own on each of a hundred hosts the longest
rule reaches 80 kilobytes, so the [metrics](#metrics) module starts the store with
`-search.maxQueryLen=262144`, and `aye check` measures every rendered query against that (rule
`alert-query-length`).

The `on ()` guards make the declared host, not the label of the series, decide for a service:
an HTTP check from the central host of a service on a volatile workstation is held while the
workstation is down or in its window, which the host label alone (the prober's) cannot do. A
host without `node` has no freshness to judge, so `volatile` needs `node` on the host; a window
needs nothing.

Three limits. A rule with `no_data: alerting` whose only series come from a volatile host still
fires as no data once those series have been gone for the lookback (5 minutes): a module whose
silence pages (backups, offsite, objectstore, oncall, status) belongs on a host that stays on.
The guards hold rules, not notifications: an alert that fired before a window opened resolves
when it opens, and fires again after it closes if its cause remains. And the
[status page](status.md) shows the components of a host in its window as operational, since
nothing fires; announce a public maintenance through the status admin API, or a Grafana
silence with a `maintenance` matcher, as before.

Grafana's mute timings were the other way to do windows: a notification policy per host, with
its `mute_time_intervals` and a copy of the autopilot and oncall routes under it. They mute
notifications only, so the alert still fires: the incident journal records it and the status
reporter turns its component into an outage; and a window crossing midnight is two time
intervals. Generated silences would need an
API call on every deploy and go stale when the manifest changes. The guard lives in the rule,
where the hold already is, and every reader of alert state sees the same thing.

The rule query is the least magic of what Grafana `13.2.9` offers. Grafana 13 has inhibition
rules, but only through its App Platform API (`notifications.alerting.grafana.app/v1beta1`,
no UI, no file provisioning, documented for imported Alertmanager configurations), so they
would need an API call on every deploy beside the files of the render. A label that marks held
alerts and a route to a muted policy still needs the same join in every query and changes the
alert's identity when the host goes down. The join is in the rendered `rules.yaml`, visible in
Grafana's rule view, and needs nothing at run time.

Grafana's own dashboards cover the fleet as a whole: `AyeOps / Health` (state, uptime, load,
CPU, memory and the fullest filesystem of every host; alerts firing, rules without data, scrape
targets down and the vmagent queue waiting to be shipped; with `containers` the busiest and
largest containers and their starts; with `reconciler` the containers the manifest does not
declare), `AyeOps / Services` (every scrape target by host and job:
up, a timeline, scrape duration and series, and with `containers` per-container CPU, memory,
traffic and starts) and `AyeOps / Reliability` (30-day availability and minutes down of the
probed URLs and of each host's internet, alerts over time, the age of the last off-site copy and
restore test with `offsite`, of the secrets dump with `secrets`, and with `incidents` the
money downtime cost per service).

The dashboards that pick hosts (`AyeOps / Hosts`, `AyeOps / Services`, `AyeOps / Internet`)
first offer a `Group` picker from the `group` label of the hosts, `All` by default; it narrows
the host picker to the hosts of that group, and `All` keeps the hosts without a group. With
`Group` set and `Host` on `All`, `AyeOps / Services` shows that group's hosts only.

A module dashboard may mark a panel, a row or the whole dashboard with
`"ayeopsRequires": ["module"]` or `["module.setting"]`: the renderer keeps it only when that
module runs, or that setting is set, on at least one host, and drops a row left without panels.
Any string in a module dashboard may be a map by language, `{"en": "...", "uk": "..."}`, and is
rendered in `locale`. Your own dashboards under `dashboards` are copied as they are.

Each entry of `datasources` takes `name` and `uid` (both unique, and not the built-in
`VictoriaMetrics` / `victoriametrics`), `type` (`postgres`, `loki` or `prometheus`) and `url`:
`host:port` for `postgres`, `http(s)://...` for the other two. `postgres` also needs `database`
and takes `tls: true` for `sslmode=require` (default `disable`, for a private network). `user`
plus `password_env` sign in: as the database role for `postgres`, with basic auth for the others.
The password never lands in a rendered file: compose requires the variable named by
`password_env` (`${VAR:?}`), passes it into the Grafana container, and the datasource file reads
it as `${VAR}`. Grafana expands that form once, so a `$` inside the password survives; the
`$__env{VAR}` form would be expanded a second time.

```yaml
grafana:
  dashboards: dashboards
  datasources:
    - name: Shop
      uid: shop
      type: postgres
      url: 10.0.0.5:5432
      database: shop
      user: grafana_ro
      password_env: AYE_GRAFANA_PG_PASSWORD
```

A `postgres` datasource opens at most `max_connections` sessions (default `2`, up to `20`) and keeps
none idle, closing each after 60 seconds. Grafana's own default keeps every session it ever opened, so
a read-only role with a connection limit (`ALTER ROLE ... CONNECTION LIMIT 5`) ends up held entirely
by an open dashboard and every other client of that role, such as the `sql` [checks](checks.md), gets
`too many connections for role`. Keep `max_connections` plus the checks below the role's limit.

`aye check` reads every dashboard: it must be JSON with a `uid` that no other dashboard uses, and
every `datasource` it names must be declared here, be `victoriametrics`, a Grafana built-in or a
`${variable}`. A dashboard exported from another Grafana keeps that Grafana's datasource uids, so
either declare the datasource with the same uid or rewrite the uids in the JSON.

With [`auth`](#auth) on the same host Grafana signs people in itself with the same OAuth client
(`GF_AUTH_GOOGLE_*` for `google`, `GF_AUTH_GENERIC_OAUTH_*` for `oidc`): sign-up is allowed, the
`admins` get `GrafanaAdmin`, the other `emails` get `Viewer`, and `role_attribute_strict` refuses
every other account. The admin password form stays as break-glass.

### Alert drill

Every rule above ends in a notification that nobody checks until the night it matters: a bot
removed from the chat, a revoked webhook, a silence left over, Grafana no longer evaluating
rules. An alert path that broke this way stays silent, and silence reads as a quiet fleet.
`drill` makes the path prove itself on a schedule and turns a missing proof into an alert:

```yaml
grafana:
  drill:
    at: "10:00"
```

| Part | What it does |
|---|---|
| rule `alert-drill` (group `drill`) | fires for 10 minutes on the first `day` of every month (every `day` with `every: week`) at `at` UTC, with the label `drill="true"` and the declared `severity`, and goes through the notification policy like any alert: the contact point, GoAlert with `critical` or `page` and [oncall](#oncall); never the [autopilot](#autopilot), whose route skips `drill="true"`. Its message says it is a drill ([runbook](runbooks/alert-drill.md)) |
| a drill by hand | the rule also fires for 15 minutes after a sample of `ayeops_alert_drill_requested` above 0 arrives in VictoriaMetrics; `aye drill` prints the schedule, the next drill and the `curl` line that pushes it, on the Grafana host or from the private network when the store exposes `8428`. The sample takes the whole path, push, store, rule, policy and contact point, so it is also the check after a new bot token or chat |
| record of the last delivery | `grafana-reader`, rendered for the drill even without another consumer, reads the contact point's last delivery attempt and its error from Grafana every 5 minutes, with the admin password (`GET /api/alertmanager/grafana/config/api/v1/receivers`, what the contact point page shows), and keeps the newest attempt without an error in `/tmp/delivery.json` of its volume, so a restart of Grafana, which forgets its attempts, or of the reader keeps it; until the first delivery it counts from the reader's first start |
| `alert-delivery-stale` (warning, 1h) | no delivery recorded for longer than the longest gap between two drills plus a day: 36 days with `every: month`, 8 with `week` ([runbook](runbooks/alert-delivery-stale.md)) |
| `alert-delivery-failing` (critical, 10m) | the newest attempt failed; critical, so with oncall it reaches GoAlert through its own webhook while the chat leg is broken ([runbook](runbooks/alert-delivery-failing.md)) |
| sentinel check `delivery` | a [sentinel](#sentinel) watching the Grafana host adds a `fresh` check of the same record with the same period, so a lost path is also reported by the sentinel's own message and by its dead-man ping stopping |

Any delivered notification counts, not only the drill's: the question is whether the path
works, and a busy fleet proves it every day. The drill is there for the quiet fleet, so that a
month without a notification means the path is broken rather than that nothing happened.
`aye check` refuses a drill with `alerting.contact: none` (rule
[`alert-drill`](rules.md#host-and-module-rules)), which has nowhere to deliver.

The metrics of the reader: `ayeops_grafana_reader_delivery_last_success_timestamp_seconds`,
`ayeops_grafana_reader_delivery_last_attempt_ok` (only while Grafana remembers an attempt) and
`ayeops_grafana_reader_delivery_max_age_seconds`, each with the label `receiver`, the contact
point. A failed read of the contact points is logged once (`delivery: ...`) and leaves the
record as it was, so it ends in `alert-delivery-stale` if it lasts.

The pipeline of the metrics themselves already has its own checks: `target-down` per scrape
job, the `metrics-shipping-*` alerts of vmagent's queue, and the sentinel's `samples` check,
which asks the store from another host whether `up` is fresh. The drill does not repeat them;
its sample by hand adds the push path that `aye report` uses.

What it does not prove: that someone reads the channel. A muted chat accepts the message as
well as a watched one. Run the drill with `severity: critical` and oncall to cover that too:
GoAlert repeats it until someone presses the button, and its alert log holds who
acknowledged it and when.

A drill is an alert like any other on its way out and is marked as a drill wherever it would
be taken for a real one:

| Consumer | A drill |
|---|---|
| [incidents](#incidents) | read and skipped: no record, downtime, cost or time to restore; counted in `ayeops_incidents_drills_total` |
| [oncall](#oncall) bridge | the Telegram message of a drill that pages starts with `🧪 Drill` (`Навчання` in Ukrainian) instead of `🚨 Alert` or `🚨 Page` |
| [autopilot](#autopilot) | never sees it: its route skips `drill="true"`, and its webhook ignores a drill that reaches it another way, so no run, dossier or deploy label |
| [status](#status) page | never shows it: the reporter maps only rules with a `service` label to components, and the drill has none |
| Grafana's `Health` and `Reliability` dashboards | count it as one firing alert for its 10 minutes: `grafana_alerting_alerts` has no label of the rule |

### Dashboards drawn in Grafana

Every provisioned dashboard is read-only (`allowUiUpdates: false`), so a dashboard someone
needs is drawn in the UI or saved as a copy of a provisioned one, and then lives only in
Grafana's database: nobody reviews it, the repository has no copy, and it goes with the
`grafana-data` volume. Two commands bring it back to the repository; both read Grafana with the
admin credentials and change nothing in it.

```sh
aye secrets run -- aye dashboards drift ops/ayeops.yaml
aye secrets run -- aye dashboards pull ops/ayeops.yaml
```

`aye dashboards drift <manifest>` runs the check, lists every dashboard of Grafana's search
(`GET /api/search?type=dash-db`, 5000 a page), reads each one (`GET /api/dashboards/uid/<uid>`)
for its `meta.provisioned`, and compares the uids with the dashboards the render provisions,
the modules' and the `dashboards` directory's:

```text
unmanaged sales-funnel "Sales funnel" in Shared: no file provisions it, aye dashboards pull writes it
stale old-board "Old board" in AyeOps: provisioned, but the render no longer has it, a deploy removes it
not-deployed acme-orders "Acme / Orders": rendered, but Grafana does not provision it yet, deploy the Grafana host
ops/ayeops.yaml: 1 unmanaged, 1 stale, 1 not-deployed among the 14 dashboard(s) in https://grafana.ops.acme.example
```

It exits 1 when any line is printed, so CI or cron can run it, 0 with
`... all 13 dashboard(s) in <url> are provisioned from the render`, and 2 when Grafana cannot be
read. `--format json` prints `{"grafana": <url>, "dashboards": <count>, "drift": [{"kind",
"uid", "title", "folder"}, ...]}` instead, with the same exit codes. It compares uids, not
contents: Grafana refuses to save a provisioned dashboard from the UI, so a provisioned copy
differs from its file only when the host runs an older render, which
[`aye diff`](deploy.md#diff) shows file by file.

`aye dashboards pull <manifest> [--uid <uid> ...] [-o <dir>] [--force]` writes every
dashboard that is not provisioned (or the `--uid` ones, which must exist and not be
provisioned) into `dashboards`, as `<uid>.json`, or into the file there that already has that
uid:

- the top-level `id`, `version`, `iteration`, `folderId` and `folderUid` are dropped; the
  `uid`, the title, the panels and their ids stay;
- every `datasource` is written the way the module dashboards write it: a reference to
  `victoriametrics`, `loki` or a `datasources` uid stays, a datasource name becomes
  `{"type": ..., "uid": ...}` of the provisioned one, and a uid Grafana knows under a
  provisioned name (`GET /api/datasources`) becomes that name's uid; a built-in or a
  `${variable}` stays; anything else stays as it is with a `warning`, since `aye check` refuses
  it until it is declared;
- the JSON is written with sorted keys and an indent of two, the form of the render, so a
  second pull of the same dashboard writes nothing (`unchanged`) and a diff shows what changed;
- a file that differs is `refused` (exit 1) unless `--force`; a uid that is not 1 to 40 of
  `A-Z a-z 0-9 - _` is refused, since it names the file.

`dashboards` must be set and hold a `*.json` for the check to pass, so on a manifest without it
pull into a new directory with `-o dashboards` first and then set `dashboards: dashboards`.
After a render and a deploy, Grafana provisions each pulled dashboard under its uid in the
project's folder: file provisioning saves with overwrite, so the UI copy becomes the provisioned
one and its links keep working.

The URL is `--url`, else `AYE_GRAFANA_URL`, else `root_url` (or the ingress route that the
`auth` module makes it). The credentials are `AYE_GRAFANA_ADMIN_USER` and
`AYE_GRAFANA_ADMIN_PASSWORD`, the generated pair Grafana starts with, taken from the
environment only (for example under `aye secrets run`); they go out as basic auth and never into
output or an error message. Plain `http` is refused unless the host is a loopback address, for
an ssh tunnel to the published `127.0.0.1:3000`; redirects are not followed.

With the [`grafana-reader`](#grafana-reader) rendered, the reader also counts these dashboards
every 5 minutes as `ayeops_grafana_reader_dashboards_unmanaged`, and the `info` alert
[`dashboards-unmanaged`](runbooks/dashboards-unmanaged.md) fires when the count has been above
zero for a day. Without the reader there is no count and no alert; `aye dashboards drift` and
its exit code are the signal.

### grafana-reader

Agents that read Grafana (the `status` reporter, the `incidents` journal, the autopilot, the
[MCP hub](#mcp)'s `mcp-grafana`) read it with a token of a service account with role `Viewer`, not with the admin password: a leaked
admin password is the whole Grafana, its contact points and data sources; a leaked reader
token reads what any `Viewer` reads.

The reader is rendered only when it has a consumer: an enabled module on the Grafana host whose
catalog declares a service with `grafana_reader: true` (`status` and `incidents` among the
built-in ones), or a grafana [`drill`](#alert-drill), whose delivery record the reader keeps. Without one there is no `grafana-reader` service, volume, script, scrape job or
`grafana-reader-failing` alert, so an install that reads Grafana with nothing does not pay its
32 MB; a consumer on another host does not count, it fails `grafana-reader-mount` instead.

`grafana-reader` (`python:3.13.18-alpine3.25`, stdlib only) starts once Grafana is healthy and
then, every 5 minutes:

1. finds the service account `aye-reader` with the admin password, creates it with role
   `Viewer` if it is missing, and sets it back to `Viewer` and enabled if someone changed it;
2. reads `/tmp/token` in the `grafana-reader` volume and calls every consumer endpoint with it;
3. only when the file is missing or Grafana answers `401`, creates a new token, writes it
   (temporary file, `fsync`, rename) and then deletes every other token of the account, so a
   token that leaked before stops working;
4. compares what the token sees with what the admin sees, and serves the result on 9137
   (not published, scraped as `grafana-reader`);
5. with the admin password, lists the dashboards and reads the `meta.provisioned` of each, and
   serves the number of those no file provisions as `ayeops_grafana_reader_dashboards_unmanaged`
   (left out while that fails, which the log says once), for the alert
   [`dashboards-unmanaged`](runbooks/dashboards-unmanaged.md), see
   [dashboards drawn in Grafana](#dashboards-drawn-in-grafana).

The token is never logged or printed; logs name the endpoint and the HTTP status. Tokens do not
expire: a time limit would break the consumers between the expiry and the next pass. To rotate
by hand, delete the file, see [grafana-reader-failing](runbooks/grafana-reader-failing.md).

The file is `token`, mode `0440`, owner and group `10470`: the reader runs as `10470:10470`, so
the files it creates are its own, and nothing else in the stack runs as that uid or in that
group. A consumer runs as its own user (`65534`) with `group_add: ["10470"]` and reads the file
through the group bit; a container that mounts the volume without the group cannot read it, and
a container that does not mount it does not see it. The reader mounts the volume on `/tmp`, so
on first use the volume takes the mode of the image's `/tmp` (`1777`) and the reader can write
it without root. The volume is local, so consumers run on the Grafana host.

What `Viewer` can do, from the Grafana `13.2.9` source (`pkg/services/ngalert/accesscontrol/roles.go`,
`pkg/services/ngalert/api/authorization.go`, `pkg/api/accesscontrol.go`, folder defaults in
`pkg/registry/apis/folders/register.go`):

| Endpoint | Consumer | Needs | Where `Viewer` gets it |
|---|---|---|---|
| `GET /api/prometheus/grafana/api/v1/rules` | status, autopilot | `alert.rules:read` and `folders:read` on each rule's folder; rules in other folders are left out | `fixed:alerting.rules:reader`, and the `View` that every root folder grants `Viewer` when it is created, the provisioned AyeOps folders included |
| `GET /api/alertmanager/grafana/api/v2/silences` | status | `alert.instances:read`, or `alert.silences:read` on all folders | `fixed:alerting.instances:reader` |
| `GET /api/alertmanager/grafana/api/v2/alerts` | autopilot | `alert.instances:read` | `fixed:alerting.instances:reader` |
| `GET /api/annotations?type=alert` | incidents | `annotations:read`: organization annotations, and those of dashboards the account can read | `fixed:annotations:reader` (organization), and `annotations:read` in the `View` of a folder's dashboards |

Rules and annotations are filtered rather than refused, so the reader compares counts with the
admin's: if a folder stops granting `Viewer` view, `endpoint_ok` goes to `0` instead of the
agents silently seeing fewer rules. Alert state history comes from annotations because Grafana
writes it there by default (`[unified_alerting.state_history] backend`).

`Viewer` is the narrowest role that works in Grafana OSS. A service account with no basic role
plus fixed roles for exactly these endpoints would be narrower, but OSS has no API to assign a
fixed or custom role (`/api/access-control` serves only the caller's own permissions; role
assignment is Enterprise and Cloud). So the token can also do what every `Viewer` can: open
dashboards, list contact points without their secrets, and **query every data source**
(VictoriaMetrics, Loki and any `datasources` entry, a PostgreSQL one included), since data
source permissions are Enterprise too. It cannot create, change or delete anything, read
contact point secrets, manage users or service accounts, or use the provisioning API.

A module consumes the reader in two places. In `module.yaml` the catalog entry of the service
says so:

```yaml
services:
  status-reporter:
    grafana_reader: true
```

In `compose.yaml.j2` the service mounts the volume read-only, joins the group, waits for the
reader and gets the path in `AYE_GRAFANA_READER_TOKEN_FILE`; `grafana_reader` is in the
template's scope with these values:

```yaml
  status-reporter:
    user: "65534:65534"
    group_add: [{{ grafana_reader.group | tojson }}]
    environment:
      {{ grafana_reader.env }}: {{ grafana_reader.token_file | tojson }}
    volumes:
      - {{ grafana_reader.volume | tojson }}
    depends_on:
      {{ grafana_reader.service }}:
        condition: service_healthy
```

which renders as `grafana-reader:/run/grafana-reader:ro`,
`AYE_GRAFANA_READER_TOKEN_FILE=/run/grafana-reader/token` and group `10470`. The agent sends
`Authorization: Bearer <the file's content, stripped>` and reads the file again for every
round (or after a `401`), so a rotation needs no restart; it needs no Grafana user or password
in its environment. `aye check` holds both sides together with the rule
[`grafana-reader-mount`](rules.md#host-and-module-rules): a service with `grafana_reader: true`
runs on the Grafana host, mounts exactly that entry read-only, sets the variable to that path,
adds the group and waits for `grafana-reader` to be healthy; a service that mounts the volume
without declaring it is an error too.

## ingress

Traefik `v3.7.20` serving human HTTPS names for the internal services of a host over a private
network, e.g. `https://grafana.ops.acme.example` instead of `http://10.8.0.1:3000`.

| Setting | Default | Meaning |
|---|---|---|
| `domain` | required | names are `<route>.<domain>`; a lowercase hostname |
| `provider` | `cloudflare` | DNS provider for the certificate challenge and the records; the only one so far |
| `routes` | required | map of name to `<service>:<port>`, a service a module renders on this host |
| `email` | none | ACME account email; Let's Encrypt works without one |
| `expose` | `[443, 80]` | `443` serves the routes, `80` only redirects to HTTPS; both bind to `public_bind` |
| `without_auth` | none | the reason this host publishes its routes without [`auth`](#auth), or `{reason, until}` with the last day it holds; silences rule `ingress-auth` until then, see [waivers end](rules.md#waivers-end) |

Traefik reads its static configuration from `ingress/traefik.yml` and the routes from the file
provider in `ingress/dynamic/`; it never sees the docker socket. One wildcard certificate for
`*.<domain>` comes from Let's Encrypt through a DNS-01 challenge with the Cloudflare provider, so
the host needs no inbound access from the internet; it is stored in the `ingress-acme` volume.
The token comes from `AYE_CLOUDFLARE_DNS_API_TOKEN`. Traefik metrics are scraped from
`traefik:8082`, which also answers the healthcheck ping.

Routes reach services by their compose name, so they can target services rendered by modules on
the same host only; services from your own compose files live on another compose network. Probe
one route from the same host in `probes.http`, at any path (rule `ingress-probe`): `probe-failing` then
covers Traefik and the sign-in, `tls-expiring` the certificate renewal and `route-backend-down`
the services behind it, see [probes of ingress routes](#probes-of-ingress-routes).

`aye dns <manifest>` plans an A record `<route>.<domain>` pointing at the host `address` for every
route on every host: DNS only, never proxied, TTL 300, with the record comment
`managed-by: ayeops`. The zone is the longest suffix of the domain that Cloudflare knows. The
plan creates missing records, updates owned records whose address, TTL or proxy flag drifted,
and deletes owned records below the domain that no route wants. Records without the comment are
never changed; one on a wanted name is a conflict, and `--apply` refuses to write anything until
it is gone. Without `--apply` the command only reads. Records of a domain removed from the
manifest are not cleaned up.

A route that targets `victoriametrics` redirects `/` to `/vmui/`, so the bare name lands in the UI.

## auth

oauth2-proxy `v7.15.6` (the `-alpine` image, which has `wget` for the healthcheck) in front of
the ingress routes. Requires `ingress` on the same host.

| Setting | Default | Meaning |
|---|---|---|
| `provider` | `google` | `google` or `oidc`; any OpenID Connect provider works through `oidc` |
| `issuer_url` | none | the OIDC issuer, required with `provider: oidc` |
| `endpoints` | none | `{authorize, token, userinfo}` of the OIDC provider for Grafana's generic OAuth, which has no discovery; required with `oidc` when Grafana runs on the host (rule `auth-endpoints`) |
| `emails` | required | lowercase addresses allowed in; rendered to `auth/emails.txt` |
| `admins` | all `emails` | the addresses that become `GrafanaAdmin` in Grafana (rule `auth-admins`: a subset of `emails`) |
| `open` | `[]` | route names left without the gate, e.g. a UI with a login of its own (rule `auth-open`) |

```yaml
modules:
  ingress:
    domain: ops.acme.example
    routes: {grafana: grafana:3000, metrics: victoriametrics:8428, portal: portal:8080}
  auth:
    emails: [ops@acme.example, oncall@acme.example]
    admins: [ops@acme.example]
```

The module adds the route `auth` to `oauth2-proxy:4180` (so `aye dns` plans `auth.<domain>` and
the portal lists it) and a Traefik `forwardAuth` middleware `sso` on every route except the
callback, routes to Grafana, the names in `open` and the two [Twilio callback paths](#oncall) of
GoAlert; `trustForwardHeader` stays off, so the
`X-Forwarded-*` headers oauth2-proxy reads come from Traefik. Grafana's `/metrics` answers
without a login, so a second router on that path of a Grafana route asks for the sign-in too.
oauth2-proxy answers forwardAuth on `/` with a static `202` when the session is valid and with the
redirect to the provider when it is not; an address outside `emails` gets `403`.

The session lives only in a cookie `_aye_sso` on `.<domain>`, secure, `SameSite=Lax`, valid for
24 hours, with one CSRF cookie per sign-in so tabs opened together do not overwrite each other.
The callback is `https://auth.<domain>/oauth2/callback`; register it on the OAuth client together
with Grafana's `<root_url>/login/google` (`/login/generic_oauth` with `oidc`) and, when
[errors](#errors) runs on the same host with `provider: google`, GlitchTip's
`<url>/accounts/google/login/callback/`. The client comes
from `AYE_AUTH_CLIENT_ID` and `AYE_AUTH_CLIENT_SECRET`, the cookie key from
`AYE_AUTH_COOKIE_SECRET` (`openssl rand -base64 32 | tr -- '+/' '-_'`). Metrics are scraped from
`oauth2-proxy:9180`; `target-down` fires when it stops answering, and then every gated UI fails
closed, see the [runbook](runbooks/oauth2-proxy.md).

The gate covers the names below the ingress domain only. A port a module publishes on
`public_bind` directly, such as VictoriaMetrics `8428` for remote write from agents, is not behind it.

## portal

Two static pages generated from the manifest, served by `nginxinc/nginx-unprivileged`
`1.31.7-alpine3.24` (32 MiB, port `8080` on `127.0.0.1`, one worker per CPU of its limit). Route
it through ingress on the same host, `routes: {portal: portal:8080}` (rule `portal-route`), and
it answers at `https://portal.<domain>`. `aye render` writes the pages to `<host>/portal/` and
the nginx config to `<host>/portal-nginx/default.conf`; `aye portal <manifest> -o <dir>` writes
the pages anywhere, also for a manifest that does not pass every rule yet. No settings besides
`expose` and `resources`.

**Brand.** The header shows the project's logo and name, and the tab carries a favicon that
is clearly the ops portal, not the product site, both from the top-level
[`brand`](manifest.md#brand); without it the header keeps a dot and the name of the project, and
the favicon is its first letter on the same «ops» tile.

**Live data.** The pages stay static and deterministic: `aye render` bakes in which series to
ask for (a JSON blob generated from the manifest), never a value. The browser asks every 30 s,
pausing while the tab is hidden, through a read-only proxy in the portal's nginx: only `GET` on
`/api/v1/query` and `/api/v1/query_range` reaches `http://victoriametrics:8428` (resolved
through the Docker DNS at request time, cookies and `Authorization` stripped); everything else
under `/api/` answers 403. So the portal needs a metrics server on its host (rule
`portal-metrics`). It shows:

- per service a status dot, from the `up` of its scrape target, `probe_success` of the probed
  URLs that lead to it (its ingress routes, `url` and `status.probe`) and the age of
  `container_last_seen` with the `containers` module (gone for more than 5 minutes is down):
  *live* when every signal is fine, *down* when one fails, *no data* when there is none; probe
  latency (`probe_duration_seconds`) with a sparkline of the last hour, container memory against
  its `mem_limit` and CPU against its `cpus`: the share of the limit is the coloured value, the cores in
  use stand beside the limit (`88 % · 0.088 of 0.1 cpu`), and a service without a limit shows the
  share of one core;
- per service up to three Grafana dashboards that draw its metrics (the `metrics` of the
  service and those its alerts query), its module's own first, and beside each alert the
  dashboard that alert links to; a dashboard with a `host` variable opens on the card's host.
  The links use Grafana's `root_url` and are left out when there is none;
- per host with the `node` module: CPU with a sparkline of the last hour, memory used of total,
  disk used on `/` with «full in ~N d» when it runs out within a year, swap when there is any,
  battery when enabled, uptime. The forecast is the Disks row's for `/`: the same query over the
  window of the `disk-full-forecast` alert (1 day today), so one disk has one forecast on a card
  and it is the pace that pages, coloured like that row (yellow under 14 days, red under 3);
  without that window in the catalog the tile shows no forecast;
- per host with the `node` module, a **Disks** block: every filesystem node-exporter reports
  (the same `fstype` filter as the `disk-full` alert, one row per device) with a usage bar that
  turns yellow at the `disk-full` threshold and red at the `disk-critical` one (both read from
  the module catalog, 80 % and 90 % today), used of total and a 30-day sparkline (one point per
  6 hours); with `disk-forecast` on the host, «full in ~N d» from the same `predict_linear`
  window as its alert (the tile above shows the same number for `/`), yellow under 14 days and
  red under 3; with `smart`, one row per drive: SMART health read through the expressions of
  the `smart-failing` and `nvme-temperature-warning` alerts (red «failing» exactly when the
  first one fires, yellow «temperature warning» for the NVMe temperature bit alone, so a drive
  that only reads too cold is not shown as failing), reallocated and pending sectors
  (yellow at the first one, red when they grew within the `smart-sectors-growing` window), NVMe
  wear and temperature (yellow past the `nvme-wear` and `disk-temperature-high` thresholds or
  while the drive raises its temperature warning).
  Without data the block says so;
- a strip under the summary: down first, then live, no data and the red (coverage) count.

Containers are matched by compose naming, `<project>-<service>-<n>` (`<project>-<host>` for
module services, the compose file's `name:` or folder for your own), or `container_name`. When
the proxy does not answer (a file opened locally, `aye portal` output elsewhere), the strip
says so and the static view stays as it is. Status colours (live green, down red, no data
grey) are separate tokens from the category palette; coverage gaps keep their red outline.

**Languages.** Every page carries English and Ukrainian: one builder with one dictionary of
strings, so a section cannot exist in one language only. The page opens in `portal.locale`
(`en` by default); the EN · UA switcher in the header swaps the language in place and remembers
the choice in `localStorage` when the browser allows it. Text written in the manifest
(`description`, status titles, flow `label`) may be a map by language, see
[text in several languages](manifest.md#text-in-several-languages). Rule findings shown in red
stay in English, as `aye check` prints them.

**Icons.** Host cards, chips, diagram boxes and service cards carry the product logo of each
service in its brand colour on a round badge (see [icons](manifest.md#icons)), inlined once per
page as an SVG sprite, so the page makes no external request; a dark brand colour is lightened
in the dark theme. A service without a known product gets a letter monogram of its name.


**Where things run** (`index.html`): zones, hosts and the services each module or compose stack
runs on them, then diagrams laid out automatically. Every diagram has one band per host (and
one for what is outside the fleet), boxes with the logo, the name and the first words of the
description, and curved edges with a label; inside a band the order follows the barycenter of
the neighbours, and an edge that skips a column runs through its own slot instead of a box.

- *Monitoring and access*: fixed columns by role, left to right sources, collectors, ingress,
  dashboards and storage, derived from the edges: vmagent scrapes (a scrape that would point
  backwards becomes a corner dot on the scraped box), remote_write to the central storage,
  Grafana queries, ingress routes to their services, and blackbox probes to one «Probed URLs»
  box per prober that lists the URLs instead of one edge per URL;
- *Dependencies*: `depends_on` of every service;
- *Data flows*: the `flows` section and the `clients` of every service, drawn as incoming
  edges, so an API or MCP endpoint shows who calls it from outside.

Dependencies and data flows take their columns from the longest path from the sources, cycles
drawn as one edge going back.


Dots move along an edge only when both ends are live; planned edges are dashed. Hovering a box
dims everything not connected to it, and a click opens its card. Diagrams off screen pause
(`IntersectionObserver`), and with `prefers-reduced-motion` there are no dots. A diagram fits
its box and never grows past its real size; «100 %» keeps the box where it is and shows the real
size inside it, centred, to scroll or drag around, «Fit» goes back, «Full screen» fits the
diagram into the window, Esc leaves. On a phone the diagram is drawn at a readable size inside
its box and pans there, the page itself does not scroll sideways. Light and dark follow the
system; the Theme button overrides it per browser.

**Services** (`services.html`): a card per module service and per catalog service. The card
shows the logo, the name with one status dot, one muted line of host, module or stack, status
mark and «MCP» on MCP endpoints, one Open button for the public `url` or else the internal URL
`https://<route>.<domain>`, the first red reason as one line (or the amber «no internal URL», or a waiver that ends within
fourteen days), and the description. «Access and details» opens the rest: every URL, the
`ssh -N -L` tunnel, addresses on `public_bind`, how to sign in, where its secrets live
(`.env on <host>: AYE_GRAFANA_ADMIN_PASSWORD`; values are never read), its alerts with severity
and runbook, its [waivers](rules.md#waivers-end) with the rule, the reason, the end and the days
left (the ingress card carries the host's `without_auth`), what it depends on and what it
affects (everything that depends on it, transitively). The
footer carries the build time and the manifest commit.

What is not described shows red with the reason, and the summary at the top counts red first:
a catalog service failing the [service rules](rules.md#service-rules), a compose service
missing from `services`, a host without the `node` module, an ingress route to nothing, and
everything in a `--discovered <host.json>` report (from `aye discover`) that the manifest does
not declare: compose services, systemd units, listening ports no service publishes. Missing
keys in the report are fine. Drift fails the build with a list instead: an edge to an unknown
node, a flow or dependency endpoint that is not in the manifest.

## secrets

A self-hosted secrets manager that the `.env` of every host moves into: each host signs in
with its own machine identity and fetches its folder at deploy time with
[`aye secrets pull`](#aye-secrets). The default provider is [Infisical](https://infisical.com)
`v0.167.23` (`infisical/infisical`), with its own PostgreSQL `18.7-alpine3.24` and Valkey
`9.2.2-alpine3.25`. Requires `metrics`, `node` and [`backups`](#backups) on the same host.
With `provider: sops` there is no server at all: each host's `.env` is a SOPS-encrypted file
in the manifest's repository, see [SOPS with age](#sops-with-age).

| Setting | Default | Meaning |
|---|---|---|
| `url` | required with Infisical | the address people and hosts use, e.g. `https://secrets.ops.acme.example`; Infisical's `SITE_URL`, no path |
| `provider` | `infisical` | `infisical` or `sops`, see [providers](#providers); `sops` takes no other setting |
| `backup_hour` | `3` | UTC hour from which the daily dump runs |
| `backup_keep_days` | `14` | dumps older than this are deleted |
| `google_login` | `false` | sign-in with Google; needs `AYE_SECRETS_GOOGLE_CLIENT_ID` and `AYE_SECRETS_GOOGLE_CLIENT_SECRET`, redirect URI `<url>/api/v1/sso/google`, see the [runbook](runbooks/infisical.md#google-sign-in) |
| `expose` | `[]` | `8090` publishes the web port on `public_bind` instead of `127.0.0.1` |

| Service | Limit | Role |
|---|---|---|
| `infisical` | 1 GiB, 1 CPU | web UI and API on `8080` (host port `8090` on `127.0.0.1`), Prometheus metrics on `9464` |
| `infisical-db` | 256 MiB | PostgreSQL in the `secrets-db` volume, `shared_buffers=64MB` |
| `infisical-cache` | 64 MiB | Valkey with a password, `maxmemory 48mb`, `noeviction` for the job queues, no persistence |
| `infisical-backup` | 64 MiB | daily `pg_dump` into the `secrets-backups` volume |

Infisical keeps about 800 MiB at rest and runs its database migrations itself on start, a
minute or more on one CPU, hence `start_period: 180s`. Its V8 heap is capped at three quarters
of its memory limit (768 MiB of the default 1 GiB), so it collects garbage before the kernel
kills it. The module needs about 1.4 GiB; a 1 GB VM does not fit it. When listing secrets gets
slow, raise `resources.infisical.memory` and `cpus`; the heap follows the limit.

Route it through ingress on the same host, `routes: {secrets: infisical:8080}`, and probe the
route in `probes.http` so `probe-failing` and `tls-expiring` watch it. Keep the route reachable
without a browser sign-in in front of it: hosts call `/api/` through it with their machine
identity.

A MongoDB app connection, dynamic secret or credential rotation in Infisical needs the port of
its host, and a host without a `mongodb+srv://` prefix. Otherwise Infisical looks the host up
as `mongodb+srv://`, and the MongoDB driver
of `v0.167.23` (6.8.1, CVE-2026-126837, fixed in 7.8.0 that no Infisical release ships yet)
can follow a forged SRV answer to another host, TLS included. With a port it connects to the
host it was given.

Variables, all required. The passwords are hex because they end up inside connection URLs.

| Variable | Generate with |
|---|---|
| `AYE_SECRETS_ENCRYPTION_KEY` | `openssl rand -hex 16`, exactly 32 hex characters |
| `AYE_SECRETS_AUTH_SECRET` | `openssl rand -base64 32` |
| `AYE_SECRETS_DB_PASSWORD` | `openssl rand -hex 24` |
| `AYE_SECRETS_CACHE_PASSWORD` | `openssl rand -hex 24` |

`AYE_SECRETS_ENCRYPTION_KEY` decrypts everything: the database and its dumps hold only
ciphertext without it. Keep a copy outside the host (a password manager, paper). Losing it loses
every secret, and a different key on an existing database keeps Infisical from starting.

These four live only in the `.env` of the host that runs Infisical, since they open it. The
module marks them `local: true` in [`generated`](#write-your-own-module): `aye permissions` lists
them under `--env-file`, `aye secrets gen`, `push` and `run` never store or pass them on, and
`aye secrets pull` never drops or changes one the old `.env` holds. `--env-file` writes the other
generated secrets of the host with them, so `aye secrets push .env` comes before `gen` without
`--env-file` and before `pull`, see the [runbook](runbooks/infisical.md#first-run).

**One project per host.** Infisical runs without a licence here, and then it has no custom roles,
no folder-level access, no trusted IPs and no audit log. The boundary between hosts is therefore
the project: each host has its own, and its machine identity is a *Viewer* of that project and a
member of no other. A project that two hosts share is readable in full by both. The
[runbook](runbooks/infisical.md#what-separates-the-hosts) has the setup and a check of the boundary.

Metrics come from Infisical's OpenTelemetry Prometheus exporter (`OTEL_EXPORT_TYPE=prometheus`),
scraped as job `infisical` from `infisical:9464`. `OTEL_DROP_HIGH_CARDINALITY_METERS=true` drops
the meters labelled with secret names, emails and client addresses, so no secret name reaches
the metrics store. Product telemetry is off.

**Backup.** `infisical-backup` runs `secrets/backup.sh` on the PostgreSQL image, read-only and
without capabilities. Every 5 minutes it looks for today's dump; when there is none and the UTC
hour has reached `backup_hour`, or when no dump exists at all, it writes
`/backups/infisical-<YYYYmmddTHHMMZ>.dump` (`pg_dump --format=custom`, mode 600, renamed into
place only when complete) and deletes dumps older than `backup_keep_days`. `pg_dump` runs
through [`backups/backup_run.sh`](#backups), so each attempt reports as the backup job `secrets`
in the textfile directory node-exporter reads (the host `textfile_dir`, else the
`node-textfile` volume). The container touches `/tmp/backup.alive` on every pass, which its
healthcheck watches. Its variables: `AYE_BACKUP_DIR`, `AYE_TEXTFILE_DIR`, `AYE_BACKUP_HOUR`,
`AYE_BACKUP_KEEP_DAYS`, `AYE_BACKUP_INTERVAL`, `AYE_PG_DUMP`, `AYE_BACKUP_RUN` (the wrapper,
`/backup_run.sh`), `AYE_BACKUP_ALIVE`, and `AYE_BACKUP_ONCE=1` to run once and exit. One
reading of the clock per pass decides the day, the hour and the name of the dump; for tests
only, `AYE_BACKUP_CLOCK` replaces that reading, `date -u +%Y%m%dT%H%MZ`, with a command that
prints such a time (`echo 20260105T0400Z`), so a run that straddles midnight UTC cannot dump
twice, the way `AYE_DRILL_CLOCK` replaces the [restore drill](#restore-drill)'s `date +%s`.
The volume sits on the same disk:
copy it off the host (restic, rclone) for a disaster. The [runbook](runbooks/infisical.md) has
the first run, the migration of existing `.env` files and the restore. `infisical-db` and
`infisical-backup` stay on one PostgreSQL major; a new one is a
[major upgrade](runbooks/postgres-major-upgrade.md) by dump and restore.

**Mail.** With [`mail`](manifest.md#mail) Infisical sends its sign-up codes and invitations
through that relay: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`,
`SMTP_FROM_ADDRESS`, `SMTP_FROM_NAME`. `tls: starttls` sets `SMTP_REQUIRE_TLS=true`, `none` sets
`SMTP_IGNORE_TLS=true`; on port 465 Infisical speaks TLS from the start and ignores both. Without
`mail` Infisical cannot send mail: invite people by link instead.

Alerts: `backup-missing` (no successful dump for 26 hours, or none since the job was declared)
and `backup-failed` for the [dump](#backups), `target-down` and `probe-failing` for the
application.

### Providers

The module and `aye secrets` speak of folders of key and value pairs per project and
environment, read by a machine identity bound to one project. A provider has to offer exactly
that: a non-human identity per host limited to its project, listing a folder with values and
creating keys. An audit log of who read what is worth having, and Infisical has it only with a
licence.

| Provider | Host identity | Fits when |
|---|---|---|
| Infisical (default) | machine identity with Universal Auth, a member of the host's own project only | one self-hosted service with a UI, folders and imports for a small fleet |
| OpenBao or HashiCorp Vault | AppRole on a KV v2 mount | you already run Vault, or need dynamic database credentials and leases |
| 1Password | service account or Connect server | the team lives in 1Password and accepts a hosted dependency |
| SOPS with age (`provider: sops`) | an age key per host | no server at all: encrypted files in git, rotation is a commit; see [below](#sops-with-age) |

Adding one is a branch in `compose.yaml.j2` keyed on `provider` and a class implementing
`SecretsProvider` in `src/ayeops/secrets.py`; the CLI, the file format and the settings stay.

### SOPS with age

```yaml
hosts:
  edge:
    modules:
      secrets: {provider: sops}
```

On a host with `provider: sops` the module renders no container, volume, file, scrape job or
dump, and needs neither `metrics`, `node` nor `backups`. What it adds is a promise that
`aye check` holds: the host's `.env` lives in the manifest's repository, encrypted.

**Layout.** One file per host, `secrets/<host>.env` next to the manifest, a
[SOPS](https://getsops.io) dotenv file: the keys stay in plaintext, each value is
`ENC[AES256_GCM,...]`, and the `sops_*` lines are SOPS's metadata (the data key encrypted to
each age recipient, the MAC, the version). One file per host rather than per project, so each
file is encrypted to its own host's age key and the operators' and to no other host: a host that
leaks gives away its own `.env` and nothing more, the boundary that one Infisical project per
host draws. Dotenv rather than YAML, because the file is the `.env` it becomes,
one key per line, and a git diff names the keys that changed.

The recipients come from `.sops.yaml` at the root of the repository; SOPS looks for it from its
working directory upwards, and `aye` runs `sops` in `secrets/`:

```yaml
creation_rules:
  - path_regex: (^|/)secrets/edge\.env$
    age: age1edge...,age1alice...,age1bob...
  - path_regex: (^|/)secrets/central\.env$
    age: age1central...,age1alice...,age1bob...
```

Each host makes its key once with `age-keygen` from the [age](https://age-encryption.org)
release, which prints the public key for its line in `.sops.yaml`:

```sh
install -d -m 700 ~/.config/sops/age
age-keygen -o ~/.config/sops/age/keys.txt
```

SOPS finds the key there (`$XDG_CONFIG_HOME/sops/age/keys.txt` when that is set, on macOS
`~/Library/Application Support/sops/age/keys.txt`), or through `SOPS_AGE_KEY_FILE`,
`SOPS_AGE_KEY` or `SOPS_AGE_KEY_CMD`. After a change of recipients,
`sops updatekeys secrets/<host>.env` re-encrypts the data key; rotation is a commit.

**Where it decrypts: on the host.** `aye secrets pull --provider sops` runs where and when the
Infisical pull runs, on the host right before compose reads `.env`, with the host's own key:

```sh
aye secrets pull --provider sops --file /srv/ops/secrets/edge.env -o /opt/ayeops/edge/.env || exit 1
```

That keeps the module's trust model: a host holds a credential that opens its own secrets and
nothing else, and the machine that deploys never needs the values. Decrypting on the operator's
machine would need a key that opens every host and would send plaintext over ssh. The
ciphertext reaches the host however the repository does, a read-only checkout or a copy of the
one file; it is safe to copy. `pull` runs
`sops decrypt --input-type dotenv --output-type dotenv <file>` in the file's directory, reads
the plaintext from its standard output into memory and writes `.env` exactly as it does from
Infisical: sorted, bare or single-quoted, mode 600, one rename, nothing written on a failure.
Exit code 128 of `sops` (no key of the machine opens the file) is reported with the places SOPS
looks for one, 51 as a file changed without SOPS.

**Creating and changing.** On the operator's machine, with `sops` and an age key among the
file's recipients:

```sh
aye secrets gen --provider sops --manifest ops/ayeops.yaml --host edge
aye secrets set AYE_TELEGRAM_BOT_TOKEN --provider sops --file ops/secrets/edge.env
aye secrets push --provider sops --file ops/secrets/edge.env /srv/edge/.env
```

`gen` without `--file` writes `secrets/<host>.env` next to the manifest and creates `secrets/`.
Each command decrypts the file into memory when it exists, adds its keys and pipes the whole
plaintext on standard input to
`sops encrypt --input-type dotenv --output-type dotenv --filename-override <file>`, which picks
the recipients from the matching rule of `.sops.yaml`. Its output replaces the file, through a
temporary file and one rename, only when it is a SOPS file whose every value is encrypted and
that holds exactly the keys sent; otherwise nothing is written, so no plaintext lands in the
repository. Listing the keys, which is all `gen` and `push` need to know what to keep, reads
the plaintext key names and needs no key. `run` takes `--file` the same way. SOPS dotenv
neither unquotes nor escapes: a value is stored as written, and one with a line break or a
literal `\n` is refused, as `pull` refuses a line break in a `.env`. `--file` with Infisical
and `--identity`, `--url`, `--project`, `--environment` or `--path` with SOPS exit 2.

**Checks.** `aye check` reads the file without `sops` or a key: rule
[`secrets-sops-file`](rules.md#host-and-module-rules) (it exists, is UTF-8 and every value is
encrypted), `secrets-sops-keys` (every variable the host's compose requires is in it, and the
user and token keys of each [private registry](deploy.md#registry-login) the host pulls from),
`secrets-provider` (no Infisical setting with SOPS) and the warning `secrets-sops-unused` (a key
no rendered file reads and no registry login uses). `aye secrets gen` and `aye permissions` run despite the first two,
since `gen` is what fixes them. On the host, [`aye doctor`](deploy.md#doctor) adds a `sops` and
an `age key` row, and [`aye diff`](deploy.md#env-drift) compares the pulled `.env` like any
other.

**Binaries.** `sops` 3.9 or newer, the first with the `encrypt` and `decrypt` subcommands, on
the operator's machine for `gen`, `set` and `push` and on the host for `pull`. SOPS reads age
keys itself; the `age` binary is needed once per host, for `age-keygen`. AyeOps vendors neither:
install them from the releases of getsops/sops and FiloSottile/age or from your distribution.

### aye secrets

`aye secrets pull` signs in as a machine identity and writes one folder to a `.env`;
`aye secrets push <.env>` imports an existing `.env` into a folder, for the migration. Both use
the REST API with the standard library only, no provider CLI on the host. With
`--provider sops` and `--file <encrypted .env>` every command reads and writes that file
instead, see [SOPS with age](#sops-with-age).

| Variable | Flag | Meaning |
|---|---|---|
| `AYE_SECRETS_URL` | `--url` | the module's `url` |
| `AYE_SECRETS_CLIENT_ID` | | client id of the machine identity |
| `AYE_SECRETS_CLIENT_SECRET` | | its client secret; never a flag, so it stays out of the process list |
| `AYE_SECRETS_PROJECT_ID` | `--project` | the project id |
| `AYE_SECRETS_ENVIRONMENT` | `-e`, `--environment` | environment slug, e.g. `prod` |
| `AYE_SECRETS_PATH` | `--path` | folder, default `/` |

Flags win over variables, variables over `--identity <file>`: a file of these variables that is
parsed, never sourced, and refused when group or others can read it. Exit code 2 means the
identity is incomplete, 1 that the API or a file failed.

- `pull -o <file>` (default `.env`) writes the folder sorted by key, mode 600, through a
  temporary file in the same directory and one rename, so compose never reads half a file.
  Imported folders are merged first and the folder's own keys win; references are expanded.
  A value is written bare when it holds only `A-Za-z0-9_./:@%+=,-`, otherwise in single quotes,
  which compose and `sh` both take literally. A value with a single quote or a line break stops
  the run before anything is written, naming the key.
  The file is replaced whole, with one exception: the keys a built-in module marks `local: true`
  (the four that open Infisical). One that the old file holds and the folder lacks is kept and
  named; when the folder holds another value, `pull` writes nothing and exits 1. One that only
  the folder holds is written with a warning: compare it with the value the running Infisical
  uses before `docker compose up`.
  Every other key takes the folder's value, which is how a rotation arrives. When that changes or
  drops a value of the old file, `pull` names the keys and keeps the old file next to the new one
  as `<file>.previous` (`.env.previous`), mode 600. There is one such copy: the next pull that
  changes or drops a value replaces it, and a pull that does neither leaves it alone. It holds
  secrets, so keep it out of git like `.env`, and delete it once nothing needs the old values.
  A line inside a quoted multi-line value of the old file, or one like `<text>==`, the usual end
  of a base64 text, may be a piece of a secret: `pull` does not name it, and keeps the old file
  unless the new one has the same line.
- `push <file>` reads `KEY=value` lines (`export`, quotes and ` #` comments as compose reads
  them, blank and comment lines skipped), creates the folder path when it is missing and adds
  only the keys the folder does not have yet: a value already there wins, so a stale file never
  rolls back a rotation. Change a secret in the provider, not by pushing. The `local: true` keys
  are left out and named.
- Neither prints a value: output names keys and counts, errors name keys and line numbers.

Keys that people create go in with `set` and `ask`, and come out with `run`, so that a value
never shows in a terminal, a chat or a script. Every one of these prints the key, the folder, the
length, the first 8 hex characters of the value's SHA-256 and `created` or `replaced`, and nothing
else; the same fields appear in errors. The fingerprint lets you compare the value with the one
you meant, and lets anyone who reads it test guesses of a weak value, so store generated or
issued keys rather than words.

| Command | What it does |
|---|---|
| `set <KEY>` | a person types the value, hidden; `--from-clipboard` reads it from `pbpaste`, `wl-paste`, `xclip` or `xsel` and clears the clipboard afterwards with the same tool; when that fails, nothing is stored |
| `ask <KEY> [--hint TEXT]` | for an assistant or a script: prints the address of a one-time page on `127.0.0.1` and waits; the person pastes the key into its one password field |
| `gen <KEY>` | stores a random key and never overwrites, so a deploy script calls it instead of embedding a generator. A name a module declares under `generated` gets that entry's format and length, and `--bytes` or `--format` that disagree with it are refused; a `copy` name and a `local: true` name are refused. Any other name takes `--format` (`hex`, `base64`, `base64url`, `garage-key-id`, default `base64url`) and `--bytes` (at least 8, default 24) |
| `gen --manifest <file> --host <host>` | runs the check, then stores every `generated` name of that host the folder lacks, each in its format, in one batch; prints a line per key it created, the count of keys it kept, and each missing `copy` with its source, which it leaves to you. A `local: true` name is not stored but named, with the advice to delete it when the folder holds one. Secrets that already live in a `.env` go in first with `push`: `gen` makes new values for the names the folder lacks, and the next `pull` replaces the live ones with them. `--host` may be left out when the manifest has one host, and `--manifest` when no `KEY` is given: the default is `AYE_MANIFEST`, else the `ayeops.yaml` or `manifest.yaml` of the current directory |
| `gen --manifest <file> --host <host> --env-file <path>` | the same without a secrets manager: writes the missing names into a local `.env`, see below; `--manifest` and `--host` have the same defaults. `aye up` runs this step for a host on this machine |
| `run [--folder F] -- <cmd>` | runs `cmd` with the folder's values in its environment only, keeps its exit code and masks the values in its output; a `local: true` name in the folder is not passed on, and named on stderr |

**A local `.env` without a provider.** `gen --manifest <file> --host <host> --env-file <path>`
signs in nowhere and needs no `AYE_SECRETS_*` identity; `--identity`, `--url`, `--project`,
`--environment` and `--path` are refused with it, and so are `KEY`, `--format` and `--bytes`.
It runs the check right after the first step, so a bad file is reported before the manifest:

- reads `<path>` when it exists: a directory, a file that is not UTF-8 or a line that is not
  `KEY=value` (as `push` reads them) stops the run before anything is written, and a missing
  parent directory is refused rather than created, so a typo does not scatter files; run
  `aye render` first;
- appends each `generated` name of the host that the file lacks, sorted by key, in its catalog
  format, after the file's own lines, which keep their order and text. A key that is in the file
  is never replaced, even with an empty value; removing its line is how to regenerate it. When
  nothing is missing, the file is not touched at all;
- writes through a temporary file in the same directory and one rename, with LF line endings
  (CRLF lines of the old file become LF, a UTF-8 byte order mark is dropped) and mode 600, so
  an existing file readable by others is tightened. On Windows Python can only set or clear the
  read-only flag: the file is writable, takes the access list of its directory and is as private
  as that directory is, so keep the checkout in your own profile;
- prints, as `gen --manifest` does, one line per created key with its length and SHA-256 prefix,
  `<path>: generated N, kept K existing value(s)`, each missing `copy` with its source, and
  then each variable of the host's `.env.example` that no module generates and the file lacks
  as `<KEY> in <path>: missing, not generated, you must set it`: SMTP logins, bot tokens, admin
  keys of external providers. A value is never printed.

For the [quick start](../README.md#quick-start) this is the whole `.env`: the grafana module
declares `AYE_GRAFANA_ADMIN_USER` (hex, 8 bytes, 16 characters) as well as
`AYE_GRAFANA_ADMIN_PASSWORD` (hex, 24 bytes, 48 characters) under `generated`, so the login is
random too and `.env.example` carries no default `admin`: a known login is half of a guessed
sign-in, and a placeholder that works unchanged is one that stays unchanged in production.

- **No silent replace.** `set` and `ask` refuse a key that exists, before they ask for the value;
  `--replace` overwrites it. `gen` has no such flag: on a key that exists it stops and names
  `aye secrets set KEY --replace` as the way to change it.
- **The page** has a random path of 128 bits, answers only to the `127.0.0.1:<port>` host name,
  takes one POST of at most 64 KiB, then closes; it also closes after 10 minutes. It holds its
  port exclusively, drops a connection that sends nothing for 10 seconds, so an idle one neither
  blocks the person nor the timeout, and answers a POST without a numeric `Content-Length` with
  411 or 400. After such an early answer (also a 404 or a 413) it stops sending and reads away
  what the browser already sent, at most the declared length and 1 MiB within 2 seconds, so the
  browser shows the answer instead of a connection reset and a client that never finishes
  holds the page for 2 seconds at most. Its handler and server log nothing; the response is
  `no-store` with a `Content-Security-Policy` that allows no script, no frame and no other form
  target.
- **Checks** run before the key is stored, by key name with or without the `AYE_` prefix:
  `CLOUDFLARE*TOKEN` against `/user/tokens/verify`, `GITHUB*TOKEN` against `/user`,
  `ANTHROPIC_ADMIN*KEY` and `OPENAI_ADMIN*KEY` against their organization endpoints, which covers
  `AYE_CLOUDFLARE_DNS_API_TOKEN`, `AYE_CLOUDFLARE_ANALYTICS_TOKEN`, `AYE_GITHUB_TOKEN`,
  `AYE_ANTHROPIC_ADMIN_KEY` and `AYE_OPENAI_ADMIN_KEY`. A redirect is not followed, so the key
  goes to that host only; a value with a space, a control or a non-ASCII character is refused
  before any request. A rejected or unreachable check stores nothing; `--no-check` skips it, for
  example for a Cloudflare token owned by an account, which the user endpoint does not know.
  Keys with other names are not checked.
- **Masking in `run`** replaces each value, and each line of a multi-line value, of 4 characters
  or more with `***`, in stdout and stderr. A value cut by the child's own output (base64 of it,
  one character at a time) is not recognised, so `run` is no defence against a command that
  means to leak. The `AYE_SECRETS_*` identity is removed from the child's environment.
- `--folder` is the same flag as `--path`.

```sh
aye secrets ask AYE_CLOUDFLARE_DNS_API_TOKEN --identity ~/.config/ayeops/ops.env --hint "dash.cloudflare.com, My Profile, API Tokens"
aye secrets gen AYE_ERRORS_DB_PASSWORD --identity ~/.config/ayeops/central.env
aye secrets gen --manifest examples/acme.yaml --host central --identity ~/.config/ayeops/central.env
aye secrets gen --manifest examples/quickstart.yaml --host local --env-file rendered/local/.env
aye secrets run --identity ~/.config/ayeops/ops.env -- aye dns examples/acme.yaml --apply
```

Each identity file names one project: `central.env` the project of the host `central`, `ops.env` a
project for keys that only operators use.

What goes where: the secrets manager holds the value; the identity file or environment holds only
the machine identity that reads it; scripts and chat hold key names. A value reaches a screen only
when a person reads it in the secrets manager's own interface.

A deploy script fetches the `.env` right before compose reads it:

```sh
aye secrets pull --identity ~/.config/ayeops/identity.env -e prod --path /web -o .env
docker compose up -d
```

## errors

Self-hosted error tracking that the Sentry SDKs report to: each exception arrives with its stack
trace, the request and the release, grouped into issues. The default provider is
[GlitchTip](https://glitchtip.com) `7.0.1` (`glitchtip/glitchtip`, MIT, amd64 and arm64), with
its own PostgreSQL `18.7-alpine3.24` and Valkey `9.2.2-alpine3.25`. Requires `metrics`, `node`
and [`backups`](#backups) on the same host.

| Setting | Default | Meaning |
|---|---|---|
| `url` | required | the address of the web UI, e.g. `https://errors.ops.acme.example`; GlitchTip's `GLITCHTIP_DOMAIN`, no path |
| `provider` | `glitchtip` | the only provider so far |
| `retention_days` | `30` | events, issues and files older than this are deleted (`GLITCHTIP_RETENTION_DAYS`) |
| `backup_hour` | `4` | UTC hour from which the daily dump runs |
| `backup_keep_days` | `14` | dumps older than this are deleted |
| `expose` | `[]` | `8095` publishes the web and ingest port on `public_bind` instead of `127.0.0.1` |

| Service | Limit | Role |
|---|---|---|
| `glitchtip` | 1280 MiB, 1.5 CPU | web UI, API and event ingest on `8000` (host port `8095`), Prometheus metrics on `/metrics`, and in the same process the background tasks (event processing, alert mail, the retention cleanup) and their scheduler; initializes the database before it serves |
| `glitchtip-db` | 512 MiB | PostgreSQL in the `errors-db` volume, `max_locks_per_transaction=512` as GlitchTip asks |
| `glitchtip-cache` | 64 MiB | Valkey with a password for the task queue and cache, no persistence |
| `glitchtip-backup` | 64 MiB | daily `pg_dump` into the `errors-backups` volume, written like the [secrets](#secrets) dump |

GlitchTip 7 is one process: the Granian server that answers HTTP also runs the task worker
and its scheduler, and `bin/start.sh` refuses any `SERVER_ROLE` but `web` and `all_in_one`, so
there is no worker container. The container runs `manage.py init_database` (the migrations,
the partition upkeep and the cache table, under a PostgreSQL advisory lock), then the Google
step below, then `exec ./bin/start.sh` with `SKIP_INIT=true`, so the start script does not
initialize a second time. Its `hostname` is fixed to `glitchtip`: the task queue
(django-vtasks on Valkey) files each task a process has taken under the host name, and a
process with the same host name puts the tasks of a dead predecessor back in the queue, so a
container recreated by a deploy finishes the alert mail and upkeep the old one had started.
Incoming events are taken in batches that are not filed anywhere; a batch in hand when the
container stops is lost, a few events at most on a quiet instance.

On GlitchTip 6.2.6, idle, the module took about 300 MiB (web 170, a separate worker 90,
database 35); 7.0 has not been measured yet. The `glitchtip` limit, 1280 MiB, is the sum of
the 6.2.6 web and worker limits (768 and 512 MiB), kept for the one process: GlitchTip 7 no
longer restarts its server process when it grows and asks to size the container for spikes,
and one source-map or debug-file cache build may take up to 700 MiB on top of the idle process
and a batch of incoming events. 1.5 CPU is likewise the 1 + 0.5 of the two: the event ingest
pipeline and Granian's I/O run on Rust threads besides the Python interpreter, so the process
can use more than one core.

Two ways in, on purpose:

- **People** use the `url` through ingress, `routes: {errors: glitchtip:8000}`, behind the
  [auth](#auth) sign-in and then GlitchTip's own login. Sign-ups and new organizations are off
  (`ENABLE_USER_REGISTRATION`, `ENABLE_SOCIAL_APPS_USER_REGISTRATION`,
  `ENABLE_ORGANIZATION_CREATION` all `false`): GlitchTip lets the first account register and
  closes the door after it.
- **HTTPS behind ingress.** If Django took the requests from ingress for plain HTTP, it would
  build `http://` links and Google sign-in would send a redirect URI that no provider accepts.
  GlitchTip 7 takes the scheme from `X-Forwarded-Proto` of any peer in its ASGI wrapper, and
  GlitchTip loads `ayeops_settings`, which keeps every GlitchTip setting and adds
  `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`, so Django reads the header
  itself as well. `TRUSTED_PROXIES` stays at GlitchTip 7's default `private` (6.x trusted
  every peer): Traefik reaches GlitchTip over the host's Docker network, a private address, so
  the `X-Forwarded-For` it sends still gives the client address that login throttling counts
  and, since 7.0.1, the user IP stored on an event; `X-Real-IP` and the headers of a CDN are no
  longer read.
- **Google sign-in.** When [auth](#auth) uses `provider: google`, the `glitchtip` container
  creates or updates the allauth social app `google` from `AYE_AUTH_CLIENT_ID` and
  `AYE_AUTH_CLIENT_SECRET` after the migrations
  (`manage.py shell --no-imports < /code/google_app.py`), so a fresh install or a restore onto
  an empty database gets the provider back. `--no-imports` keeps the step silent: the shell of
  Django 6.1, which GlitchTip 7 runs, otherwise imports every model and logs how many on
  each start. The app is linked to no site (GlitchTip installs no
  `django.contrib.sites`) and to no organization, since GlitchTip treats an app of an
  organization as an invitation that opens sign-ups through it; with
  `ENABLE_SOCIAL_APPS_USER_REGISTRATION` at `false`, Google only logs in accounts that already
  exist. `ayeops_settings` sets `SOCIALACCOUNT_EMAIL_AUTHENTICATION` and
  `SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT` to `True`, so an existing user whose email
  Google has verified is logged in and connected on the first sign-in instead of landing on
  `/login?socialLoginError=true`. That is safe because Google verifies the emails it returns and
  sign-ups stay closed, so no account can be created or taken over through it. Register
  `<url>/accounts/google/login/callback/` on the OAuth client; `aye permissions` lists it under
  both `auth` and `errors`. With `oidc` or without `auth` on the same host the step is absent.
- **Services** send events to the exposed port over the private network, not through ingress:
  an SDK cannot pass a browser sign-in. The DSN GlitchTip shows uses the `url`; give services
  the same key with the private address instead:
  `http://<public key>@<public_bind>:8095/<project id>`. `ALLOWED_HOSTS` holds the url's host,
  the host's address, `glitchtip`, `localhost` and `127.0.0.1`, so requests by any of these
  names are answered.

Uptime checks and the log store of GlitchTip are switched off: probes and logs have their own
modules. vmagent scrapes `/metrics` (`glitchtip_projects_total` and the
`django_http_*` request metrics), which drives `target-down`.

Variables, all required.

| Variable | Generate with |
|---|---|
| `AYE_ERRORS_SECRET_KEY` | `openssl rand -hex 32` |
| `AYE_ERRORS_DB_PASSWORD` | `openssl rand -hex 24` |
| `AYE_ERRORS_CACHE_PASSWORD` | `openssl rand -hex 24` |

With [mail](manifest.md#mail) set, GlitchTip sends issue alerts and password resets through it
with `AYE_SMTP_USER` and `AYE_SMTP_PASSWORD`; without it, mail is off.

The dump reports as the [backup job](#backups) `errors`: `backup-missing` (no
successful dump for 26 hours, or none since the job was declared) and `backup-failed`. First
run, the DSN, restore and upgrades: [runbook](runbooks/glitchtip.md). `glitchtip-db` and
`glitchtip-backup` stay on one PostgreSQL major; a new one is a
[major upgrade](runbooks/postgres-major-upgrade.md) by dump and restore.

## mcp

An MCP hub: one endpoint that gives an assistant read access to the stack, through a gateway
the manifest picks. Requires `metrics` on the same host. The design, the comparison of the four
gateways and the S3 server choice are in [mcp.md](mcp.md).

| Setting | Default | Meaning |
|---|---|---|
| `provider` | `agentgateway` | `agentgateway`; `contextforge`, `docker` and `microsoft` are accepted and refused by `aye check` as not implemented yet |
| `sources` | required | name (lowercase letters and digits) to source; every tool reaches the client as `<name>_<tool>` |
| `timeout` | `60s` | request timeout of the hub towards a source |

A source has a `kind`, a `description` and the keys of its kind:

| Kind | Runs | Keys |
|---|---|---|
| `grafana` | `mcp-grafana` with `--disable-write`, reading the Grafana of the same host with the [grafana-reader](#grafana-reader) token | `tools`, `allow_write` |
| `victoriametrics` | `mcp-victoriametrics` | `url` (default `http://victoriametrics:8428` with `metrics` as server), `tools` |
| `s3` | `mcp-s3` inside the hub, one process per source | `endpoint` (default the host's Garage), `region` (Garage's, else `us-east-1`), `path_style` (default `true`), `tools`, `allow_write` |
| `mcp` | proxies an MCP server over streamable HTTP or SSE | `url`, `transport` (`http` or `sse`), `token`, `tools` (required: the tools that read), `allow_write` |
| `openapi` | every operation of a spec as a tool named by `operationId` | `spec` (path next to the manifest, JSON or YAML), `url`, `token`, `tools`, `allow_write` |
| `catalog` | `mcp-catalog`: the manifest's catalog and the runbooks of its alerts, read-only, one per host | `tools` |
| `cli`, `mcp` with `image` | not implemented yet, see [mcp.md](mcp.md#how-each-provider-renders) | |

**Read-only by default.** The hub lets through only the tools of `tools`, or the read tools of
the source when `tools` is not set: all of Grafana's read-only mode and of VictoriaMetrics,
`s3_list_buckets`, `s3_list_objects` and `s3_get_object_metadata` of S3, the `GET` and `HEAD`
operations of a spec, the five tools of the catalog. A tool that writes is exposed only from `allow_write`: an S3 write tool
there also turns off `MCP_S3_EXT_READONLY`, a Grafana one is kept with `--enable-write-tools`.
Everything else is removed from `tools/list` and refused when called. Prompts and resources of
the sources are not passed on.

| Service | Limit | Role |
|---|---|---|
| `agentgateway` | 256 MiB, 0.5 CPU | agentgateway `v1.7.0` (`ghcr.io/agentgateway/agentgateway`, Apache-2.0): the hub on `3000` (host port `3010` on `127.0.0.1`), `/mcp` for streamable HTTP and `/sse`; metrics on `15020`, readiness on `15021`, the admin UI off; runs the S3 sources as stdio servers |
| `mcp-grafana` | 128 MiB | Grafana's MCP server (`grafana/mcp-grafana` `2.7.0`), streamable HTTP on `8000` for the hub only (`--allowed-hosts`, a bearer token), metrics and `/healthz` on `9090`; reads `http://grafana:3000` with the Viewer token of `grafana-reader` (`GRAFANA_SERVICE_ACCOUNT_TOKEN_FILE`, read again on every request, so a rotation needs no restart) |
| `mcp-victoriametrics` | 128 MiB | VictoriaMetrics' MCP server `v1.22.0` on `8080`, which has no tools that write |
| `mcp-tools` | 16 MiB | copies the static busybox `1.38.0-musl` into a volume: the wget of the healthchecks, since the hub and mcp-grafana images have no wget (the hub's has no shell either) |
| `mcp-s3-bin` | 16 MiB | with an `s3` source: copies the static `mcp-s3` `v1.5.1` binary and a CA bundle from `ghcr.io/txn2/mcp-s3` into a volume the hub mounts read-only |
| `mcp-catalog` | 64 MiB, 0.1 CPU | with a `catalog` source: `catalog_server.py`, one standard-library Python file on `python:3.13.18-alpine3.25` as user 65534 with a read-only root, streamable HTTP on `8000` for the hub, `/metrics` and `/health` on the same port, no host port |

The hub configuration is `mcp/agentgateway.yaml`, rendered from the manifest: one `mcp` target
per source, `prefixMode: always`, `failureMode: failOpen` (a source that is down only loses its
own tools) and one `mcpAuthorization` allow rule per source. agentgateway reloads it when it
changes, and expands `$VARIABLE` from its environment, so secrets stay in `.env`. The
expansion is textual and happens before the YAML is parsed, so every reference is rendered as a
literal block (`|2-` and the variable on the next line): the parser takes the line as it is,
and a secret may hold quotes, backslashes, `#`, `:`, `$` and spaces. A secret must be one line:
a line break ends the block, and the hub refuses the file (`invalid config` at start,
`mcp-hub-config` on a reload). An S3 source runs with a cleared environment that holds only its
own endpoint and keys. An `openapi` spec is copied to `mcp/openapi/<name>.json`.

**The catalog source.** `aye render` writes `mcp-catalog/catalog.json` from the manifest and
the runbook pages, and `mcp-catalog` serves it read-only; a deploy that changes it restarts the
server. Its tools, `<name>_<tool>` at the client:

| Tool | Answers |
|---|---|
| `list_hosts` | every host with its group, zone, architecture, provider, modules and number of services |
| `list_services` | one row per service (`host/name`): source (`manifest` or `module <name>`), state, criticality, status mark (`public`, `internal`, `none`) and the description, cut to 197 characters and `...` when longer; filters `host`, `group`, `criticality`, `status`, `limit` (default 200) |
| `get_service` | one service's entry: description, host, group, criticality, url, `depends_on`, `clients`, metrics, alert names, log source, status mark, cloud dependencies; `service` is a name, or `host/name` when it runs on several hosts |
| `list_alerts` | the alerts of a service: title, severity, `for`, summary, the expression or the baseline metric, the owning module or service, the runbook name and url |
| `get_runbook` | the runbook of an alert by the alert's name (or by the runbook's): its url and Markdown text |
| `list_deploys` | recent `aye deploy` runs from the [deploy record](deploy.md#deploy-record), newest first: host, time, commit, build time, who ran it, result and the services changed and removed (`null` for a host's first record); filters `host`, `days` (1 to 90, default 7), `limit` (default 50). Only on a host that runs `metrics` with `role: server`: the render then puts its address, `http://victoriametrics:8428`, into `catalog.json` as `metrics_url` and the server asks `last_over_time(ayeops_deploy_timestamp_seconds[<days>d])` over the compose network; elsewhere the tool is not listed and the default allow rule leaves it out, and `aye check` refuses it in `tools` (`mcp-source`) |

The file holds only these fields, picked one by one: no `login`, `checks`, module settings,
host address or `public_bind`, no `.env` value and no variable of `aye permissions`; user names,
passwords and token-like query parameters in a URL or a summary are masked as `***`. The text of
a runbook comes from AyeOps' `docs/runbooks/` for a built-in module (the wheel carries them, so
an installed `aye` serves them too), from the module's `runbooks/` for a local module and from `runbooks/<name>.md` next
to the manifest for an alert of the manifest; without a page, `get_runbook` gives the url. The
catalog has no owner field, so none is served. Design: [mcp.md](mcp.md#the-catalog-source).

Variables:

| Variable | For | Value |
|---|---|---|
| `AYE_MCP_SESSION_KEY` | the hub | `openssl rand -hex 32`; agentgateway's `SESSION_KEY`, which encrypts the MCP session ids it hands out (without it, agentgateway tries to write a generated key into its read-only `/config`) |
| `AYE_MCP_GRAFANA_SERVER_TOKEN` | `grafana` | `openssl rand -hex 32`; the hub sends it to mcp-grafana |
| `AYE_MCP_<NAME>_ACCESS_KEY_ID`, `AYE_MCP_<NAME>_SECRET_ACCESS_KEY` | `s3` | a key that can only read: on Garage `garage key create mcp-ro` and `garage bucket allow --read --key mcp-ro <bucket>`, on R2 an Object Read token |
| `AYE_MCP_<NAME>_TOKEN` | `mcp`, `openapi` with `token: true` | the bearer token the hub sends to that source only |

How clients reach it. **The supported way is the loopback port over ssh**: the hub publishes
`3000` only as `127.0.0.1:3010` on its host and asks for no credentials itself, so the people
who can ssh to the host can use the tools, and so can the containers on the host's compose
network, which reach `agentgateway:3000` directly.

```sh
ssh -N -L 3010:127.0.0.1:3010 central
claude mcp add --transport http aye http://127.0.0.1:3010/mcp
```

On the host itself, the autopilot included, the same URL works without the tunnel. Any MCP
client that speaks streamable HTTP (`/mcp`) or SSE (`/sse`) connects the same way.

A route through ingress, `routes: {hub: agentgateway:3000}`, works for a browser behind the
[auth](#auth) sign-in like every route, but MCP clients do not do oauth2-proxy's browser
sign-in, so they are answered by the sign-in and never reach the hub; it is not a way for MCP
clients yet. `aye check` refuses the route in `auth.open` (rule `mcp-open`), since that would
hand the tools to anyone who reaches the name. Sign-in for MCP clients through the same OIDC
provider is on the [roadmap](roadmap.md#mcp-hub).

The total size and the age of the newest backup below a prefix come from `s3_list_objects`,
which returns each object's size and modification time, up to 1000 keys a call.

Metrics: `agentgateway_mcp_requests_total` (labels `method`, `server`, `resource`,
`resource_type`) for every call, `agentgateway_config_synchronized`,
`mcp_server_operation_duration_seconds` of mcp-grafana, `mcp_victoriametrics_call_tool_total`
(with `is_error`) and `ayeops_mcp_catalog_requests_total`, `ayeops_mcp_catalog_tool_calls_total`
(`tool`, `outcome`) and `ayeops_mcp_catalog_entries` (`kind`) of mcp-catalog. Every call is a line in the hub's log with the tool and the target. Alerts: `mcp-hub-down`, `mcp-hub-config` (the
hub rejected a new configuration and serves the old one), `target-down` for the sidecars,
and [`grafana-reader-failing`](runbooks/grafana-reader-failing.md) for the token mcp-grafana
reads; [runbook](runbooks/mcp-hub.md).

## objectstore

A self-hosted store for the [off-site copies](#offsite) of other hosts. Requires `metrics` on
the same host. Put it on a host in another place than the hosts it backs up: another provider,
another country, at least another building. Two providers:

- `garage` (default): [Garage](https://garagehq.deuxfleurs.fr) `v2.6.0` (`dxflrs/garage`), an
  S3 store with one node and one bucket with a size quota. Every agent holds the same key, and it
  can read, write and **delete** in the whole bucket: whoever takes over **one** backed-up host
  can wipe the copies of **every** host on the store. Garage cannot be
  downgraded since `v2.5.0`: once a store has run it or a later one, do not go back to an older
  image.
- `rest-server`: restic's [REST server](https://github.com/restic/rest-server) `0.15.0`
  (`restic/rest-server`) with `--append-only --private-repos`. A backed-up host can add
  snapshots and read its own repository, and cannot delete or overwrite anything, not even
  through restic. Retention runs on the store host instead. **Use it for backups whose loss
  matters**; keep Garage when something needs S3.

| Setting | Default | Meaning |
|---|---|---|
| `provider` | `garage` | `garage` or `rest-server` |
| `quota` | `40g` | maximum size in `m`, `g` or `t` (binary units): Garage's bucket quota, or rest-server's `--max-size` for the whole store; writes beyond it fail |
| `data_dir` | none | host path for the data instead of the `objectstore-data` (Garage) or `reststore-data` (rest-server) volume, e.g. a second disk; rest-server needs it owned by root |
| `expose` | `[]` | publishes the API on `public_bind`, required for agents on other hosts: `3900` for Garage, `8000` for rest-server |
| `bucket` | `offsite` | Garage only: the bucket Garage creates on its first start; every agent writes below `<bucket>/<its host>` |
| `region` | `garage` | Garage only: the S3 region Garage answers with; agents get it as `AWS_DEFAULT_REGION` |
| `meta_dir` | none | Garage only: host path for the metadata instead of the `objectstore-meta` volume |
| `prune_schedule` | `11:00` | rest-server only: UTC time of day of the daily `forget` and `prune`; keep it away from the agents' `schedule`, a prune locks the repository |

The rule `objectstore-provider` rejects a setting of the other provider.

### Garage

| Service | Limit | Role |
|---|---|---|
| `garage` | 256 MiB, 1 CPU | S3 API on `3900`, admin API and Prometheus metrics on `3903` (host port on `127.0.0.1` only) |
| `garage-admin` | 32 MiB | keeps the bucket quota equal to `quota` through the admin API every 5 minutes, metrics on `9132` |

Garage starts with `server --single-node --default-bucket`: on the first start it creates a
single-node layout (zone `dc1`, capacity the size of the data disk), the access key from
`AYE_OBJECTSTORE_ACCESS_KEY_ID` and `AYE_OBJECTSTORE_SECRET_ACCESS_KEY` with read, write and
owner rights on the bucket, and the bucket. Garage grants rights per key and bucket, not per
prefix, so `<bucket>/<its host>` keeps the hosts' repositories apart and does not protect one
from another; `aye check` warns with `offsite-shared-key` when more than one host writes to the
store. The other hosts' data stays unreadable, since each repository has its own restic
password, and stays deletable. Every later start finds them and changes nothing,
so there is no init step to forget. The configuration is `objectstore/garage.toml`: SQLite
metadata with `metadata_fsync` and `data_fsync` (a backup store must survive a power cut),
`replication_factor = 1`, and no zstd compression, since restic data is encrypted and does not
compress. The RPC port `3901` is never published.

`garage-admin` runs `objectstore/objectstore_admin.py` (Python standard library) with the admin
token: `GetBucketInfo` by the bucket's alias, `UpdateBucket` when the quota differs from the
setting. It serves `ayeops_objectstore_bucket_bytes`, `ayeops_objectstore_bucket_objects`,
`ayeops_objectstore_bucket_quota_bytes`, `ayeops_objectstore_admin_ok` and
`ayeops_objectstore_admin_last_success_timestamp_seconds`, each with a `bucket` label, on
`9132/metrics` (job `garage-admin`). Changing `quota` and redeploying is all a resize takes.

Variables, all required:

| Variable | Generate with |
|---|---|
| `AYE_OBJECTSTORE_RPC_SECRET` | `openssl rand -hex 32`, exactly 64 hex characters |
| `AYE_OBJECTSTORE_ADMIN_TOKEN` | `openssl rand -base64 32` |
| `AYE_OBJECTSTORE_ACCESS_KEY_ID` | `echo GK$(openssl rand -hex 12)`, Garage's own key format |
| `AYE_OBJECTSTORE_SECRET_ACCESS_KEY` | `openssl rand -hex 32` |

Metrics are scraped as job `garage` from `garage:3903/metrics` without a token; the admin port
is published on loopback only. Alerts: `objectstore-down` (no successful scrape for 5 minutes,
critical, also on silence), `objectstore-unhealthy` (`cluster_healthy` is 0),
`objectstore-quota` (bucket above 80 % of its quota for 30 minutes), `objectstore-admin` (quota
and usage not reconciled for an hour). Operating it: [runbook](runbooks/offsite.md).

### rest-server (append-only)

| Service | Limit | Role |
|---|---|---|
| `rest-server` | 128 MiB, 1 CPU | restic REST API on `8000`, `--append-only --private-repos --prometheus`, read-only root, no capabilities |
| `reststore-admin` | 512 MiB, 1 CPU | daily `forget` and `prune` of every client's repository with that client's policy, sizes against the quota, metrics on `9133` (loopback) |
| `reststore-restic` | 64 MiB | copies the static restic `0.20.0` binary into a volume `reststore-admin` mounts read-only |
| `offsite-drill` | 1 GiB, 2 CPUs | only with a client's `restore_drill`: restores its newest snapshot into a throwaway PostgreSQL, no network, repository read-only; see [restore drill](#restore-drill) |

**Users.** Every host whose `offsite` target is this host gets a user of its own name and a
repository at `/<host>/`; `--private-repos` keeps it out of the others. A second user,
`metrics`, may read `/metrics` only. At every start `rest-server` builds the htpasswd file
(bcrypt, `htpasswd -B`) in a tmpfs from the variables below: the hashes never touch a disk,
the passwords never appear on a command line, and nothing is committed. `TMPDIR` points at the
same tmpfs, since `htpasswd` needs a temporary file and the rest of the container is read-only. Adding a client host
and redeploying adds its user.

**Retention on the store side.** The agent on a client host cannot delete, so it no longer
runs `forget`/`prune`. `reststore-admin` does, once a day at `prune_schedule`, straight on the
repository directory (`restic -r /data/<host>`, the local backend, not through the append-only
API): `unlock`, `forget --dry-run` to list the snapshots, a check of that list, the policy on UTC
dates (below), `forget` of exactly the ids it drops, then `prune`. That needs the repository password, so **the store host holds a key to every client's
repository**. The trade-off, honestly:

- A taken-over **client** host can add snapshots and fill the quota, and cannot delete or
  rewrite old ones, nor make the store delete them early (below). This is the case the module
  closes. Copies still age out by the policy. The current month and the month in which the bad
  copies began use one monthly count each, so the last good copy goes between
  `keep_monthly - 2` and `keep_monthly - 1` months after the first bad one: with the default
  policy after 29 to 62 days, with `keep_monthly: 4` after 60 to 92. Act on the client's alerts
  within the shorter time.
- A taken-over **store** host can read and delete every copy on it. It always could delete
  (it holds the disk); the repository password adds reading. Keep the store host more locked
  down than the clients, and give it a key of its own with `restic key add` so the client's
  password never has to live there and either key can be removed without the other (see
  [append-only off-site copies](runbooks/offsite-append-only.md#a-key-for-the-store)).
- The restore test stays on the client: it only reads, it exercises the path a real restore
  takes (that host, its credentials, the network), and it needs no extra secret on the store.

**Forged snapshots.** The client writes the time of a snapshot, so a policy that keeps the
newest one of each day, week and month could be fed back-dated snapshots until it drops every
real one. Three things prevent that:

- The policy is `--keep-within <N>d` plus the client's `--keep-daily`, `--keep-weekly` and
  `--keep-monthly`, with N the client's `keep_daily` and at least 7: every snapshot of the last
  week stays, not only the newest of each day, as restic advises for append-only repositories.
- `reststore-admin` applies the policy itself, by the UTC date of each snapshot. restic takes the
  day, ISO week and month in the UTC offset the snapshot records, which the client also writes,
  so snapshots taken seconds apart could use up several weekly or monthly counts.
- `reststore-admin` remembers the snapshots of its previous pass (`baselines.json` in the
  `reststore-state` volume) and looks at the new ones. When one is not newer than the newest it
  has seen, or lies more than an hour in the future, or when there are more than one per day
  begun since that pass plus two, it removes nothing, writes the ids to `suspect-<host>` in the
  same volume and sets `ayeops_reststore_suspect_snapshots`, and
  [`reststore-suspect-snapshots`](runbooks/reststore-suspect-snapshots.md) fires. The refusal
  does not end with time: a listed snapshot stays suspect until someone removes it or adds its
  id to `accepted-<host>`. The first pass that finds a snapshot only records what is there.

**Transport.** The repository URL is `rest:http://<address>:8000/<host>/`: plain HTTP with
basic auth, so `address` and `public_bind` must be on a private network that encrypts on the
wire (Tailscale, WireGuard), as with Garage. restic encrypts the content itself either way;
what HTTP would expose on an open network is the basic-auth password, which lets one add
snapshots, never delete them.

Variables on the store host, all required:

| Variable | Value |
|---|---|
| `AYE_RESTSTORE_<HOST>_PASSWORD` | per client (`<HOST>` upper-cased, `-` as `_`): the rest-server password of that host, `openssl rand -base64 33`; the same value is the client's `AYE_OFFSITE_REST_PASSWORD` |
| `AYE_RESTSTORE_<HOST>_RESTIC_PASSWORD` | per client: a restic key to that host's repository, ideally one made with `restic key add` for the store |
| `AYE_RESTSTORE_METRICS_PASSWORD` | `openssl rand -base64 33`, the `metrics` user's password |

Metrics on `reststore-admin:9133/metrics` (job `reststore-admin`): rest-server's own
`rest_server_*` families, fetched with the `metrics` user, follow
`ayeops_reststore_server_up`, `ayeops_reststore_data_bytes`, `ayeops_reststore_quota_bytes`, and
per `repo` label `ayeops_reststore_repo_initialized`, `ayeops_reststore_repo_bytes`,
`ayeops_reststore_maintenance_ok`, `ayeops_reststore_maintenance_last_success_timestamp_seconds`
(0 until the first success), `ayeops_reststore_maintenance_last_attempt_timestamp_seconds`,
`ayeops_reststore_snapshots`, `ayeops_reststore_retention_ok` (not before the second pass) and
`ayeops_reststore_suspect_snapshots`. A repository that does not
exist yet is skipped until its client's first copy runs `restic init`. Alerts:
`reststore-down` (rest-server does not answer the admin for 5 minutes, critical, also on
silence), `reststore-maintenance` (forget or prune failed or was refused, kept more than the policy, or
has not passed for 50 hours), `reststore-suspect-snapshots` (a client added snapshots that look
forged, critical), `reststore-quota` (store above 80 % of `quota`). Setup and moving from
Garage: [runbook](runbooks/offsite-append-only.md).

## backups

The metrics contract of a host's dump jobs: the host's own `pg_dump`, `mysqldump` or `tar`, and
the built-in dumps of [secrets](#secrets), [errors](#errors) and the
[metrics store](#backup-of-the-store). Every job runs its command
through the wrapper `backups/backup_run.sh` (POSIX sh), which writes start, end, success, size
and duration into the [node](#node) textfile directory; the manifest declares the job with its
cron schedule, and `aye check` turns the schedule into the age after which a job without a
success counts as failed. Silence is not success: a job that stopped, hangs or never ran alerts
like one that fails. Requires `metrics` and `node` on the same host, and a node `textfile_dir`
when the manifest declares jobs of its own (rule `backup-textfile`). The
[sentinel's digest](#backup-digest) lists every job once a day, so that "all backups fresh" also
arrives.

A job with a `command` is installed by the kit: `aye render` writes a systemd timer and service
for it, and `aye deploy` puts them in place, so the schedule is written once, in the manifest.
A job with a `database` instead names a PostgreSQL datasource of [grafana](#grafana), and the
kit writes the `pg_dump` too, see [database jobs](#database-jobs). A job without either is only
declared, for a dump that cron or your own unit already runs.

```yaml
node:
  textfile_dir: /var/lib/ayeops/textfile
backups:
  timezone: Europe/Berlin
  jobs:
    acme-db:
      schedule: "30 4 * * *"
      grace: 1h
      output: /var/backups/acme/acme-$(date -u +%Y%m%dT%H%MZ).dump
      command: >-
        runuser -u postgres -- pg_dump --format=custom --file=/var/backups/acme/acme.tmp acme
        && mv /var/backups/acme/acme.tmp "$AYE_BACKUP_OUTPUT"
        && find /var/backups/acme -name 'acme-*.dump' -mtime +14 -delete
```

The command dumps into a `.tmp` name and renames it when it is complete: `pg_dump` opens its file
before it connects, so a dump written straight to `$AYE_BACKUP_OUTPUT` leaves an empty or half
file under the name of a good one when the host goes down or the job is killed in the middle.

| Setting | Default | Meaning |
|---|---|---|
| `jobs` | `{}` | map of job name (`^[a-z][a-z0-9_-]{0,39}$`, the `backup` label) to `{schedule, grace, command, output, min_bytes}`, or to a [database job](#database-jobs); a name may not be one of the built-in dumps on the same host (rule `backup-name`) |
| `jobs.<name>.schedule` | required | the five cron fields the job runs at, in `timezone`: numbers, `*`, ranges, lists and steps (`30 4 * * *`, `0 */6 * * *`, `15 2 * * 1-5`); no names or `@daily`. Day of month and day of week combine as in cron: either matches when both are restricted |
| `jobs.<name>.grace` | `2h` | minutes or hours (`30m`, `2h`) a run may take and start late; the missing threshold is the longest gap between two scheduled starts plus `grace` |
| `jobs.<name>.command` | none | one line of `sh` that writes the dump, run as root by the job's systemd service; a failed stage of a pipeline fails it, see [pipelines](#pipelines); with it, `output` is required |
| `jobs.<name>.output` | none | absolute path of the file or directory the command writes, the wrapper's `-o`. `sh` expands it at the start of each run inside double quotes, so `$(date ...)` works and `"`, `\` and a backquote are refused; the command finds the result in `$AYE_BACKUP_OUTPUT`. [offsite](#sources) copies one file per job, so `aye check` refuses a directory as the source of an off-site copy |
| `jobs.<name>.min_bytes` | none | smallest size in bytes of a good `output`: a run that leaves less fails, whatever the command exits with; needs a `command` or a `database` |
| `jobs.<name>.database` | none | instead of `command`: the `uid` of a `postgres` entry under `grafana.datasources` of any host, dumped with `pg_dump` (rule `backup-database`); with it, `version` is required, see [database jobs](#database-jobs) |
| `jobs.<name>.version` | required with `database` | major of the `pg_dump`, `14` to `19`: the server's major, so the dump restores into it; the database jobs of one host share it |
| `jobs.<name>.user`, `jobs.<name>.password_env` | the datasource's | the login of the dump instead of the datasource's, whose role usually reads only what the dashboards query; `password_env` names the variable that holds the password and needs `user` |
| `jobs.<name>.directory` | `/var/backups/<name>` | absolute directory the dumps go to, `<name>-<YYYYmmddTHHMMZ>.dump`; no `$`, `:`, `"`, `\` or backquote |
| `jobs.<name>.keep_days` | `14` | dumps of the job older than this many days are deleted after each successful dump |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | IANA zone of the schedules: the zone of the rendered timers, and of the host's cron for a job without a `command` |
| `interval` | `300` | seconds between rewrites of the declaration file |

**The threshold.** `aye check` walks four years of the schedule from 2027 in `timezone` and
takes the longest gap between two consecutive starts: `86400` for a daily job in UTC, `90000`
in a zone with summer time (the night the clocks go back has 25 hours), three days for a
weekday job, 31 days for a monthly one. Plus `grace`, that is the job's
`ayeops_backup_max_age_seconds`. A schedule that does not parse, or fires less than twice in
four years (`0 0 30 2 *`, `0 0 29 2 *`), fails rule `backup-schedule`.

**The RPO.** A service names the job that dumps it in its [`data`](manifest.md#data) block, with
the `rpo` it promises. `aye check` then refuses a job whose threshold exceeds that `rpo` (rule
[`backup-rpo`](rules.md#data-rules)), and the job's `ayeops_backup_max_age_seconds` is the
shorter of the threshold and the `rpo`. `backup-jobs` also writes the declared `rpo` as
`ayeops_backup_rpo_seconds` (from `AYE_BACKUP_RPO`, `name=seconds` like `AYE_BACKUP_JOBS`); the
table **Last good dump against its RPO** on the Reliability dashboard shows, for every job with an
`rpo`, the age of its last success, the `rpo` and the age as a share of it, orange from 80 % and
red from 100 %.

**The timer.** For a job with a `command`, `aye render` writes three files under `backups/`:

| File | Content |
|---|---|
| `systemd/ayeops-<host>-backup-<name>.timer` | `OnCalendar=` lines of the schedule in `timezone`, `Persistent=true` (a run missed while the host was off starts at boot), `WantedBy=timers.target` |
| `systemd/ayeops-<host>-backup-<name>.service` | `Type=oneshot`, `ExecStart=/bin/sh /opt/ayeops/<host>/backups/jobs/<name>.sh`, `Nice=10`, best-effort I/O at the lowest priority, as root |
| `jobs/<name>.sh` | sets and exports `AYE_BACKUP_OUTPUT` from `output`, then runs `backup_run.sh -d <textfile_dir> -o "$AYE_BACKUP_OUTPUT" <name> /bin/sh -c '<command>'`, with `-m <min_bytes>` when the job sets it and a shell with `pipefail` when the command has a pipe |

The schedule converts field by field: each cron field becomes the sorted list of its values
(`*/15` minutes is `00,15,30,45`, `1-5` weekdays is `Mon,Tue,Wed,Thu,Fri`), a full range becomes
`*`, and the zone goes at the end, so `30 4 * * *` in Berlin is
`OnCalendar=*-*-* 04:30:00 Europe/Berlin`. systemd then follows the zone's summer time itself, as
the threshold above assumes. When day of month and day of week are both restricted, cron runs on
either, and a calendar line requires both, so the timer gets two lines: `0 1 1,15 * 1` is
`*-*-01,15 01:00:00 <zone>` and `Mon *-*-* 01:00:00 <zone>`. `systemd-analyze calendar
'<line>'` on the host prints the next run of a line; a systemd too old for a zone in a calendar
expression refuses it, and the deploy then fails at the timers step.

`aye deploy` ships the three files with the rest of the render and, after `docker compose up`,
runs the timers step (see [deploy](deploy.md)): the units go to `/etc/systemd/system`, systemd
reloads when one changed, each timer is enabled and started, a changed one restarted, and units
of the host that left the render are disabled and deleted; when that fails, the next deploy
runs the step again, since the swap names the units still installed. systemd starts no second
run of a service that is still active, so a slow dump never overlaps the next one. The command, its
output and its exit code are in `journalctl -u ayeops-<host>-backup-<name>.service`. A host
prepared by [host-init](host-init.md) before backup timers existed needs its host-init script
run again for the `timers` step; `aye doctor` says so.

Units name `/opt/ayeops/<host>`, so a host with timers deploys only there (`--dir` elsewhere is
refused before any ssh call). A host without systemd (Alpine with OpenRC) keeps `command` out of
the manifest and runs the job from its own cron with the same `schedule`.

**The wrapper.** `aye render` writes it to `backups/backup_run.sh`, so on the host it sits at
`/opt/ayeops/<host>/backups/backup_run.sh`. A job runs

```sh
backup_run.sh [-d textfile_dir] [-m min_bytes] -o <output> <name> <command> [argument...]
```

as root (the textfile directory belongs to root) and drops privileges in the command, for
example `sudo -u postgres` or `runuser`. `-d` defaults to `AYE_TEXTFILE_DIR`, else
`/var/lib/ayeops/textfile`. `-o` is the file or directory the command writes: a run succeeds
when the command exits 0 **and** something at or below `-o` is newer than one second before the
start of the run and the size is above 0, or at least `-m` bytes when it is given, so a dump
that exits 0 and writes nothing, or writes elsewhere, fails. The second of slack is for busybox `find -newer`, which compares whole
seconds: a dump written within the second the run started would otherwise count as old. When a run
fails, the file it left at `-o` moves to `<name>.failed` in the same directory, over the one of
the failure before, so half a dump never stands among the good ones; a directory stays as it is,
and so does a file the run did not touch. The wrapper does not notice another run of the same job:
two that overlap and write the same file spoil it, and when one of them fails, it sets aside the
file the other is still writing or has just written. So do not start a run by hand while the
scheduled one is active, and give runs that can overlap different output names. The
wrapper exits with the command's code, 1 for a success without fresh output, and 75 when the
dump worked but the metrics could not be written (the dump still runs then). A job without a
`command`, called by cron as `30 4 * * * /usr/local/bin/acme-dump`:

```sh
#!/bin/sh
out=/var/backups/acme/acme-$(date -u +%Y%m%dT%H%MZ).dump
exec /opt/ayeops/edge/backups/backup_run.sh -o "$out" acme-db \
  runuser -u postgres -- pg_dump --format=custom --file="$out" acme
```

A file name with `date` belongs in a script: cron treats `%` in a crontab line as a newline.
Keep that cron line and `schedule` the same; the kit does not see it.

Metrics of a job, in `ayeops_backup_job_<name>.prom`, each with the label `backup`:
`ayeops_backup_last_start_timestamp_seconds`, `ayeops_backup_running` (1 from the start to the
end of a run; a killed run stays at 1), `ayeops_backup_last_end_timestamp_seconds`,
`ayeops_backup_last_duration_seconds`, `ayeops_backup_last_size_bytes` (a file's bytes, a
directory's `du -sk` times 1024), `ayeops_backup_last_exit_code`,
`ayeops_backup_last_run_success` and `ayeops_backup_last_success_timestamp_seconds` (the end of
the last successful run, kept across failed runs). The file is written to a temporary name and
renamed, so a scrape never reads half of it.

**Built-in dumps.** A module that dumps its own database declares the job in its
`module.yaml` (`backup_jobs`: name, service, schedule over its settings, zone, grace, and
`when`, a setting that must be true for the job to exist), and its dump container runs
`pg_dump`, or `tar` of a snapshot for the metrics store, through the same wrapper, mounted from
`backups/backup_run.sh`.
So `secrets` with Infisical and `errors` require `backups` on their host (`backups: {}` is
enough), as does
`metrics` with `backup: true` (rule `metrics-backup`), and their dumps report under the label
of the module:

| Job | Service | Schedule | Threshold |
|---|---|---|---|
| `secrets` | `infisical-backup` | `0 <backup_hour> * * *` UTC | `93600` (26 hours) |
| `errors` | `glitchtip-backup` | `0 <backup_hour> * * *` UTC | `93600` (26 hours) |
| `metrics` | `victoriametrics-backup` | `0 <backup_hour> * * *` UTC, only with `backup: true` | `93600` (26 hours) |

The container still decides when to dump (today's dump missing and the UTC hour at
`backup_hour`, checked every 5 minutes) and still writes `<dump>-<YYYYmmddTHHMMZ>.dump` through
a dot-file renamed into place, so [offsite](#offsite) picks up the newest dump as before. They
replace `secrets-backup-stale` and `errors-backup-stale` and the `ayeops_secrets_backup_*` and
`ayeops_errors_backup_*` metrics: `backup-missing` is the same 26 hours, now also for a dump
that never ran, and `backup-failed` adds the failed run.

| Service | Limit | Role |
|---|---|---|
| `backup-jobs` | 16 MiB | busybox `1.38.0`, no network, read-only root, no capabilities: every `interval` writes `ayeops_backups.prom` with `ayeops_backup_max_age_seconds` and `ayeops_backup_declared_timestamp_seconds` (when the job was first declared, kept across rewrites) per declared job, the built-in dumps of the host included, and `ayeops_backup_rpo_seconds` per job a service's `data` gives an `rpo` |

The declaration is what makes a job that never ran visible: without it there would be no series
to miss. A job removed from the manifest leaves the declaration on the next rewrite, and its
old file no longer alerts, because both alerts join on `ayeops_backup_max_age_seconds`.

Alerts: `backup-failed` (warning: the last run failed or left no fresh output, for 5m; it
clears with the next success) and `backup-missing` (critical, also on silence: no success for
longer than `max_age_seconds`, counted from the last success or, for a job that never
succeeded, from its declaration, for 10m). Runbooks: [backup-failed](runbooks/backup-failed.md),
[backup-missing](runbooks/backup-missing.md). The [offsite](#offsite) module copies the newest
dump of every job its `source` names afterwards; put its `schedule` after the dumps' end plus
`settle_minutes`. The Reliability
dashboard shows the time since the last success of every job, and next to the `rpo` of the jobs
a service declares one for.

### Pipelines

Plain `sh` gives a pipeline the exit code of its last stage: when the database refuses the
login, `mysqldump shop | gzip > "$AYE_BACKUP_OUTPUT"` leaves a valid 20-byte archive of nothing
and exits 0. So a `command` with a `|` runs with `pipefail`, in `/bin/sh` where it knows the
option and else in `bash`; a host with neither fails the run. Then the first failed stage fails the command, and what follows `&&` does not run:

```yaml
command: mysqldump --single-transaction shop | gzip > "$AYE_BACKUP_OUTPUT" && find /var/backups/shop -mtime +14 -delete
output: /var/backups/shop/shop-$(date -u +%Y%m%dT%H%MZ).sql.gz
min_bytes: 1000000
```

- Join the steps with `&&`: after `;` the command goes on past a failed dump, deletes old dumps
  and exits with the code of its last step.
- A stage that stops reading early (`... | head -n 1`) ends the one before it with a broken
  pipe, code 141, which now fails the command too.
- `min_bytes` does not depend on the exit code. Set it to a size no real dump of the database goes
  below; it catches a tool that fails and still exits 0.
- A script of your own, called by cron through the wrapper, sets `pipefail` itself
  (`#!/bin/bash` and `set -o pipefail`) and passes `-m`.

### Database jobs

The manifest already knows the PostgreSQL databases Grafana reads: each `postgres` entry of
[`grafana.datasources`](#grafana) has an address, a database, a login and the variable with its
password. A job names one by its `uid`, and the kit writes the dump:

```yaml
backups:
  jobs:
    acme-orders:
      schedule: "0 3 * * *"
      database: acme-orders
      version: 18
      user: acme_dump
      password_env: AYE_ACME_DUMP_PASSWORD
```

It becomes a job with a timer like one with a `command` (the schedule, `grace`, the wrapper, its
metrics and both alerts are the same), whose `output` is
`<directory>/<name>-$(date -u +%Y%m%dT%H%MZ).dump`, `/var/backups/<name>` by default. The job
script runs, through the wrapper,

```sh
docker compose -f /opt/ayeops/<host>/compose.yaml exec -T backup-dumps \
  sh /backups/db_dump.sh "$AYE_BACKUP_OUTPUT" <address> <port> <database> <user> <password_env> <sslmode> <keep_days>
```

so the dump runs in `backup-dumps`, a container of the host's compose project on the official
`postgres:<version>-alpine` image (the same pins as the [restore drill](#restore-drill)) that
does nothing but wait for it. `db_dump.sh` runs
`pg_dump --format=custom --no-password` with `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`,
`PGSSLMODE` (`require` with the datasource's `tls`, else `prefer`) and `PGPASSWORD` read from the
container's environment under the name `password_env`, umask `077`, into
`.<file>.tmp` beside the dump, renamed into place only after `pg_dump` exits 0, so
[offsite](#offsite) never picks up half a dump; then it deletes the job's dumps (exactly
`<name>-<YYYYmmddTHHMMZ>.dump`) older than `keep_days`. Its errors and its exit code are in
`journalctl -u ayeops-<host>-backup-<name>.service`, with the wrapper's.

The credentials go the way the datasource's do: compose requires each `password_env` from the
host's `.env` (`${VAR:?}`) and passes it into `backup-dumps`, so no password lands in a rendered
file, and the variable shows up in the host's `.env.example` and in
[`aye permissions`](host-init.md#aye-permissions) with the grant a dump needs: membership in
`pg_read_all_data` (PostgreSQL 14 and later). The datasource's own role usually reads only the
tables the dashboards query, hence `user` and `password_env` on the job: with `user` the job takes
both from itself, without it both from the datasource.

`backup-dumps` joins the compose network of the host like Grafana does on its own host, so the
datasource's `url` must be reachable from the job's host as written (rule `backup-database`): an
address or a DNS name works from any host, a bare name such as `shop-db:5432` is a service on the
compose network of the Grafana host and works only for a job there, and `localhost` or `127.x`
is the container itself. The rule also refuses a `uid` no grafana declares, a datasource that is
not `postgres`, and two database jobs of one host with different `version`s, since they share the
container. The dump directories are mounted into it at the same paths and belong to root (docker
creates a missing one so); point an [offsite](#offsite) `source` at `<directory>/<name>-[0-9]*.dump` to
copy the newest dump off the host.

| Service | Limit | Role |
|---|---|---|
| `backup-dumps` | 256 MiB, 1 CPU | only with a database job on the host: `postgres:<version>-alpine` running `sleep`, read-only root, a 16 MiB `/tmp`, no capabilities, `no-new-privileges`, 64 processes; healthy while `pg_dump --version` answers |

`pg_dump` of a newer major reads an older server, but its archive restores only into its own
major or a newer one: take the server's major, and the same one for a
[restore drill](#restore-drill) of the copy. Like every timer job, a database job needs systemd
on its host.

## offsite

Encrypted, deduplicated copies of the newest dump of a host's backup jobs in another place, with
[restic](https://restic.net) `0.20.0`. The target is the [objectstore](#objectstore) of another
host or any restic repository URL (Backblaze B2, Cloudflare R2, MinIO, a REST server), so moving
to a provider is a change of `target`. Requires `metrics` and `node` on the same host.

| Setting | Default | Meaning |
|---|---|---|
| `source` | required | what to copy, see [sources](#sources): a map of [backups](#backups) job name to the absolute glob of its dumps, or one glob, e.g. `/var/backups/trofey/*.fc`, for a host with one kind of dump; the newest settled match of every glob is copied, its directory is mounted read-only |
| `target` | required | `{host: <name>}` for the objectstore of that host, or `{url: <restic repository>}` such as `s3:https://<endpoint>/<bucket>/<prefix>`; add `append_only: true` to a `url` target whose key cannot delete (a B2 key without `deleteFiles`, another append-only REST server) |
| `schedule` | `05:30` | local time of day from which the daily copy runs; put it after the dump |
| `timezone` | the manifest's [`timezone`](manifest.md#top-level) | IANA zone of `schedule`, also the `TZ` restic stamps snapshots with |
| `keep_daily`, `keep_weekly`, `keep_monthly` | `7`, `4`, `3` | `restic forget` policy; at least one above 0 |
| `restore_test_days` | `7` | days between restore tests |
| `settle_minutes` | `15` | a file modified more recently is still being written and waits |
| `retry_minutes` | `60` | wait after a failed run before the next attempt |
| `verify` | `pg_dump` | `pg_dump` copies only files that start with the custom-format header `PGDMP` and checks it again after a restore; `none`, for every other format, checks the sha256 only; an entry of `source` can set its own |
| `quota`, `region` | none | with a `url` target: the provider's quota for `offsite-quota` and its region; with a `host` target both come from the objectstore |
| `restore_drill` | none | restore the newest copy into a throwaway database on the store and check it, see [restore drill](#restore-drill) |

| Service | Limit | Role |
|---|---|---|
| `offsite` | 512 MiB, 1 CPU | the agent, `offsite/offsite_agent.py` on Python 3.13 (standard library), read-only root, no capabilities |
| `offsite-restic` | 16 MiB | copies the static restic binary from `restic/restic` into the `offsite-restic` volume the agent mounts read-only, then sleeps |

With `target: {host: central}` the repository is
`s3:http://<central address>:3900/<bucket>/<this host>` on Garage, or
`rest:http://<central address>:8000/<this host>/` on rest-server with
`RESTIC_REST_USERNAME=<this host>` and the password from `AYE_OFFSITE_REST_PASSWORD`: plain
HTTP, so the address must be on a private network that encrypts on the wire (WireGuard,
Tailscale); restic encrypts the content itself either way. The rule `offsite-target` checks
that the target is another host in another `zone` when both name one, runs the objectstore,
exposes its port and has an `address`.

### Sources

One glob copies one file: its newest match. A host that dumps more than one database gives each
job its own entry, named like the job:

```yaml
offsite:
  source:
    acme-db: /var/backups/acme/acme-[0-9]*.dump
    shop: {files: /var/backups/shop/*.sql.gz, verify: none}
  target: {host: central}
```

Every day's snapshot then holds the newest dump of every job. `aye check` holds the settings to
that:

- a key is a job of the host's `backups` module, a built-in dump (`secrets`, `errors`, `metrics`)
  included, and no two globs can match the same file (rule `offsite-source`);
- a service with `offsite` in the `copies` of its [`data`](manifest.md#data) needs a glob that
  matches the dumps of its job and of no other job on the host (rule `backup-placement`). With one
  glob for the host, that also refuses a second job with such a service;
- without such a service, two jobs whose dumps match one glob are a warning (`offsite-source`),
  since only the newest file of both leaves the host;
- a job whose `output` is the directory of its glob is refused for such a service, and a warning
  without one: of the files it writes there only the newest would leave the host. Write one
  archive and set `output` to it, or declare one job per dump. A job that makes a new directory
  every run (`/var/backups/acme/acme-$(date +%F)`) looks like one that writes a file, and the
  agent then fails with `no settled file matches`, since it copies files only;
- a single glob no job of `backups` is known to write is a warning (`offsite-source`): the kit then
  expects a new file every 24 hours, see below.

**What is not a dump.** The agent passes over a file that is smaller than the job's `min_bytes`
(empty without one; not applied to a job that writes a directory), a file without the `PGDMP`
header where `verify` is `pg_dump`, and every name that ends in `.tmp` or `.failed`, the file a
failed run left. It logs `skipped <file>: <reason>` and takes the newest good file instead, which
counts only when it is the one [due](#sources).

**When a dump is due.** From the job's `schedule` and the offsite `schedule`, `timezone` and
`settle_minutes`, `aye render` computes how old the job's newest dump may be when the daily copy
starts: 1 hour for a dump at 04:30 and a copy at 05:30, 6 days and 1 hour for a weekly one. A
dump older than that at the slot is yesterday's: the agent does not send it again, the run fails
with `no dump newer than <time> matches <glob>` and is tried again every `retry_minutes`, so a
dump that is late or still being written goes out within the hour, and one that never comes
leaves `ayeops_offsite_last_success_timestamp_seconds` where it is until `offsite-stale` fires.
The other jobs' dumps are copied meanwhile. One glob takes the schedule of the only job that
writes there or that a service names; a glob the kit cannot tie to a job, on a host without
`backups` for example, expects a new file every 24 hours, and `aye check` warns about it: when the
dump is weekly, `offsite-stale` fires on most days. For a rarer dump declare the job, with its
`schedule`, and name it in `source`.

### Copies and retention

**Append-only targets.** A rest-server target, or a `url` target with `append_only: true`, sets
`AYE_OFFSITE_APPEND_ONLY=1`: the agent backs up, then lists the snapshots and reads
`restic stats`, and runs no `forget` or `prune` (they would fail; retention belongs to the
store side). `ayeops_offsite_retention_ok` is then not written, and `offsite-retention` stays
quiet; on rest-server `reststore-maintenance` takes its place. A file that changed during the
copy keeps its snapshot, since nothing can be deleted; the agent records the id of the last
good snapshot and the restore test reads that one.

**A pass.** Every minute the agent checks whether today's slot has passed without a successful
copy. Then it lists the repository (a missing repository or a wrong password stops here, with
the cause in the log), picks for every source the newest [good](#sources) file whose modification time is at
least `settle_minutes` old, hashes them, and runs
`restic backup --host <host> --tag ayeops --tag sha256=<hex> <file>...`, one tag and one file per
source. It uploads only when a file is newer than the last copied one, or when the repository
no longer lists the last snapshot. When a file's size or modification time changed during the
copy, the snapshot is dropped and the run fails. The run succeeds once every source has a copy of
the dump that is [due](#sources). After a copy, or when nothing was left to copy,
`restic forget --host <host> --group-by host --keep-*` and `restic prune`. The grouping is by
host on purpose: restic groups by host and paths by default, every daily dump has a new file
name, so every snapshot would sit alone in its group and never be forgotten. The agent
recomputes the policy itself (the same rules as restic 0.19, including keeping the oldest
snapshot while a bucket is not full) and sets `retention_ok` to 0 when restic kept anything
else or used more than one group.

**Restore test.** After the first copy and then every `restore_test_days`, the agent streams
every file of the newest snapshot back with `restic dump`, hashes it on the fly and compares the
result with the `sha256=` tags recorded at backup time, checks the `PGDMP` header where `verify`
is `pg_dump`, then runs `restic check`.
Nothing is written to disk. A sha256 match proves the bytes came back unchanged through
encryption, chunking, the network and the object store; that the dump itself restores into a
database is the job of the [restore drill](#restore-drill).

Metrics in the node textfile directory (`ayeops_offsite.prom`):
`ayeops_offsite_last_success_timestamp_seconds` (the last run after which the repository held
every dump due, 0 until the first), `ayeops_offsite_file_timestamp_seconds` (per `backup`, the
modification time of its dump in the newest copy: `time()` minus it is the age of what a restore
would bring back; no label for a glob without a job),
`ayeops_offsite_last_run_success`, `ayeops_offsite_last_attempt_timestamp_seconds`,
`ayeops_offsite_last_source_bytes`, `ayeops_offsite_last_added_bytes` (what the copy added to
the repository after deduplication and compression), `ayeops_offsite_last_duration_seconds`,
`ayeops_offsite_snapshots`, `ayeops_offsite_repo_size_bytes` (`restic stats --mode raw-data`),
`ayeops_offsite_retention_ok`, `ayeops_offsite_repository_ok`, `ayeops_offsite_quota_bytes`
(url targets only), `ayeops_offsite_restore_test_timestamp_seconds`,
`ayeops_offsite_restore_test_last_success_timestamp_seconds` and
`ayeops_offsite_restore_test_ok`, and `ayeops_offsite_max_age_seconds`, the threshold of
`offsite-stale` from `AYE_OFFSITE_MAX_AGE_SECONDS` (`93600`, or an `rpo` minus the age its dump
has when it is copied, when that is shorter; the alert
falls back to `93600` for an agent that does not write it). State survives restarts in the
`offsite-state` volume, the restic cache in `offsite-cache`.

Variables, all required:

| Variable | Value |
|---|---|
| `AYE_OFFSITE_RESTIC_PASSWORD` | `openssl rand -base64 33`; keep a copy outside the host, see below |
| `AYE_OFFSITE_ACCESS_KEY_ID` | S3 targets: the key id; for a Garage `host` target the objectstore's `AYE_OBJECTSTORE_ACCESS_KEY_ID` |
| `AYE_OFFSITE_SECRET_ACCESS_KEY` | S3 targets: the secret; for a Garage `host` target the objectstore's `AYE_OBJECTSTORE_SECRET_ACCESS_KEY` |
| `AYE_OFFSITE_REST_PASSWORD` | rest-server `host` targets instead of the two above: the store's `AYE_RESTSTORE_<HOST>_PASSWORD` |

The restic password is the only key to the copies, and the host that keeps it in its `.env` is
the host whose loss the copy is for. Keep the password in a password manager or on paper as
well, or the off-site copy cannot be read when it is needed.

Alerts: `offsite-stale` (no run left every dump due in the repository for 26 hours, or for less
when a service whose [`data`](manifest.md#data) lists `offsite` in `copies` has a short `rpo`,
critical, also on silence),
`offsite-restore-test` (the last restore test failed, or none passed for 8 days, also on
silence), `offsite-quota` (url targets: repository above 80 % of `quota`; host targets use
`objectstore-quota`), `offsite-retention`, `offsite-drill` (below). All compare with `> bool`
or `== bool`: a filtered comparison returns nothing when the condition is false, which
Grafana's no-data state would turn into a false firing. Operating it:
[runbook](runbooks/offsite.md).

### Restore drill

A backup counts once it is made **and** restored. The restore test above proves the bytes; the
drill proves the database: on a schedule it restores the newest off-site snapshot into a
throwaway PostgreSQL, runs SQL checks against it and records how long the restore took. That
duration is the measured recovery time of the data. Enable it on the client's `offsite`:

```yaml
offsite:
  source: /var/backups/shop/*.fc
  target: {host: central}
  restore_drill:
    engine: postgres
    version: 18
    every_days: 7
    schedule: "13:00"
    max_minutes: 60
    checks:
      - name: orders
        query: select count(*) as value from orders
      - name: fresh
        query: select (max(placed_at) > now() - interval '36 hours')::int as value from orders
```

| Setting | Default | Meaning |
|---|---|---|
| `engine` | required | `postgres`: `source` holds `pg_dump -Fc` files (`verify: pg_dump`) |
| `backup` | required with several [sources](#sources) | the key of `source` whose dump the drill restores |
| `version` | required | major of the drill's PostgreSQL, `14` to `19`; use the production major, a dump never restores into an older one |
| `checks` | required | one or more `{name, query}`: a `SELECT` or `WITH` with a column `value`, read-only, one statement, as for [SQL checks](checks.md); the drill passes only when every check returns a number above 0 |
| `every_days` | `7` | days between passing drills |
| `schedule` | `13:00` | UTC time of day the drill starts; must not hold the store's `prune_schedule` within `max_minutes` |
| `max_minutes` | `60` | the drill is killed and fails after this long |
| `jobs` | `2` | parallel `pg_restore` jobs |

**Where it runs.** On the store host, in the service `offsite-drill` of the
[objectstore](#rest-server-append-only), not on the client. The drill rehearses the day the
client is gone: it uses nothing of the client, only what the store holds, the repository and
the store's own key to it (`AYE_RESTSTORE_<HOST>_RESTIC_PASSWORD`, the variable
`reststore-admin` already has). It reads the repository straight from the store's disk,
mounted **read-only**, with `restic --no-lock --no-cache`: it can neither delete nor write
anything, not even a lock, and needs no network at all (`network_mode: none`). On the client
the drill would measure the same `pg_restore` but would need the client to survive, and the
client host usually has the less memory to spare and the production database to protect.
That is also why the drill needs `target: {host: ...}` with `provider: rest-server`: a Garage
store would hand it an S3 key that can delete, and a `url` target has no store host in the
manifest (rule `offsite-drill`).

**What a drill does.** At `schedule`, when the last passing drill is `every_days` old (and
right away on the first start), the container

1. wipes its scratch space and stops any PostgreSQL a killed drill left behind;
2. lists the newest snapshot of the client with `restic ls --host <client> latest` and
   writes the file that matches the drilled source with `restic dump` to `/scratch`, an anonymous volume. A temp file rather
   than a pipe: `pg_restore` needs a seekable archive for `-j` and for items out of archive
   order, and the file is checked against the snapshot's `sha256=` tags and the `PGDMP` header
   before anything else;
3. runs `initdb` in `/scratch` as the `postgres` user, through the `gosu` every official
   `postgres` image ships, with `listen_addresses = ''`: the
   server listens on a Unix socket in the scratch space only, no port, no TCP;
4. `pg_restore --no-owner --no-privileges --exit-on-error -j <jobs>` into a database `drill`;
5. runs every check in a read-only transaction with a statement timeout;
6. stops PostgreSQL and wipes `/scratch`, also after a failure, and kills the whole drill
   after `max_minutes`.

A failed drill retries at the next day's `schedule`. Drills of several clients of one store
run one after the other in one container, so they must share `version`.

**What it proves and what it does not.** A passing drill proves that the newest off-site copy
can be read with the key on the store, is the file the client sent, restores completely into
a stock PostgreSQL of that major, and holds what the checks expect. It does not prove the
application starts on it, that roles, grants and settings outside the dump are right (they
are skipped), that extensions outside the stock image exist (the drill fails on them, which is
the point), or how long it takes on other hardware: the duration is measured on the store.

**Resources.** `offsite-drill` has 1 GiB and 2 CPUs by default; the restored database lives
on the scratch volume, not in memory, so the store's disk needs room for one dump plus one
restored database while a drill runs. Change the limit on the store,
`objectstore: {resources: {offsite-drill: {memory: 2g}}}`. The container counts towards the
store's [memory budget](rules.md) like every other.

Metrics in the store's node textfile directory, one file per client
(`ayeops_offsite_drill_<client>.prom`), each with a `repo` label:
`ayeops_offsite_drill_ok`, `ayeops_offsite_drill_last_attempt_timestamp_seconds`,
`ayeops_offsite_drill_last_success_timestamp_seconds`,
`ayeops_offsite_drill_duration_seconds` (fetch plus restore: the recovery time),
`ayeops_offsite_drill_fetch_seconds`, `ayeops_offsite_drill_restore_seconds`,
`ayeops_offsite_drill_dump_bytes`, `ayeops_offsite_drill_restored_bytes`
(`pg_database_size`), per `check` label `ayeops_offsite_drill_check_value` and
`ayeops_offsite_drill_check_ok`, and `ayeops_offsite_drill_deadline_timestamp_seconds`, when a
pass is due at the latest: the last pass, or the first start, plus `every_days` plus one day.
The textfile is also the drill's state; a client without a drill loses its file at the next
start. For tests only, `AYE_DRILL_CLOCK` replaces the drill's clock, `date +%s`, with a command
that prints Unix seconds.

Alert `offsite-drill` (warning, also on silence): the last drill failed, or the deadline
passed. It exists only while some host has a `restore_drill`. Runbook:
[offsite-drill](runbooks/offsite-drill.md); by hand: the
[manual drill](runbooks/offsite.md#restore-drill).

## Flow baselines

A flow can collapse while every request still succeeds: an upstream API answers 200 with an
empty list, a parser stops matching after a markup change, a queue drains into nowhere. No
error rate notices, and a "zero for an hour" alert fires only when the whole flow stops, not
when one source or category of it drops tenfold. A `baseline` alert compares each series of a
flow with its own usual level instead of a fixed threshold. It replaces `expr` in a service
alert or a module alert, and `op`/`threshold` in an [`sql` check](checks.md#sql):

```yaml
services:
  scraper:
    alerts:
      - name: listings-flow
        title: New listings
        severity: warning
        runbook: listings-flow
        baseline:
          metric: listings_new_total{app="scraper"}
          by: [source, category]
          below: 0.3
          floor: 5
          above: 5
          quiet:
            - {days: [sun], from: "02:00", to: "04:00"}
          skip:
            - match: {category: auctions}
              reason: the site retired auctions in October
```

| Field | Default | Meaning |
|---|---|---|
| `metric` | required | a metric selector, `name` or `name{matchers}`; not an expression |
| `kind` | `counter` | `counter` takes the `increase` over the window, `gauge` its `avg_over_time` |
| `by` | `[]` | labels that split the flow; every label combination is its own series and alert instance, so a new source or category is covered without a manifest change; with `host`, the [profile](manifest.md#profiles) labels `project` and `group` are kept too |
| `window` | `1h` | the last window compared, in minutes or hours |
| `below` | `0.3` | share of the usual level under which the window counts as a drop |
| `floor` | `5` | the usual level must be above this for any rule to fire, so a flow that is near zero anyway never alerts |
| `above` | none | with a number above `1`, a spike rule fires at that many times the usual level (duplicates, loops) |
| `empty_share` | none | with a share, a rule fires when more than that share of the answers in the window were `outcome="ok_empty"`, see below |
| `quiet` | `[]` | planned windows, `{days, from, to}` in UTC with `days` from `mon` to `sun` (default every day); `from` after `to` crosses midnight |
| `skip` | `[]` | per-series opt-outs, `{match: {label: value}, reason, until}`; the labels must be in `by`, or `project` and `group` with `host` in `by` (rule `baseline-skip`); the optional `until`, a day `YYYY-MM-DD`, ends the opt-out, see [waivers end](rules.md#waivers-end) |

The usual level of a series is the median of the same window at the same hour of the week over
the last 4 weeks (`offset 1w` to `offset 4w`), so night lows and weekends are not anomalies and
one odd week does not move it. A series with fewer than 2 of those weeks is learning and never
fires, so [`metrics.retention`](#metrics) must hold them: `aye check` fails under 2 weeks plus the
`window` (`15d` for the default) and warns under 4 (`29d`), rule `baseline-retention`. A series that disappears while its usual level is known counts as zero, so an app that
stopped exporting a category is caught too. It is the expected count of the
[incident journal's](#incidents) lost requests, read live: the same 4 weeks, the same median.

One alert renders these Grafana rules, each one instance per series:

| Rule | Fires when | Severity |
|---|---|---|
| `<name>` | the window is above zero but under `below` times the usual level | the alert's, default `warning` |
| `<name>-zero` | the window is exactly zero | `critical`, or `page` when the alert pages |
| `<name>-spike` | with `above`, the window is over `above` times the usual level | the alert's |
| `<name>-empty` | with `empty_share`, the empty share of the window is over it | the alert's |

All of them need the usual level above `floor` (the empty rule needs the number of answers above
it) and 2 weeks of history, wait `for` (default `1h`), return `0` inside a `quiet` window or for a
skipped series, and end in `or on() vector(0)`, so they return a series while healthy or
learning and pass `alert-filter-nodata`. The generated names count for `alert-unique`. In an
`sql` check the series is `ayeops_check_sql_value` of the check, `kind: gauge` and split by its
`label` column, so a skip matches `label`; the check keeps its own `<service>-<check>` rule for a
failed or stale query, and the baseline rules are `<service>-<check>-low`, `-zero`, `-spike`.

Like every rule but `host-down`, the baseline rules are [held back](#grafana) while a host is
down, which works per series only when the series carries a `host`: split a flow that runs on
several hosts with `by: [host, ...]` and the series of a down host read 0 instead of firing
`<name>-zero` next to `host-down`. A flow summed over hosts has no host to hold back, so it
still fires, as the flow did stop.

### Empty answers

A collector or an app that fetches items counts each answer by `outcome`: `ok` for an answer
with items, `ok_empty` for a successful answer that should have carried items and did not (a
category page listing nothing, a feed with no entries), and its error outcomes apart. A poll for
"anything new since the last poll" that is often empty by design is not `ok_empty`. With
`empty_share` the baseline rule divides the increase of `outcome="ok_empty"` by that of
`outcome=~"ok|ok_empty"` per series; it needs a counter (rule `baseline-empty`). The drop and zero
rules of the same alert count every outcome, so empty answers alone do not look like a drop.

### Dashboard

With at least one baseline alert Grafana gets `AyeOps / Flow baselines` (uid
`ayeops-baseline`), a row per alert: the share of the usual level per series with the band from
`below` to `above` shaded, the actual window against the dashed usual level, and the weeks of
history per series, blue while learning. Every rule of the alert links to its share panel, so
the alert opens on the series that tripped it. Runbook: [flow-baseline](runbooks/flow-baseline.md).

## Database replication

A service with a [`replication`](manifest.md#replication) block is a PostgreSQL streaming
replica of its `primary`, and gets three alerts in the `services` group, named after the
replica. Every one returns a series while healthy, so missing data never fires them by itself;
`replication-broken` is the one that says when a node reports nothing.

| Alert | Severity, for | Fires when |
|---|---|---|
| `<replica>-replication-lag` | warning, 5m | the replica has not replayed the WAL position the primary had `max_lag` ago |
| `<replica>-replication-broken` | critical, 5m | the replica left recovery or reports nothing, or the primary is up and writable and lists no standby of that `application_name` in state `streaming`; or the primary reports nothing |
| `<replica>-replication-two-primaries` | critical, 2m | neither node is in recovery: both accept writes |

The series come from postgres_exporter (default collectors, checked against v0.20.1) on both
nodes, each scrape target labelled `service: <service name>`. A module of your own that scrapes
two exporters on the vmagent network:

```yaml
- job_name: postgres
  static_configs:
    - targets: ["orders-exporter:9187"]
      labels: {service: orders}
    - targets: ["orders-replica-exporter:9187"]
      labels: {service: orders-replica}
```

| Series | Node | From |
|---|---|---|
| `pg_replication_is_replica` | both | `pg_is_in_recovery()`: 1 on a standby, 0 on a writable node |
| `pg_stat_replication_pg_current_wal_lsn_bytes` | primary | one series per row of `pg_stat_replication`, labelled `application_name`, `client_addr`, `state`, `slot_name`: the primary's current WAL position in bytes |
| `pg_stat_replication_pg_wal_lsn_diff` | primary | the same rows: bytes the standby has not replayed yet, the current position minus its `replay_lsn` |

**Why the lag is measured on the primary.** The usual replica-side lag,
`now() - pg_last_xact_replay_timestamp()`, is the age of the last replayed transaction, so it
grows while the primary is idle and a quiet night looks like a replica hours behind.
postgres_exporter's `pg_replication_lag_seconds` reports 0 once the replica has replayed all it
received, which fixes the idle case but reads 0 for a replica that receives nothing, and it
jumps to the idle time for the moment between receiving the first write after a pause and
replaying it. The rule compares positions instead: it fires when the bytes the replica has not
replayed exceed what the primary wrote within the last `max_lag`, that is when its replay
position is older than the oldest position the primary reported in that window
(`min_over_time` of the current position over `max_lag`). An idle primary writes nothing and
its standby has replayed everything, so both sides are 0 and the rule stays quiet; a replica
that stops replaying while the primary keeps writing crosses it after `max_lag`, and one that
was behind before the primary fell idle still counts. The window starts at the oldest sample
it holds, up to one scrape interval inside `max_lag`. For the first `max_lag` after the standby
connects the window is shorter, and the `for` of 5 minutes keeps that from firing on its own.

**Broken and two primaries.** A replica that left recovery (promoted, or restarted without its
standby signal) is broken; so is one that stays in recovery but does not stream: the primary
lists it under another state, or not at all, as when it restores from the archive or cannot
connect. While both nodes are writable only `two-primaries` fires, not `broken` as well. A
primary whose PostgreSQL is down reports nothing, and `broken` fires with `side="primary"`; a
replica that reports nothing fires it with `side="replica"`. Each series carries the `host` of
its node in the manifest, not the host that scraped it, so while a whole host is down
`host-down` holds back the series of that host only.

Runbooks: [replication-lag](runbooks/replication-lag.md),
[replication-broken](runbooks/replication-broken.md) and
[replication-two-primaries](runbooks/replication-two-primaries.md).

## Write your own module

A project can keep modules of its own next to the manifest and enable them like built-ins:

```yaml
module_paths:
  - ./ops/modules
hosts:
  edge:
    modules:
      acme-queue:
        backlog_max: 500
```

Every directory listed in `module_paths` holds one directory per module with the same layout as
`src/ayeops/modules/<name>/`, plus a `runbooks/` directory for the pages of its alerts:

```text
ops/modules/
  queue/
    module.yaml
    compose.yaml.j2
    scrape.yaml.j2
    runbooks/queue-backlog.md
    dashboards/queue.json
```

A minimal `module.yaml`:

```yaml
name: acme-queue
summary: Exporter for the acme job queue.
requires:
  metrics: {}
defaults:
  backlog_max: 1000
  expose: []
  resources: {}
settings_schema:
  type: object
  additionalProperties: false
  properties:
    backlog_max: {type: integer, minimum: 1}
    expose: {type: array, items: {enum: [9140]}}
services:
  queue-exporter:
    description: Reports the length and the oldest job age of the acme job queue.
    memory: 32m
    cpus: 0.1
    metrics: [acme_queue_backlog]
    alerts: [target-down, queue-backlog]
    logs: docker
    status:
      internal: queue telemetry, the jobs themselves carry the public marks
alerts:
  - name: queue-backlog
    title: Queue backlog too long
    expr: acme_queue_backlog > bool 1000
    for: 10m
    severity: warning
    runbook: queue-backlog
dashboards: [queue.json]
files: []
```

`requires_when`, a Jinja expression over `settings`, applies `requires` only while it holds, as
the `secrets` module requires `backups` for Infisical and nothing for SOPS.
`compose.yaml.j2` renders `services:` and `volumes:` with `settings`, `host`, `project` and
`remote_write_url` in scope, `scrape.yaml.j2` renders a list of vmagent jobs. The renderer adds
limits, platform, restart policy and labels exactly as for built-ins.

A module that reads a credential from the `.env` declares it, so that
[`aye permissions`](host-init.md#aye-permissions) can say what to create and how narrow it may be:

```yaml
permissions:
  - issuer: Acme queue cloud
    credential: API token
    env: [ACME_QUEUE_TOKEN]
    when: "settings.backlog_max > 0"
    grants:
      - "queues:read on {{ settings.queue }} only"
generated:
  - env: [ACME_QUEUE_EXPORTER_PASSWORD]
    format: hex
    bytes: 24
host_directories:
  - setting: spool_dir
    owner: "65534:65534"
    mode: "0750"
    for: the exporter's spool, written as nobody
```

`issuer`, `credential`, `env` and every `grants` line are Jinja templates with `settings` (this
module), `modules` (every module of the host), `host`, `project`, `mail` and `contact` in scope;
a grant that renders empty is dropped and one that renders several lines becomes several grants.
`when` is a Jinja expression; `each` (an expression yielding a list) repeats the entry with
`item` in scope, as the grafana module does for datasources with a `password_env` and `generated`
of the metrics module for `metrics_ingest`, the hosts that write to the store. `generated`
lists variables you make yourself or copy from another AyeOps host, each entry with the `format`
its values take, so that [`aye secrets gen`](#aye-secrets) makes them without a guess:

| `format` | Value | `bytes` |
|---|---|---|
| `hex` | lower-case hex, 2 characters per byte; safe inside URLs, connection strings and SQL | required, 8 to 64 |
| `base64` | standard base64 with `+`, `/` and `=` padding, 4 characters per 3 bytes | required, 8 to 64 |
| `base64url` | URL-safe base64 without padding (`-` and `_`) | required, 8 to 64 |
| `garage-key-id` | `GK` and 24 hex characters, Garage's own access key id | none |
| `copy` | never generated: the value of another host, named by `from` (a template, like `issuer`) | none |

`local: true` marks a generated value that must stay in the host's `.env`, because the secrets
manager itself needs it to start; `gen --manifest` then names it instead of storing it. `pull`,
`push`, `run` and `gen <KEY>` read no manifest and know only the marks of the built-in modules.
`copy` takes no `local`.

`bytes` is the number of random bytes, and a value is exactly that long: a component that needs
exactly 32 bytes gets 32. Every built-in entry carries a format, and a name that two modules
declare has the same format in both.
`host_directories` are created by [`aye host-init`](host-init.md#module-directories) when the
setting holds a path. A test holds every built-in module to this: each `${AYE_*}` its templates
read is declared in `permissions` or `generated`.

A local module is held to the rules of a built-in one, and `aye check` reports them with the
path `module_paths.<index>.<module>`:

| Rule | Requirement |
|---|---|
| `module-path` | every entry of `module_paths` is a directory with at least one `<name>/module.yaml` |
| `module-spec` | `module.yaml` matches [`module.schema.json`](../src/ayeops/schema/module.schema.json) and its `settings_schema` is a valid JSON Schema; `requires` names known modules |
| `module-clash` | the name is not taken by a built-in module or another local one |
| `module-files` | every `files` source and every dashboard exists |
| `image-pinned` | every image is pinned to an exact version, never `latest`; a digest after the tag (`name:tag@sha256:<digest>`) is accepted and recommended, see [images pinned](../CONTRIBUTING.md#images-pinned-and-multi-arch) |
| `alert-known` | every alert a catalog entry lists is defined by some module |
| `service-*`, `alert-*` | every catalog entry passes the [service rules](rules.md#service-rules); every alert has a severity and a runbook, and a relative runbook has its page in `runbooks/<slug>.md` |
| `module-used` | a warning, not an error: the module is enabled on some host; a module nobody runs is a leftover, or one enabled under another name |
| `runbook-used` | a warning, not an error: every page in `runbooks/` is the runbook of one of the module's alerts, or is linked (`[text](page.md)`) from such a page or from a page linked that way; an operating page the alert pages link to counts |
| `yaml-duplicate-key`, `yaml-key-type` | `module.yaml` repeats no key and has string keys only, see [YAML rules](rules.md#yaml-rules) |

Alerts of a local module link `<runbook_base_url>/<slug>`: the module's own `runbook_base_url`
when `module.yaml` sets one (where the module is published), else the manifest's. Publish the
pages of `runbooks/` there.
