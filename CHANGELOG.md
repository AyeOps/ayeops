# Changelog

All notable changes to AyeOps are written here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and AyeOps follows
[semantic versioning](https://semver.org/): while it is `0.x`, a minor release may change the
manifest or the rendered output in a way that needs action, and a patch release must not
([releasing](docs/releasing.md)).

`0.4.0` is the first release kept in the public repository. `0.3.0` was published for a day at
the launch and withdrawn with its tag; `0.2.0` was tagged while the repository was private and
its build is not published here; `0.1.0` was the version of the code before it and was never
tagged.

## [Unreleased]

### Added

- `nvme-temperature-warning` (info, 1h): bit 1 of the NVMe critical warning, the drive's own
  over- or under-temperature warning.
- `ignore_temperature` of the `smart` module: `device` labels whose temperature sensor reads
  wrong; `disk-temperature-high` and `nvme-temperature-warning` skip them.
- `offsite`: `restore_drill.version: 19` restores into PostgreSQL `19.0-alpine3.24`, next to
  14 to 18.
- The repository watches itself for known vulnerabilities. The `vulns` workflow runs every day
  and on a change to `uv.lock`, the status Worker's `package-lock.json` or an image pin:
  `pip-audit` over every package of `uv.lock`, `npm audit --audit-level=high` over the Worker's
  lock (dev dependencies included, the Worker has no other), and Trivy over every image a
  built-in module pins, with a summary table per image of critical, high and fixable findings.
  A critical finding with a fix fails unless `ci/image_vulns_waivers.json` waives it with a
  reason and an expiry at most 90 days away; an expired waiver fails too.
  `ci/image_digest.py --list` prints the distinct pins of the files it reads.
- CodeQL code scanning of the Python, TypeScript and the workflows on pull requests, `main` and
  weekly, and a dependency review that fails a pull request adding a dependency with a high or
  critical advisory.

### Changed

- `smart-failing` no longer pages on an NVMe drive whose only critical warning is the
  temperature bit (`smartctl_device_critical_warning == 2`); a sensor reading below 0 °C raised
  it 18 times in 7 days on a healthy drive (#23). The other bits still page critical.
- Images: Alloy v1.21.3 -> v1.22.0, busybox 1.37.0-musl -> 1.38.0-musl, diun 4.33.1 -> 4.34.0,
  mcp-grafana 2.1.1 -> 2.3.0, node-exporter v1.12.1 -> v1.13.1, nvidia_gpu_exporter 1.16.0 ->
  1.19.0, restic 0.19.1 -> 0.20.0, Trivy 0.76.1 -> 0.76.2, valkey 9.1.3 -> 9.2.0, each pinned by
  the digest of its multi-arch index.
- Renovate proposes no `postgres` major in any file, the rendered example included; before,
  only the restore drill's template held them back, and a bump of `glitchtip-db`, `goalert-db`
  or `infisical-db` would have stopped the database at the next deploy: the image of a new
  major refuses a volume with the cluster of the old one. The
  [major upgrade](docs/runbooks/postgres-major-upgrade.md) runbook describes the dump and
  restore such a change needs, and what PostgreSQL 19 changes for the modules.
- `errors`: GlitchTip 7.0.0 (from 6.2.6). GlitchTip 7 runs as one process that serves HTTP and
  runs the background tasks and their scheduler, and refuses a worker role, so the render has no
  `glitchtip-worker` any more. `glitchtip` runs `manage.py init_database`, the Google app step
  when auth uses Google, then `bin/start.sh` with `SKIP_INIT=true`; it has no `SERVER_ROLE`,
  takes the 6.2.6 web and worker budgets together (1280 MiB and 1.5 CPU, was 768 MiB and 1 CPU),
  keeps the host name `glitchtip` so a recreated container puts back the tasks the old one
  held, and leads to `container-restarting` as well as `target-down`. `aye deploy` removes the
  old worker container through `--remove-orphans`; by hand, run
  `docker compose up -d --remove-orphans`, or the 6.2.6 worker keeps running against the new
  schema. GlitchTip 7
  renames all-digit organization slugs to `<slug>-N` without a redirect and stops API tokens
  whose scopes go beyond their owner's role: the
  [runbook](docs/runbooks/glitchtip.md#from-626-to-700) lists what to fix.
- Images moved for the critical findings with a fix that the first scan of the pinned images
  found (81 in 15 images): Grafana 13.2.3 -> 13.2.7 (brotli), Infisical v0.166.3 -> v0.167.14
  (handlebars, proxy-addr, brotli), mcp-victoriametrics v1.20.2 -> v1.22.0 (OpenSSL), Python
  3.13.16 -> 3.13.18 on both its alpine3.23 and slim images (the certifi that pip carries),
  Renovate 44.149.0 -> 44.264.1 (56 kernel CVEs on the `linux-libc-dev` headers), rest-server
  0.14.0 -> 0.15.0 (Go, OpenSSL and `htpasswd`), each pinned by the digest of its multi-arch
  index. rest-server 0.15.0 answers a rejected request with a `WWW-Authenticate` header; its
  healthcheck still waits for the 401. The findings no release fixes yet are waived in
  `ci/image_vulns_waivers.json`, each with the reason it cannot move and an expiry: the Go of
  gosu in every PostgreSQL image, brotli in nginx-unprivileged, certifi in GlitchTip 7.0.0,
  the Windows-only cross-spawn advisory in Renovate and Infisical, websocket-driver in
  Infisical and the Go of the docker CLI in Renovate.
- Renovate opens a vulnerability fix, from a GitHub alert or OSV, at once with the label
  `security`, outside the weekly schedule and without the 14-day `minimumReleaseAge`.
- The portal's Disks block and the SMART health panel of `AyeOps / Hosts` agree with that
  alert: a drive whose health check fails only on the temperature bit shows a yellow
  «temperature warning» (orange on the panel) instead of a red «failing». The portal now reads
  a drive's health through the `smart-failing` and `nvme-temperature-warning` expressions of
  the catalog, and both alerts link to the SMART health panel.

### Fixed

- `aye deploy`: the tarball the `swap` step sends is the same bytes for the same render. Its gzip
  header carried the time of the deploy, so two deploys of one render sent different archives;
  the header now holds no time ([deploy](docs/deploy.md)).
- Healthchecks no longer start a second Python interpreter inside a small CPU limit, where
  importing `urllib.request` took 4 to 6 s of the 10 s timeout at 0.1 CPU (#25). The `/health`
  checks of `ai-usage-exporter`, `cloudflare-exporter`, `github-exporter`, `incidents-agent`,
  `garage-admin`, `reststore-admin`, `rdap-exporter` and `autopilot` (all runners but
  `claude-code`, whose Debian image has no BusyBox) use BusyBox `wget -q -T 5`; the heartbeat
  checks of `check-scripts`, `check-scripts-net`, `eol-agent`, `hygiene`,
  `image-updates-agent`, `offsite`, `reconciler`, `updates-agent` and `vulns-agent` use
  `find -mmin` with the same age. `image-updates-agent` rounds its limit of three intervals
  plus 30 s up to whole minutes (4 minutes at the default `interval: 60`, was 210 s).
- `offsite`: the restore drill switches to the `postgres` user with `gosu` instead of
  `su-exec`. The official images ship `su-exec` only as a link to `gosu` up to 16 and not at
  all from 17 on, so a drill with `version` 17 or 18 failed at `initdb` on every run.
- Portal: a services link whose hash names a method every JavaScript object has, such as
  `services.html#filter=valueOf`, no longer stops the quick filters with a `TypeError`;
  `constructor` no longer passes for a filter that shows every card. The filters are a `Map`,
  and a name that is not one of them falls back to `all`.

### Security

- `sentinel`: the `tls` check sets its minimum to TLS 1.2 itself instead of relying on the
  default of the Python in its image, which is the same today.
- CodeQL leaves out the tests and the generated `examples/rendered`, whose sources it scans
  under `src/` ([CONTRIBUTING](CONTRIBUTING.md#known-vulnerabilities)).

## [0.4.0] - 2026-11-26

### Added

- `aye dashboards drift <manifest>`: lists the dashboards in Grafana that no file provisions,
  the provisioned ones the render no longer has and the rendered ones Grafana lacks, and exits 1
  on any, for CI or cron; `--format json` for scripts. `aye dashboards pull <manifest>` writes the
  unprovisioned ones into `grafana.dashboards` as `<uid>.json` without `id` and `version`, with
  the manifest's datasource uids and sorted keys, and refuses to replace a different file
  without `--force`; the next deploy provisions each under the same uid. Both read Grafana with
  `AYE_GRAFANA_ADMIN_USER` and `AYE_GRAFANA_ADMIN_PASSWORD` from the environment and refuse plain
  `http` to anything but a loopback address.
- `grafana`: `grafana-reader` counts the dashboards no file provisions as
  `ayeops_grafana_reader_dashboards_unmanaged`, and the `info` alert `dashboards-unmanaged`
  fires when there have been some for a day.
- `duties` in the manifest: recurring work only a person can do (an access review, a manual
  restore, a credential rotation), each with `title`, `every`, `last_done` and an optional
  `owner` and `runbook`. One Grafana rule, `duty-overdue` (warning), fires per duty from the day
  after its due day in the manifest's `timezone`; the due moment is rendered from the manifest
  and compared with `time()` when the rule runs, so the render does not change by the day.
  `aye check` refuses a `last_done` after today or not a day (`duty-done`) and an `every` over
  ten years (`duty-every`); `aye duties` lists the duties with their days left and exits 1 when
  one is overdue.
- `probes`: `links` pings the private `address` of other hosts (a list of names, or `true` for
  every other host with an address that is not volatile), whatever VPN carries it. The new
  critical alert `link-down` fires when no probed host of a zone has answered for 3 minutes, and
  while it holds the `host-down` of those hosts is held back, so a dropped tunnel or site pages
  once with the zone's name instead of once per host. Peers in a maintenance window drop out of
  it; rule `probe-links` checks the list. The `AyeOps / Probes` dashboard shows every link.
- `alerting.contact: slack`: Grafana sends alerts to a Slack incoming webhook from
  `AYE_SLACK_WEBHOOK_URL` in the `.env` of its host, with the layout of the Telegram message
  (count, scope, hosts or summaries, runbook and dashboard links) in Slack's link syntax. The
  sentinel sends to the same webhook instead of Telegram; on-call, autopilot and the status
  Worker's notices stay on Telegram. The new rule `slack-webhook` refuses a Slack webhook URL
  anywhere in the manifest, and the autopilot masks one as `slack-webhook`
  ([manifest](docs/manifest.md#slack)).
- [`smtp` checks](docs/checks.md#smtp): `type: smtp` with an `address` greets a mail server
  through blackbox-exporter's `tcp` prober instead of only opening its port: `220`, `EHLO`,
  `250`, then `STARTTLS` and a second `EHLO` over TLS (`tls: starttls`, the default on 25 and
  587), TLS from the first byte (`tls: tls`, the default on 465), or the greeting alone
  (`tls: none`). `EHLO` gives `ehlo`, or the domain of `mail.from`. Rule `check-smtp` refuses
  `tls: tls` on 25 or 587, plain text on 465 and a check without an `EHLO` name.
- `checks`: the alert `check-tls-expiring` (warning) when the certificate an `https` or TLS
  `smtp` check sees expires in less than 14 days, like `tls-expiring` for `probes.http`.
- `metrics`: the alerts `metrics-shipping-backlog` (warning), when for 15 minutes a host's
  vmagent queue holds more than 30 minutes of its own traffic or more than half of its room, and
  `metrics-shipping-dropped` (critical), when in the last hour the full queue dropped blocks or
  storage rejected one.
- `sentinel`: `digest: {at, timezone, url}` sends a daily backup digest to the alert chat: one
  line per dump job and off-site copy with its last success, size and restore test, and a
  summary of what is stale or failed, so that a quiet day also says the backups are fine. The
  new alert `sentinel-digest-overdue` fires when a digest is 2 hours late, and the rule
  `sentinel-digest` asks for `digest.url` when there is no `samples` check to read it from.
- Hosts declare expected downtime in the manifest instead of a silence in Grafana
  ([volatile hosts and maintenance windows](docs/manifest.md#volatile-hosts-and-maintenance-windows)).
  `volatile: true`, or a duration from `1h` to `7d`, leaves a host out of `host-down`; the new
  warning `host-gone` fires once it has been away for a day, or the duration, so a workstation
  switched off at night never pages. `maintenance: [{days, start, duration}]` (UTC, at most 24
  hours, crossing midnight and the week as needed) holds back every alert of the host,
  `host-down` included, while a window is open. The alerts of the services declared on such a
  host are held too, whichever host probes them. Rules `host-volatile` and
  `maintenance-window` check both.
- `replication` on a service declares it the PostgreSQL streaming replica of its `primary`,
  with an optional `max_lag` (default `5m`) and `application_name`. AyeOps then writes
  `<replica>-replication-lag` (warning), when the replica has not replayed the WAL position the
  primary had `max_lag` ago, measured on the primary so an idle primary never reads as lag;
  `<replica>-replication-broken` (critical), when the replica left recovery, does not stream or
  a node reports nothing; and `<replica>-replication-two-primaries` (critical), when both nodes
  accept writes. `aye check` refuses an unknown, planned or cascaded primary
  (`replication-primary`), an engine other than `postgres` (`replication-engine`), a pair whose
  `metrics` lack the postgres_exporter series the alerts read (`replication-metrics`) and two
  replicas of one primary under one `application_name` (`replication-name`).
- `metrics`: `backup: true` backs up the store itself. Once a day from `backup_hour` (UTC, `2`)
  `victoriametrics-backup` takes a snapshot through the store's snapshot API, archives it with
  its links resolved into `backup_dir` (`/var/backups/ayeops/metrics`) and deletes the
  snapshot; the run reports as the built-in backup job `metrics`, with `backup-failed` and
  `backup-missing`, and the archive is a file `offsite` can copy. Every `restore_test_days`
  (`7`) it opens the newest archive in a scratch VictoriaMetrics and checks that it holds samples
  of `up`; the alert `metrics-restore-test` fires when that fails or is overdue. Archives older
  than `backup_keep_days` (`2`) are deleted. It runs on the pinned VictoriaMetrics image, so no
  new image. Off by default, since every archive is a full copy of the store on the same disk
  and the container counts 512 MiB towards the memory budget; `aye check` warns (rule
  `metrics-backup`) for a `role: server` that runs `backups` without it.
- Module `backup_jobs` take `when`, a setting the job exists only with.
- Tests read every built-in alert expression with a small PromQL reader (`ayeops.promql.parse`)
  and fail when a metric is in no captured exporter list, no module script and no recording rule
  (or the reviewed list of exporters not captured yet), when a `job` matcher names no scrape job
  or a label of an AyeOps series is not in its script, and when a threshold of one metric
  against a constant does not separate the reviewed healthy and failing values of
  `tests/fixtures/alerts/thresholds.yaml` ([adding an alert](CONTRIBUTING.md#adding-an-alert)).

### Changed

- `sentinel`: the alert `sentinel-notify-failing` is titled "Sentinel cannot deliver its
  messages", since the message may go to Slack.
- `grafana`: `grafana-reader` checks its health with busybox `wget` instead of starting a
  second Python interpreter every 30 seconds, which took about half of its 32 MB and, together
  with the dashboard count, got the reader killed for memory (exit 137) on a starting stack.
- `metrics`: vmagent runs with `-remoteWrite.inmemoryQueues=1` and sends fresh samples ahead of
  its on-disk backlog, so a host that reconnects after an outage reports at once and its backlog
  fills in behind it.

## [0.3.0] - 2026-11-15

### Added

- Status page: the "Powered by AyeOps" footer links to the project on GitHub, in the
  page's language, without sending the page's address along.
- `updates`: `allowed_commands` sets Renovate's `allowedCommands`, the `postUpgradeTasks`
  commands a repository may run; each entry must be a whole-command pattern anchored with `^`
  and `$`, and the default runs none.
- `aye discover --adopt <report> -o <manifest>`: a manifest that describes a host with running
  compose projects as it is. Each compose project becomes a `compose` entry with a stub written
  from the report, each running service a catalog entry with a container-count alert and dated
  waivers for its metrics and status mark, each stopped one `state: disabled`. No module is
  enabled unless `--observe`, which leaves off any exporter whose port or container name is
  taken, so the first render and diff create and recreate nothing that runs
  ([adopting a host](docs/discover.md#adopting-a-host)).
- The probe keeps the bind address, container port and protocol of every published port of a
  compose service, as `ports` next to `published_ports`.

- `aye doctor` names the sudo a host runs and, on sudo-rs, warns or fails when sudo-rs rejects a
  line of a sudoers file ([sudo-rs](docs/host-init.md#sudo-rs)).

### Changed

- Images: busybox 1.38.0, diun 4.33.1, Garage v2.5.0 (a node that ran it cannot go back to an
  older Garage), Alloy v1.21.3, blackbox-exporter v0.29.1, nvidia_gpu_exporter 1.16.0, valkey
  9.1.3, each pinned by the digest of its multi-arch index.
- Mutation tests: a pull request runs only the mutants of the functions it changes and fails on
  a survivor there; the full run with the per-module baselines runs before a release, and the
  release workflow refuses a tag whose commit has no successful full run
  ([releasing](docs/releasing.md)).

### Fixed

- `aye host-init` on a host whose `sudo` is sudo-rs (Ubuntu 25.10 and newer): the script left
  `visudo -cf` refused `Defaults:<user> !requiretty`, so the script stopped before installing
  the helper; it now omits that line there.
- `aye status deploy` on Windows: the query of the tenant state reaches wrangler whole
  (`cmd.exe` cut it at the first line break, so the deploy stopped after the migrations), and
  the emoji in wrangler's output no longer stop the command on a console in another code page.

### Security

- A release signs a build provenance of its wheel and sdist, built on a GitHub-hosted runner
  with the uv cache off; `gh attestation verify` checks a downloaded file against it
  ([verify a release](docs/releasing.md#verify-a-release)).
- Every job of a pull request runs on a GitHub-hosted runner whatever `AYE_RUNS_ON` says, every
  checkout drops its git credentials, and the `zizmor` job of CI fails on a high finding in the
  workflows. The hosted-minutes counter of `e2e` and its variables `AYE_HOSTED_MINUTES_BUDGET`
  and `AYE_E2E_RUNS_ON` are gone ([where e2e runs](docs/e2e.md#where-it-runs)).

## [0.2.0] - 2026-11-06

### Stability of the modules

Every module is new, and all of them are young. Each one below is marked:

- **stable**: its settings, metric names and alert names are meant to stay as they are through
  `0.x`; a change that needs action is listed here under the release that makes it;
- **preview**: it works and is tested, but has been in the kit for a short time, acts on its
  own or depends on a design that is still moving, so its settings, metrics or alerts may change
  in a minor release without a deprecation period.

### Added: the catalog and its commands

- The manifest (`version: 1`) and its JSON Schema: hosts, profiles and groups, services with
  their catalog entries, modules per host, checks, cloud dependencies with limits, the status
  marks, and the `ayeops` key that pins the releases a manifest accepts.
- `aye check`: the [catalog rules](docs/rules.md). A service without a description, a metric,
  an alert with a severity and a runbook, a log source and a status mark is refused; the
  services of the built-in modules are held to the same rules by tests. The check also refuses
  an image that is not pinned, a dashboard link to a panel that does not exist, and text with
  invisible, bidi or mixed-script characters. A manifest or `module.yaml` that repeats a key or
  has a key that is not a string is refused ([YAML rules](docs/rules.md#yaml-rules)), and a
  waiver may carry an end date that the check enforces, with a warning in its last fourteen
  days ([waivers end](docs/rules.md#waivers-end)). Unused profiles, externals, local modules and
  their runbook pages are warnings ([unused entries](docs/rules.md#unused-entries)); `--strict`
  fails on warnings too.
- `aye render`: one docker compose project per host, with memory and CPU limits, platform,
  restart policy, labels, log rotation and ports bound to `127.0.0.1` unless exposed. A render
  into the same directory removes the files the previous one wrote and this one no longer
  produces, and `--check` writes nothing and exits 1 when a committed render is out of date.
- `aye deploy`: an atomic swap of a host's files over ssh that recreates exactly the services
  whose configuration changed, and a fleet rollout with a canary first and the central stack
  last; `aye diff` shows beforehand what would change and `aye doctor` checks read-only why a
  deploy would fail.
- `aye host-init` (a deploy user that may run one helper on one directory), `aye permissions`
  (the narrowest external credentials the manifest needs), `aye dns` (the Cloudflare records
  of the ingress routes), `aye secrets` (pull, push, set, ask, gen and run against the secrets
  manager without printing a value, and `gen --env-file` for a local `.env` without one),
  `aye discover` (a read-only probe of a Linux host and the manifest entry it suggests),
  `aye portal`, `aye status` and `aye retire-rules`.
- Declared backup guarantees: a service's [`data`](docs/manifest.md#data) names its engine,
  the dump job, `rpo`, `rto` and the `copies` the dump must exist in, and the
  [data rules](docs/rules.md#data-rules) hold the manifest to it: `data-backup`, `backup-rpo`
  (the job's gap plus grace and the daily off-site copy fit into the `rpo`), `backup-rto` (a
  restore drill fails beyond the `rto`), `backup-placement` (the off-site copy holds the dump;
  a critical service keeps two copies in different zones, one append-only) and the warning
  `data-declared` for a critical service on a database without `data`. With an `rpo`,
  `backup-missing` and `offsite-stale` fire at the `rpo` when it is tighter
  (`ayeops_backup_rpo_seconds`, `ayeops_offsite_max_age_seconds`), and the Reliability
  dashboard shows the last good dump next to its `rpo`. `offsite-stale` now reads its threshold
  from the agent and falls back to 26 hours.
- `aye inventory`: an [Ansible inventory](docs/inventory.md) of the manifest's hosts, grouped
  by zone, group, profile, module and service, as YAML or JSON, with `--check` for a committed
  copy; AyeOps itself runs no Ansible.
- [Checks](docs/checks.md): HTTP, TCP, DNS, sandboxed scripts and read-only SQL queries
  declared under a service, each with its metric and alert.
- [Flow baselines](docs/modules.md#flow-baselines): an alert that compares each series of a
  flow with its own level at the same hour of the week over four weeks.
- Local modules through `module_paths`, held to the same rules as the built-in ones.
- Grafana dashboards and alert messages in English or Ukrainian.
- One runbook page per built-in alert in [docs/runbooks](docs/runbooks/), shipped in the wheel
  so an installed `aye` serves their text.

### Added: monitoring modules (stable)

- `metrics`: VictoriaMetrics single-node and vmagent, with remote_write from agent hosts.
- `logs`: Loki and Alloy for the containers of the declared compose projects and journald.
- `node`: node-exporter with textfile collectors for battery, AC power and a pending reboot.
- `containers`: cAdvisor.
- `smart`: SMART health, bad sectors, NVMe wear and drive temperature.
- `gpu`: NVIDIA GPU temperature, memory and driver health.
- `network`: link state, speed, errors and Wi-Fi signal of the declared interfaces.
- `disk-forecast`: an alert when a filesystem fills up within 7 days.
- `probes`: blackbox-exporter for HTTP, TLS expiry and the host's own internet, and RDAP for
  domain expiry.
- `checks`: the runners of the declared checks.
- `grafana`: Grafana with the datasources, dashboards and alert rules of the enabled modules,
  the fleet Health, Services and Reliability dashboards and a Telegram contact point.

### Added: operations modules (stable)

- `hygiene`: a nightly prune of stopped containers, unused images and build cache.
- `image-updates`: Diun over containers on a floating tag.
- `updates`: self-hosted Renovate over your repositories, with open and overdue updates as
  metrics.
- `sentinel`: a watcher on another host that sends one Telegram message when the central host
  stops answering, and a dead-man ping while all is well.
- `ingress`: Traefik with HTTPS names for internal services and a wildcard certificate.
- `auth`: oauth2-proxy sign-in in front of every ingress route.
- `secrets`: a self-hosted secrets manager (Infisical by default) with its database and a daily
  dump.
- `errors`: self-hosted error tracking for the Sentry SDKs (GlitchTip by default).
- `portal`: two static pages from the manifest, where things run and how to reach them, with
  live status read through a read-only metrics proxy.
- `cloudflare`, `github`, `delivery` and `ai-usage`: edge traffic and free-plan limits,
  Actions minutes, delivery and quality metrics from `aye report`, and the spend and limits of
  AI providers.

### Added: preview modules

- `autopilot` (preview): level 1 in **shadow mode** only. For each critical alert it collects a
  dossier and asks Claude for up to three ranked hypotheses under hard spend caps, journals
  every run and measures its hit rate. Secrets in logs, labels and the environment are masked
  before the dossier leaves the host. It runs no action and messages nobody by default
  ([autopilot](docs/autopilot.md)).
- `reconciler` (preview): starts again a declared container that Docker left down, with a
  back-off and an alert when it gives up. It is the one module that changes a host on its own.
- `oncall` (preview): GoAlert escalation for critical alerts with a Telegram acknowledge button
  and quiet hours.
- `incidents` (preview): the incident journal from Grafana's alert state history and the
  `Incidents` dashboard, with requests lost behind the ingress and, with `oncall`, who
  acknowledged each paged incident in GoAlert and when; downtime in money is next on the
  [roadmap](docs/roadmap.md#failover-by-priority).
- `status` (preview): the reporter that pushes signed component states to the status page
  Worker.
- `mcp` (preview): an MCP hub on agentgateway with read-only tools; signing MCP clients in
  through the ingress is still on the [roadmap](docs/roadmap.md#mcp-hub).
- `vulns` (preview): a daily Trivy scan of every image the host runs.
- `eol` (preview): the days until end of support and of security support of the cycles the
  host's image tags carry, its OS and listed components, from endoflife.date once a day.
- `backups` (preview): the metrics contract of your own dump jobs and of the built-in dumps of
  `secrets` and `errors`, with alerts on a failed and on a missing run, the threshold taken from
  the job's cron schedule; a job with a `command` becomes a systemd timer that `aye deploy`
  installs.
- `objectstore` and `offsite` (preview): restic copies of a host's newest backup to Garage or
  an append-only rest-server on another host, with retention, a weekly restore test and an
  optional restore drill.

### Added: outside the kit

- The status page Worker in `cloud/status` (preview): a multi-tenant Cloudflare Worker with a
  D1 database, a signed push contract, notices and an admin API that must sit behind
  Cloudflare Access ([status page](docs/status.md)), in English (the default), Ukrainian and
  Russian.
- `aye report` for CI pipelines: a GitHub action, a GitLab include and a single-file script
  in `ci/`.

### Known limitations

- Linux hosts only; `aye discover` probes Linux, not macOS or Windows.
- Docker compose only; Kubernetes and Helm are on the roadmap.
- Python 3.13 or newer for `aye` itself.
