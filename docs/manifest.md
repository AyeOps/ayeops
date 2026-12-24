# Manifest reference

A manifest is a YAML file. The JSON Schema lives in
[`src/ayeops/schema/manifest.schema.json`](../src/ayeops/schema/manifest.schema.json); module
settings are validated by the schema of each module. [`examples/acme.yaml`](../examples/acme.yaml)
uses every section; [`examples/quickstart.yaml`](../examples/quickstart.yaml) is the smallest
manifest that runs, one host on a laptop (see the [quick start](../README.md#quick-start)).

Names (project, hosts, services, alerts) match `^[a-z][a-z0-9-]{0,39}$`.

## Top level

| Field | Required | Meaning |
|---|---|---|
| `version` | yes | always `1` |
| `ayeops` | no | the AyeOps releases this manifest is written for, a [PEP 440](https://peps.python.org/pep-0440/#version-specifiers) specifier such as `">=0.2,<0.3"` or `"==0.2.0"` (quote it in YAML); every command that checks the manifest fails first with rule `ayeops-version` when the running AyeOps (`aye --version`) is outside it, see [pinning a release](#pinning-a-release) |
| `project` | yes | prefix of every compose project name: `<project>-<host>` |
| `runbook_base_url` | when any alert exists | base of `runbook_url` in alert rules: `<base>/<runbook>` |
| `timezone` | no | IANA time zone of the fleet, e.g. `Europe/Kyiv`, default `UTC`: the zone of night and quiet hours (`incidents`, `oncall`, whose incident topics also show their times in it) and of daily schedules (`updates`, `image-updates`, `vulns`, `eol`, `offsite`, the sentinel `digest`) wherever a module does not set its own `timezone`; an unknown zone fails rule `timezone`. `incidents`, `oncall` and `autopilot` read the zone from the host's `/usr/share/zoneinfo`, mounted read-only; on a host without it (Alpine without `tzdata`) `UTC` still works and any other zone stops the agent at its start |
| `module_paths` | no | directories with your own modules, relative to the manifest, see [modules](modules.md#write-your-own-module) |
| `rules.waivers_need_until` | no | `true` makes every [waiver](#waivers) name its end with `until`, default `false` |
| `alerting.contact` | no | `telegram` (default), `email` (needs `mail` and `alerting.emails`), `slack` (an incoming webhook, see [Slack](#slack)) or `none` |
| `alerting.emails` | with contact `email` | addresses the `email` contact point sends alerts to |
| `mail` | no | the SMTP relay for outgoing mail, see [mail](#mail) |
| `status_page` | for `aye status` | `{hostname, title, locale, notify, access}` of the public [status page](status.md); `title` defaults to `project`, `locale` (`uk`, `en`, `ru`) to `en`; `notify: {telegram_chat_id, min_state}` turns on the Worker's [Telegram notices](status.md#notices); `access: {team, aud}` (the Zero Trust team name and the AUD tag of the Access application) opens the [admin API](status.md#admin), which refuses every request without it |
| `brand` | no | logo, favicon and accent of the [portal](modules.md#portal), see [brand](#brand) |
| `portal.locale` | no | the language the [portal](modules.md#portal) opens in, `en` (default) or `uk`; both are on every page and the switcher in the header remembers the reader's choice in the browser |
| `hosts` | yes | map of host name to host |
| `profiles` | no | map of profile name to a partial host that hosts start from, see [profiles](#profiles) |
| `services` | no | the catalog of your own services, map of name to service |
| `externals` | no | services outside the fleet that others depend on or that call a service: `{<name>: {title, url, icon}}`, referenced as `external:<name>`; one nobody references warns with `external-used` |
| `flows` | no | data flows of the project for the [portal](modules.md#portal), see below |
| `duties` | no | recurring work only a person can do, with the day it was last done; one alert says when one is overdue, see [duties](#duties) |
| `registries` | no | private container registries and the `.env` keys of their pull-only user and token, for every host; see [registries](#registries) |

## Host

| Field | Required | Meaning |
|---|---|---|
| `arch` | yes, here or in the profile | `amd64` or `arm64`; rendered as `platform: linux/<arch>` on every service |
| `profile` | no | the [profile](#profiles) the host starts from |
| `group` | no | the `group` label of the host's metrics and logs, e.g. `workers`, so alerts and dashboards can group hosts; defaults to the host's `profile`, without either the host has no `group` label |
| `address` | for a remote_write target, ingress or a link probe | address other hosts use to reach this one, e.g. a VPN address; an IPv4 address with ingress, since its names are A records; [`probes.links`](modules.md#probes) pings it |
| `public_bind` | when a module exposes a port, and with ingress | address that exposed ports bind to; there is no default |
| `memory` | no | memory of the host, e.g. `12g`; the `mem_limit` of all services plus `reserved` must fit into `memory_budget_pct` of it |
| `memory_budget_pct` | no | share of `memory` the budget may use, 1 to 100, default `85`; the rest is for the kernel, the page cache and whatever nobody declared |
| `reserved` | no | memory taken by software outside containers, e.g. `{php-fpm: 40g, mysql: 120g}`; counts towards the budget |
| `zone` | no | where the host stands, e.g. `office`; the portal groups hosts by `zone`, else by `provider`, else one zone per host; a host's sentinel and its off-site copies must stand in another zone (rules `sentinel-watch`, `offsite-target`) |
| `provider` | no | who runs the machine, e.g. a cloud; shown above the zone |
| `icon` | no | portal icon of the host, e.g. `ubuntu`; see [icons](#icons) |
| `volatile` | no | `true`, or a duration from `1h` to `7d`, for a host that is expected to disappear: `host-down` leaves it out and `host-gone` warns once it has been away for a day, or for the duration; see [volatile hosts](#volatile-hosts-and-maintenance-windows) |
| `maintenance` | no | planned windows in UTC, `{days, start, duration}`, during which the host's alerts are held back; see [maintenance windows](#volatile-hosts-and-maintenance-windows) |
| `connect` | no | how `aye deploy`, `diff` and `doctor` reach the host, so their `--ssh`, `--sudo`, `--helper` and `--dir` need not be typed; see [connect](#connect) |
| `registries` | no | registries of this host on top of the top-level `registries`; an entry of the same registry replaces its keys for this host, see [registries](#registries) |
| `units` | no | services that run as systemd units on this host, as `<service>: <unit>` (`.service`, `.timer`, `.socket` or `.path`); they count as provided, like a cron backup or a host check that no container runs |
| `compose` | no | your own compose files on this host, relative to the manifest; every service defined there needs an entry under `services` or a reason in `uncatalogued` (rule `service-catalogued`) under a name no other compose project or module service of the host uses, and a file they `include` is listed too, with the project `name` of the including file (rule `compose-include`). An entry is a path or `{file: <path>, name: <project>}`: `name` is the compose project name, shown as the stack on the portal and used to match its containers; without it the project is the `name:` of the file, else its directory, so list an override without a `name:` as `{file: <override>, name: <project of the base file>}` when the base file sets one |
| `uncatalogued` | no | services of the `compose` files that need no entry under `services`, as `<service>: <reason>`, e.g. a migration that runs once per deploy; the reason is a [waiver](#waivers) |
| `modules` | yes, here or in the profile | map of module name to its settings (`{}` or an empty value for the defaults, `false` for off, see [profiles](#profiles)) |

Every module accepts two common settings:

| Setting | Meaning |
|---|---|
| `expose` | container ports to publish on `public_bind`; all other ports bind to `127.0.0.1` |
| `resources` | per service overrides: `{<service>: {memory: 512m, cpus: 0.5}}` |

The remaining settings are module specific, see [modules](modules.md).

### Connect

```yaml
hosts:
  central:
    arch: arm64
    connect: {ssh: ops-central, sudo: true}
    modules: {}
```

| Field | Default | Meaning |
|---|---|---|
| `ssh` | the host name | the ssh destination, anything `ssh` accepts: an alias of `~/.ssh/config` or `user@address`; it may not start with `-` or hold a space |
| `sudo` | `false` | run the remote side under `sudo sh -c`, as `--sudo` does |
| `helper` | `false` | run each step through the `aye-host` helper of [host init](host-init.md), as `--helper` does; not together with `sudo` |
| `dir` | `/opt/ayeops/<host>` | the remote directory, an absolute path, as `--dir` |

A flag on the command line wins over the field: `--ssh` and `--dir` replace `ssh` and `dir`,
and `--sudo` or `--helper` replaces the whole mode, so `--helper` on a host with `sudo: true`
runs through the helper only. A fleet takes each host's own `connect`, which `--ssh` cannot do
for more than one host. A [profile](#profiles) may carry `connect` for all its hosts, e.g.
`{helper: true}`, and each host adds its `ssh`.

### Registries

```yaml
registries:
  ghcr.io:
    user: AYE_REGISTRY_GHCR_USER
    token: AYE_REGISTRY_GHCR_TOKEN
hosts:
  edge:
    registries:
      registry.gitlab.com:
        user: AYE_REGISTRY_GITLAB_USER
        token: AYE_REGISTRY_GITLAB_TOKEN
```

A key of `registries` is a registry as it starts an image reference: a hostname with a dot, with
an optional port (`registry.example.com:5000`), `localhost`, or `docker.io` for Docker Hub, which
an image without a registry part (`grafana/grafana`, `busybox`) comes from. `user` and `token`
are the names of two variables in the host's `.env`, both `AYE_REGISTRY_` and upper-case letters,
digits or `_`; the values never go into the manifest. A host gets the top-level entries plus its
own, and its own wins for the same registry; a [profile](#profiles) may carry `registries` too.

[`aye deploy`](deploy.md#registry-login) logs each host in to the declared registries its
services pull from, before the pull, and [`aye doctor`](deploy.md#doctor) checks that the login
still reads an image. The keys go into the rendered `.env.example` of each host that uses them.
[`aye check`](rules.md) fails a host that pulls from a registry another host declares, without
a credential of its own for it (rule `registry-credential`), a `user` and `token` of the same
key, and a compose project that reads a credential key itself (rule `registry-keys`); a
declaration no host pulls from warns (`registry-used`).

### Volatile hosts and maintenance windows

A host in the manifest is expected to report: from the moment the Grafana host is deployed with
it, a host with [`node`](modules.md#node) that has sent nothing fires `host-down` after two
minutes. A rollout ([`aye deploy --all`](deploy.md)) deploys the central stack last, so a new
host already runs by then. A host that is declared long before it is installed is `volatile: true`
until it is, which leaves one warning.

Some hosts are expected to go away: a workstation switched off at night, a lab box parked over
the weekend, a machine on an unreliable link. Others go down on a schedule for planned work.
Both are facts about the host, so they belong in the manifest rather than in a silence clicked
in Grafana, which nobody sees in review and everybody forgets:

```yaml
hosts:
  workstation:
    arch: amd64
    volatile: true
    modules: {metrics: {role: agent, remote_write: {host: central}}, node: {}}
  lab:
    arch: arm64
    volatile: 3d
    modules: {metrics: {role: agent, remote_write: {host: central}}, node: {}}
  db:
    arch: amd64
    maintenance:
      - {days: [sun], start: "23:00", duration: 3h}
      - {start: "04:00", duration: 30m}
    modules: {metrics: {role: agent, remote_write: {host: central}}, node: {}}
```

**`volatile`** is `true` (a day) or how long the host may be gone, `1h` to `7d` (rule
`host-volatile`; it needs `node` on the host, since it softens `host-down`). `host-down` (critical)
leaves the host out; [`host-gone`](runbooks/host-gone.md) (warning, so it never pages on-call)
fires once the host has had no successful node scrape for that long, or none ever, and stays
firing until it reports or leaves the manifest. While the host is down its other alerts are
held back as for every host, and so are the alerts of the [services](#service) declared on it,
whichever host probes them: a laptop switched off is not a website outage worth a page.

**`maintenance`** is a list of windows, each starting at `start` (`"HH:MM"` in UTC, quoted, since
YAML reads an unquoted `23:00` as the number 1380) on every day in
`days` (`mon` to `sun`; every day when left out) and lasting `duration` (`30m`, `2h`, `1d`). A
window may cross midnight and the end of the week: `{days: [sun], start: "23:00", duration: 3h}`
runs from Sunday 23:00 to Monday 02:00. While a window is open every alert of the host,
`host-down` included, is held back with the value 0, and so are the alerts of the services
declared on the host. When it closes the rules evaluate again: a host still down pages two
minutes later (`host-down`'s `for`). A window is longer than 0 and at most 24 hours, and a
24-hour window every day, which never closes, is refused (rule `maintenance-window`); a longer
outage is two windows on consecutive days. A malformed `start`, an unknown day or a duration
such as `1w` fails the `schema`.

Both fields go into a [profile](#profiles) like any other host field, so every host of the
profile shares its windows. How the rules are rendered is in
[modules](modules.md#grafana), under "Volatile hosts and maintenance windows".

## Pinning a release

A manifest that lives in another repository is rendered by whatever `aye` that repository's CI
or laptop happens to have installed. `ayeops` states which releases it was written for:

```yaml
version: 1
ayeops: ">=0.2,<0.3"
project: acme
```

`aye check`, and with it `render`, `deploy`, `dns`, `status`, `host-init`, `permissions` and
`portal`, then fails before anything else when the running AyeOps is outside the range:

```text
error [ayeops-version] ayeops: the manifest needs AyeOps >=0.2,<0.3, but AyeOps 0.1.0 is running
```

Only this one finding is printed: a manifest written for another release would otherwise show
schema errors that are not the real problem. A malformed specifier (a bare `0.2.0`, `latest`)
fails the same rule. Install the matching release with
`uv tool install git+https://github.com/AyeOps/ayeops@v<version>`, see
[releasing](releasing.md). While AyeOps is `0.x`, a minor release may change the manifest, so
pin the minor line (`>=0.2,<0.3`), or one exact release (`==0.2.0`) when CI should render with
exactly the version it was tested with. A prerelease inside the range counts as inside it.

## Profiles

A fleet of near-identical hosts writes the shared part once, under `profiles`, and each host
names the profile it starts from:

```yaml
profiles:
  worker:
    arch: amd64
    zone: datacenter
    modules:
      metrics:
        role: agent
        remote_write: {host: central}
      node: {}
      smart: {}
hosts:
  worker-1:
    profile: worker
    address: 10.8.0.11
  worker-2:
    profile: worker
    address: 10.8.0.12
    modules:
      metrics:
        scrape_interval: 60s
      smart: false
```

A profile takes every host field except `profile`, and none is required. The host's own fields
are merged over its profile when the manifest loads: maps merge key by key at every depth with
the host winning, a list or a scalar of the host replaces the profile's whole. `worker-2` above
keeps `role` and `remote_write` from the profile and adds `scrape_interval`. An empty value
(`smart:`) keeps the profile's settings, as it means the defaults without a profile.

`false` turns a module off: `smart: false` on a host drops the `smart` the profile enables. It
works on a host without a profile too and names a known module (`module-known`). Profiles do
not nest.

Every check, render and portal page sees the merged host, so findings point at
`hosts.<host>...`. The schema checks each field where it is written, under `profiles` or
`hosts`, and each merged host for its required fields (`arch`, `modules`). A host naming a
profile that does not exist fails with `profile-known`, a profile no host uses warns
with `profile-used`. The text hygiene rule reads the manifest as written, so a character in a
profile is reported once, under `profiles`.

A host's `group` defaults to its profile name, so the workers above carry `group="worker"` on
their metrics and logs; set `group` on the profile or the host to name the group otherwise.

## Service

| Field | Rule | Meaning |
|---|---|---|
| `host` | required | the host that runs it |
| `state` | no | `live` (default), `planned` or `disabled`, see [reserved services](#reserved-services) |
| `criticality` | no | `critical`, `high`, `normal` or `low`: how much a minute of its downtime weighs, 100, 10, 1 and 0.1 on the [`Incidents` dashboard](modules.md#incidents); without it a service with a public [status mark](#status-mark) counts as `high`, any other as `normal` |
| `cost` | `service-cost` | what its downtime costs in money: `{monthly_revenue: <number>}` or `{value_query: <PromQL>}`; the [incident journal](modules.md#downtime-in-money) prices its downtime with it, see [cost](#cost) |
| `data` | `data-backup`, `backup-rpo`, `backup-rto`, `backup-placement` | the data the service keeps and what its backups promise: engine, dump job, `rpo`, `rto`, copies, see [data](#data) |
| `replication` | `replication-primary`, `replication-engine`, `replication-metrics`, `replication-name` | the database this one is a streaming replica of, and how far behind it may fall; generates the lag, broken and two-primaries alerts, see [replication](#replication) |
| `description` | `service-description` | one sentence on what it does for whom; a [text](#text-in-several-languages) |
| `metrics` | `service-metrics` | list of metric names, or `{none: <reason>}`; the reason is a [waiver](#waivers) and may be `{reason, until}` |
| `alerts` | `service-alerts` | at least one alert, see below; a `replication` block brings its own |
| `logs` | `service-logs` | `docker`, `journald`, `syslog` or `file:<path>` |
| `status` | `service-status` | `{public: <status page component>}` or `{internal: <reason>}`; a public mark may add `id` and `probe`, see below; the internal reason is a [waiver](#waivers) |
| `cloud` | `cloud-limit` | cloud dependencies: `{name, limit, on_exceed}` each |
| `checks` | `check-*` | HTTP, TCP, SMTP, DNS, script and SQL checks, each with its metrics and alert, see [checks](checks.md) |
| `depends_on` | `depends-known`, `depends-cycle` | what it needs to work: `<host>/<service>`, a service name unique across hosts, a cloud dependency name or `external:<name>` |
| `url` | no | the address people open, e.g. a public website; the portal adds ingress routes by itself |
| `login` | no | how to sign in, shown on the portal card; name where the credential lives, never the credential |
| `clients` | `client-endpoint` | who calls it from outside, e.g. `[external:ai-assistants]`; same endpoint forms as `depends_on`, drawn as incoming edges on the Data flows diagram |
| `icon` | `icon-known` | portal icon, e.g. `postgresql` or `mcp`; without it the portal guesses from the service name, its image and its `url`; see [icons](#icons) |

A service must be
 provided by a module enabled on its host or by one of the host's `compose`
files, or declared in its host's `units` (`service-provided`).

### Cost

A service whose downtime loses money may say how much; without `cost` its downtime counts in
`criticality` tiers only. Nothing about money is required, and a rough figure is enough.

```yaml
services:
  web:
    host: central
    cost: {monthly_revenue: 40000}
  shop:
    host: central
    cost:
      value_query: sum(rate(shop_paid_amount_total[5m])) * 60
```

| Key | Meaning |
|---|---|
| `monthly_revenue` | what passes through the service in a month, a number above 0; a guess from the finance people is enough. The money it gives is labelled `estimated` |
| `value_query` | PromQL for the money the service earns per minute, for example the sum of paid orders; the money it gives is labelled `measured` |

A `cost` has one of the two keys, a `monthly_revenue` above 0 and a `value_query` that parses
(rule `service-cost`). The kit converts no currency: write every `cost` of a manifest in the
same one, which is the unit the dashboards show as plain numbers. How the
[incidents](modules.md#downtime-in-money) module turns each into money per incident, and why
`monthly_revenue` follows the traffic of the service where it is behind the ingress, is
described there; the idea is in [What downtime costs](autopilot.md#what-downtime-costs).

### Data

A service that keeps data declares it, and what its backups promise, in `data`. The rest of the
manifest already says when a dump runs ([backups](modules.md#backups)) and where it is copied
([offsite](modules.md#offsite)); `data` says what that has to add up to, and `aye check` holds the
jobs to it.

```yaml
services:
  acme-db:
    host: edge
    criticality: high
    data:
      engine: postgres
      backup: acme-db
      rpo: 27h
      rto: 4h
      copies: [host, offsite]
```

| Field | Required | Meaning |
|---|---|---|
| `engine` | yes | `postgres`, `mysql`, `mariadb`, `mongo`, `sqlite`, `redis` or `files`: what the dump holds |
| `backup` | yes | the [backups](modules.md#backups) job on the service's `host` that dumps it, one of its own `jobs` (with a `command`, or a [`database`](modules.md#database-jobs) that names a PostgreSQL datasource of Grafana) or a built-in dump such as `secrets` (rule `data-backup`) |
| `rpo` | no | the most data the service may lose, as minutes, hours or days (`30m`, `26h`, `2d`): the newest restore point is never older than this while the backups are healthy (rule `backup-rpo`) |
| `rto` | no | how long a restore may take; documentation, except that a [restore drill](modules.md#restore-drill) of its off-site copy must fail when it takes longer (rule `backup-rto`) |
| `copies` | no | where the dump must exist: `host` (the dump file on the service's host) and `offsite` (the off-site copy of that host, which must take the dumps of this job, see [sources](modules.md#sources)), default `[host]` (rule `backup-placement`) |

`data` sits on the service rather than in a top-level `datastores:` map, because what a data
store needs is already on the service: its `host` (where the job and the copies are looked up)
and its `criticality` (which decides how strict the placement rules are). A service with two
databases is two services in the catalog.

With an `rpo`, the thresholds follow it, the tighter one wins: `backup-missing` fires when the
job is older than its schedule's gap plus grace or the `rpo`, whichever is shorter, and
`offsite-stale` of the host fires after 26 hours without a good copy, or earlier for a service with
`offsite` in `copies`: after its `rpo` minus the age the dump already has when it is copied.
Since `backup-rpo` refuses a job whose gap plus grace exceeds the `rpo`, in a manifest that passes
only `offsite-stale` moves: in UTC, with a dump at 04:30, a copy at 05:30, `retry_minutes: 5` and
an `rpo` of 26 hours it fires after 25 hours instead of 26. The [Reliability dashboard](modules.md#backups) shows the age of
the last good dump next to the `rpo`.

A `criticality: critical` service with `data` needs two copies in different zones, one of them
with another provider when the manifest names them, and one that is append-only; see
[`backup-placement`](rules.md#data-rules). A critical service that runs on a database image or
unit and declares no `data` gets the warning `data-declared`.

### Replication

A replica is otherwise monitored as one more database: nobody hears when it falls behind, stops
streaming, or is promoted while its primary still takes writes. A service declares the pair on
the replica, and AyeOps writes the alerts for it:

```yaml
services:
  orders:
    host: db-1
    data: {engine: postgres, backup: orders}
    metrics:
      - pg_replication_is_replica
      - pg_stat_replication_pg_current_wal_lsn_bytes
      - pg_stat_replication_pg_wal_lsn_diff
  orders-replica:
    host: db-2
    replication:
      primary: orders
      max_lag: 5m
    metrics: [pg_replication_is_replica]
```

| Field | Required | Meaning |
|---|---|---|
| `primary` | yes | the service it streams from: a live service that is not itself a replica (rule `replication-primary`) |
| `max_lag` | no | how far behind the replica may fall, as minutes, hours or days (`5m`, `2h`), default `5m` |
| `application_name` | no | the name the replica connects with, set as `application_name=` in its `primary_conninfo`, default the replica's service name; the primary tells its standbys apart by it (rule `replication-name`) |

Replication is watched for PostgreSQL only for now: the primary declares [`data`](#data) with
`engine: postgres`, and so does the replica when it declares `data` (rule `replication-engine`).
The alerts read [postgres_exporter](https://github.com/prometheus-community/postgres_exporter)
(its default `replication` and `stat_replication` collectors, checked against v0.20.1) on both
nodes, with each scrape target labelled `service: <service name>`, which a
[module of your own](modules.md#write-your-own-module) does in its `scrape.yaml.j2`. The two
services list the series the alerts read in `metrics` (rule `replication-metrics`). A
replication block counts as the replica's alerts for `service-alerts`. The alerts and the
reasons behind their expressions are in [modules](modules.md#database-replication).

### Reserved services

A service with `state: planned` (not built yet) or `state: disabled` (switched off) keeps its
place on the portal: every diagram draws it dashed and muted with a badge, and the Services page
lists it under its own chip. aye does not deploy it (a module service of that name is left out
of the host's compose project), scrape it (its targets drop out of the scrape config), alert on
it (no rules from its `alerts` or `checks`) or put it on the status page. Only `description` is
required; `service-provided`, `service-metrics`, `service-alerts`, `service-logs` and
`service-status` do not apply.

### Text in several languages

`description`, the status mark titles and the flow `label` take a string or a map by language:

```yaml
description:
  en: Telegram bot that sends the finds
  uk: Telegram-бот, що надсилає знахідки
```

The portal shows the reader's language and falls back to English, then to whatever the map
holds. The status page uses the map entry of `status_page.locale`, and the component id is a slug
of the English title. An empty entry counts as missing.

A text value starting with `TODO` counts as missing for every rule above, so the stubs that
[`aye discover --suggest`](discover.md) writes keep failing `aye check` until a person fills them.
[`aye discover --adopt`](discover.md#adopting-a-host) writes dated waivers instead, which pass
with a warning until their `until`.

### Waivers

A reason written instead of the real thing is a waiver: `metrics: {none: <reason>}`,
`status: {internal: <reason>}`, the `reason` of a baseline `skip`, a host's
`uncatalogued: {<service>: <reason>}` and the ingress `without_auth`. Each takes the plain string, which never ends, or the reason with the last day
it holds:

```yaml
metrics:
  none:
    reason: the vendor ships an exporter in the next release
    until: 2027-03-31
status:
  internal: {reason: {en: only the finance team uses it, uk: лише для фінансистів}, until: 2027-06-30}
```

| Field | Meaning |
|---|---|
| `reason` | required, the same text the plain form holds; a [text](#text-in-several-languages) for `internal` and `uncatalogued`, a string elsewhere |
| `until` | the last day the waiver holds, `YYYY-MM-DD`; `aye check` warns from fourteen days before and fails from the day after, see [waivers end](rules.md#waivers-end) |

A baseline `skip` already is a map, so `until` sits next to its `reason`:
`{match: {category: auctions}, reason: ..., until: 2027-01-31}`.

## Status mark

| Field | Meaning |
|---|---|
| `public` | title of the status page component; services with the same title share one component |
| `id` | component id, `^[a-z][a-z0-9-]{0,39}$`; defaults to a slug of the title, required when the title has no Latin letters |
| `probe` | an `https://` URL the status Worker fetches every minute from outside; without it the component waits for pushes from the stack, and silence shows as no data |

Only component ids and titles reach the page; service names, hosts and reasons stay in the
manifest. `aye status <manifest>` prints the components as JSON, `--sql` as a D1 seed.

## Alert

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | unique across modules and services; becomes the rule uid `aye-<name>` |
| `expr` | one of | MetricsQL; it must evaluate to `1` while firing and `0` otherwise, so write comparisons with `bool` |
| `baseline` | one of | instead of `expr`, compare each series of a flow with its usual level for the hour of the week, see [flow baselines](modules.md#flow-baselines) |
| `severity` | rule | `critical`, `warning` or `info` |
| `runbook` | rule | a slug appended to `runbook_base_url`, or an absolute URL |
| `title` | no | rule title, defaults to the name |
| `summary` | no | annotation; Grafana templating such as `{{ $labels.host }}` works |
| `for` | no | pending period, default `5m` |
| `dashboard` | no | the dashboard the alert links to: `<uid>`, `{uid: <uid>, panel: <id>}`, or `false` for none; by default the panel that draws the alert's metrics, see [modules](modules.md#modules) |

Rules evaluate once a minute. The `bool` convention keeps one threshold (`> 0`) for every rule
and makes `0` an explicit "fine" instead of silence. Silence is therefore a fault: when the
query of a service alert returns no series at all (container gone, exporter down) or fails, the
rule fires (`noDataState: Alerting`, `execErrState: Alerting`). Module alerts decide per alert,
see [modules](modules.md).

## Flows

`flows` lists the data flows the manifest cannot derive, for the Data flows diagram of the
portal:

```yaml
flows:
  - from: central/grafana
    to: external:telegram-api
    label: alert messages
    state: live
  - from: web
    to: central/victoriametrics
    label: request metrics
    state: planned
```

| Field | Required | Meaning |
|---|---|---|
| `from`, `to` | yes | `<host>/<service>`, a service name unique across hosts, a probed URL, a cloud dependency name or `external:<name>` (`flow-endpoint`) |
| `label` | no | text on the edge; a [text](#text-in-several-languages) |
| `state` | no | `live` (default): dots move along it; `planned`: dashed; `disabled`: dashed and faded |

## Duties

Some duties cannot be automated away: an access review every quarter, a restore done by hand,
rotating a credential, renewing a contract, calling the on-call phone to see that it rings.
They live in someone's calendar and lapse without a sound. `duties` lists them with the day
each was last done, and the alert `duty-overdue` says when one is late:

```yaml
duties:
  access-review:
    title: Review who can sign in to Grafana, the portal and the hosts
    every: 90d
    last_done: 2026-10-01
    owner: ops
    runbook: access-review
  token-rotation:
    title: Rotate the Cloudflare and Telegram API tokens
    every: 365d
    last_done: 2026-03-02
```

The key is the duty's name, `^[a-z][a-z0-9-]{0,39}$`, so two duties cannot share one. The word
is `duties` and not checks because `aye check` validates the manifest and a service's
[`checks`](checks.md) are probes a machine runs; a duty is done by a person.

| Field | Required | Meaning |
|---|---|---|
| `title` | yes | what to do, one line of up to 120 characters without `"`, `\` or `$`; the alert shows it |
| `every` | yes | how often, in days: `1d` to `3660d` (ten years, rule `duty-every`) |
| `last_done` | yes | the day it was last done, `YYYY-MM-DD`, quoted or not; a day that is not real or that lies after today in the manifest's `timezone` fails rule `duty-done` |
| `owner` | no | who does it, free text of up to 80 characters, e.g. a team or a person; the alert shows it |
| `runbook` | no | how to do it: a slug appended to `runbook_base_url`, or an absolute URL; the alert links it instead of the [duty-overdue](runbooks/duty-overdue.md) page |

A duty is due on `last_done` plus `every` and overdue from the first moment of the next day in
the manifest's `timezone`. The due moment is written into the alert rule as a Unix time when the
manifest is rendered, and the rule compares it with `time()` at each evaluation, so the render
depends on the manifest alone and stays the same from one day to the next. The rule, one for all
duties in the rule group `duties` on the Grafana host, returns one series per duty with the
labels `duty`, `title`, `due`, `every` and, when set, `owner` and `runbook`; it is `1` from the
overdue moment on and `0` before, and fires (severity `warning`) after an hour. Each duty is
its own notification, through the `scope` label. Nothing is scraped or stored: the duties exist
in the manifest and in the rule.

Doing the duty is recorded by editing `last_done` and committing the manifest, so the registry
is reviewed like any other change and its history is the git log; the alert resolves once the
render with the new day is deployed. `aye duties` lists every duty with its due day and the days
left, earliest due day first, and exits 1 when one is overdue, so a scheduled pipeline can nag too:

```text
$ aye duties --today 2026-12-31
access-review: overdue, was due on 2026-12-30, 1 day ago (every 90d, owner ops): Review who can sign in to Grafana, the portal and the hosts
token-rotation: due on 2027-03-02, in 61 days (every 365d): Rotate the Cloudflare and Telegram API tokens
ayeops.yaml: 1 of 2 duty(s) overdue
```

## Mail

`mail` names one SMTP relay that every module sending mail uses: Grafana for alert e-mails and
invitations, Infisical for sign-up codes and invitations. Any relay works, e.g. Brevo, Amazon SES,
Postmark, Mailgun or your own Postfix. Mail is optional: without `mail` nothing SMTP is rendered
and no module asks for it.

```yaml
mail:
  host: smtp.mail.example
  port: 587
  from: ops@acme.example
  from_name: Acme Ops
```

| Field | Default | Meaning |
|---|---|---|
| `host` | required | relay host name |
| `port` | `587` | relay port |
| `from` | required | sender address; its domain must be a real domain the relay may send for (SPF, DKIM); it is also the name [`smtp` checks](checks.md#smtp) give in `EHLO` unless they set `ehlo` |
| `from_name` | `project` | sender display name |
| `tls` | `starttls` | `starttls`: upgrade on a submission port such as 587 and refuse to send without it; `tls`: TLS from the first byte, port 465; `none`: plain, for a relay on a trusted network |

The login comes only from `AYE_SMTP_USER` and `AYE_SMTP_PASSWORD`. Rules: `mail-from` (the
domain of `from` does not look like a domain), `mail-tls` (`tls: tls` without port 465, or
`starttls`/`none` on 465), `mail-contact` (contact `email` without `mail` or `emails`, or
`emails` with another contact).

## Slack

`alerting.contact: slack` sends the alerts through Grafana's Slack contact point to a Slack
[incoming webhook](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks):

```yaml
alerting:
  contact: slack
```

Create a Slack app in the workspace, turn on **Incoming Webhooks**, add a webhook for the alert
channel and put its URL (`https://hooks.slack.com/services/...`) into `AYE_SLACK_WEBHOOK_URL`
in the `.env` of the Grafana host and of every sentinel host. The channel is the one the
webhook was made for; the manifest names none. The URL is the whole credential, so it never
goes into the manifest (rule `slack-webhook`, which refuses `hooks.slack.com/` anywhere in it):
the render writes only `${AYE_SLACK_WEBHOOK_URL}` into the provisioning file and
`AYE_SLACK_WEBHOOK_URL=replace-me` into `.env.example`, Grafana reads the value from its
environment and keeps it as a secure setting of the contact point, and `aye doctor` fails while
the variable is missing. A Slack message carries what the Telegram one does: the title names the
state, the alert and, for a group, its scope; the text holds the count, the hosts or the
summaries and the runbook and dashboard links, see [notification grouping](modules.md#grafana).

What follows the contact and what does not:

| Part | With contact `slack` |
|---|---|
| Grafana alerts, every severity | Slack |
| `oncall`, `autopilot` routes | their own webhooks first, then Slack as the catch-all, as with the other contacts |
| [sentinel](modules.md#sentinel) | Slack, through the same webhook, the backup digest included |
| [oncall](modules.md#oncall) messages to the person on call, topics in the ops group | Telegram only: the acknowledge button needs a bot; set `AYE_ONCALL_TELEGRAM_TOKEN` and `person.telegram_chat_id` as before |
| [autopilot](modules.md#autopilot) notes to the person on call | Telegram only, through the oncall bot |
| status Worker [notices](status.md#notices) | Telegram only, to `status_page.notify.telegram_chat_id` |

## Environment variables

Rendered compose projects read these at `docker compose up`; [`.env.example`](../.env.example)
lists them and every rendered host gets its own `.env.example` with the subset it needs.

| Variable | Used by | Meaning |
|---|---|---|
| `AYE_GRAFANA_ADMIN_USER` | grafana | admin login |
| `AYE_GRAFANA_ADMIN_PASSWORD` | grafana | admin password |
| each `password_env` | grafana `datasources` | password of that datasource; the example names it `AYE_GRAFANA_PG_PASSWORD` |
| `AYE_TELEGRAM_BOT_TOKEN` | grafana, contact `telegram`; sentinel, unless contact `slack` | bot token from BotFather |
| `AYE_TELEGRAM_CHAT_ID` | grafana, contact `telegram`; sentinel, unless contact `slack` | chat that receives alerts |
| `AYE_SLACK_WEBHOOK_URL` | grafana and sentinel, contact `slack` | incoming webhook URL of the alert channel, see [Slack](#slack) |
| `AYE_SENTINEL_PING_URL` | sentinel, optional | dead-man URL pinged after every round where all checks passed, e.g. `https://hc-ping.com/<uuid>`; empty turns the ping off |
| `AYE_SMTP_USER` | grafana, secrets, with `mail` | SMTP login of the relay |
| `AYE_SMTP_PASSWORD` | grafana, secrets, with `mail` | SMTP password or API key of the relay |
| `AYE_AUTH_CLIENT_ID` | auth, grafana with auth | OAuth client id of the Google or OIDC client |
| `AYE_AUTH_CLIENT_SECRET` | auth, grafana with auth | OAuth client secret |
| `AYE_AUTH_COOKIE_SECRET` | auth | 32 random bytes in URL-safe base64 that sign the session cookie |
| `AYE_CLOUDFLARE_DNS_API_TOKEN` | ingress, `aye dns` | Cloudflare API token with `Zone:Read` and `DNS:Edit` on the zone; Traefik gets it as `CF_DNS_API_TOKEN` |
| `AYE_CLOUDFLARE_ANALYTICS_TOKEN` | cloudflare | read-only Cloudflare API token: `Zone:Read` and `Analytics:Read` on the zones, `Account Analytics:Read` on the accounts |
| `AYE_GITHUB_TOKEN` | github | GitHub token that reads the billing usage (`read:org`, `user` for a user account) and the report artifacts (`repo` for private repositories) |

Module containers also receive variables set by the renderer, documented in [modules](modules.md).

## Brand

```yaml
brand:
  name: Acme
  logo: brand/acme.svg
  logo_dark: brand/acme-dark.svg
  favicon: brand/ops.svg
  color: "#ac8aff"
```

Every field is optional; paths are relative to the manifest and must be `.svg`, `.png`, `.webp`
or `.ico` (rule `brand-file`). `aye render` and `aye portal` inline the files into the pages as
`data:` URIs, so the portal still makes no external request.

| Field | Meaning |
|---|---|
| `name` | the name in the header and the tab title; defaults to `project` |
| `logo` | shown 28 px high before the name; without it the header keeps a dot |
| `logo_dark` | the logo for the dark theme; without it `logo` serves both |
| `favicon` | the tab icon as is |
| `color` | `#rrggbb` accent of the generated favicon; defaults to `#ac8aff` |

Without `favicon` the portal generates one that tells its tab apart from the product's own
site: the logo (`logo_dark` first, else `logo`, else the first letter of `name`) on a dark
rounded tile with a `color` ring and an «ops» badge. The pages also set `theme-color` to the
page background of each theme.

## Icons

The portal draws a product icon next to every service, host and external. `icon` sets it; the
value is one of the vendored [Simple Icons](https://github.com/simple-icons/simple-icons)
16.35.0 slugs (CC0 1.0, see `NOTICE`) or a neutral glyph:

| Kind | Values |
|---|---|
| products | `anthropic`, `caddy`, `claude`, `cloudflare`, `digitalocean`, `discord`, `django`, `docker`, `fastapi`, `flask`, `fluentbit`, `gitea`, `github`, `githubactions`, `go`, `googlecloud`, `grafana`, `helm`, `hetzner`, `homeassistant`, `kubernetes`, `linux`, `mariadb`, `minio`, `modelcontextprotocol` (alias `mcp`), `mysql`, `netdata`, `nextcloud`, `nginx`, `nodedotjs`, `ntfy`, `nvidia`, `ollama`, `ovh`, `pihole`, `portainer`, `postgresql`, `prometheus`, `proxmox`, `python`, `rabbitmq`, `raspberrypi`, `redis`, `renovate`, `sentry`, `sqlite`, `syncthing`, `tailscale`, `telegram`, `traefikproxy`, `ubuntu`, `uptimekuma`, `vaultwarden`, `victoriametrics`, `watchtower`, `wireguard` |
| glyphs | `service`, `host`, `cloud`, `link` |

Without `icon` the portal guesses from the service name, the image repository and the `url`
(`postgres:18` is `postgresql`, `prom/node-exporter` is `prometheus`, `grafana/loki` is
`grafana`, a name or URL with `mcp` is `modelcontextprotocol`), then from the `command` and
`entrypoint` of a compose service (`python -m app` is `python`), a host from its `provider` (a
known cloud draws `cloud`), an external from its name, title and URL. Anything else gets a
letter monogram of its name instead of an icon. Logos are drawn in their brand colour. Oracle,
AWS, Azure, Valkey, Loki, Alloy and cAdvisor have no icon of their own in Simple Icons, and
Debian, Fedora, PHP, Rust, OpenTelemetry, Forgejo and Let's Encrypt are not CC0 there. A service with the MCP icon is labelled «MCP» on its card and on
the diagrams.
