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

### Changed

- `errors`: GlitchTip 7.0.1 (from 7.0.0), without a database migration. An alert on one event
  within a minute, the default, no longer misses events, ignored issues send no alerts, traces of
  sentry-javascript 11 and sentry-python 3 are stored, and the sign-in library, aiohttp and
  oauthlib carry their security fixes. The user IP of an event comes from the `X-Forwarded-For` of
  a trusted proxy, no longer from `X-Real-IP` or the headers of a CDN
  ([runbook](docs/runbooks/glitchtip.md#from-700-to-701)). Django stays at 6.1.1, so the waiver of
  CVE-2026-132092 remains.
- `vulns`: findings in the kernel headers of an image, `linux-libc-dev` on Debian and Ubuntu and
  `kernel-headers` or `kernel6.12-headers` on RPM distributions, are no longer counted, so they
  no longer fire `vulns-critical-fixable`: the packages hold no code that runs, and a container
  runs on the kernel of its host ([docs](docs/modules.md#vulns)). The numbers of such an image on
  `AyeOps / Hosts` drop with the first scan after the update. The scan of the pinned images in CI
  no longer fails on them either.
- Images: Alloy v1.22.0 -> v1.22.1, blackbox-exporter v0.29.1 -> v0.30.0, mcp-grafana 2.5.0 ->
  2.7.0 and nvidia_gpu_exporter 2.0.0 -> 2.2.0, each pinned by the digest of its multi-arch index.
  A URL of `probes.http` or of an `http` check with escapes such as `%2F`, `%26`, `%25` or `+` is
  now requested as written; before, blackbox-exporter decoded it a second time, so undo any double
  encoding added to work around that. The read-only tools of the MCP hub stay the same, but
  `query_datasource` in `allow_write` of a `grafana` source, without effect before, now lets
  assistants send unfiltered queries to any data source through `render_grafana_app`.
- CI: actions/setup-node v7.1.0 -> v7.2.0, astral-sh/setup-uv v10.4.0 -> v10.4.2 and
  github/codeql-action v4.39.5 -> v4.39.7, which is out of the range of GHSA-r4rr-x8p7-qv2x; the
  `codeql` workflow passes none of the tokens that advisory is about. The status Worker's
  `@cloudflare/workers-types` 5.20261202.1 -> 5.20261208.1.

### Security

- `oncall`: the bridge reads a table row of the alert details in linear time. Before, the time grew
  with the cube of the spaces in a row that does not end with `|`: 2000 spaces in a label or an
  annotation held it for 7 seconds and 4000 for almost a minute, during the incident the alert is
  about (CodeQL `py/polynomial-redos`). The fields it reads stay the same.
- `updates`: Renovate 45.48.5 (from 45.6.3) closes 29 critical findings in the kernel headers of
  its image, `linux-libc-dev` 6.8.0-151.151 -> 6.8.0-163.163, and CVE-2026-137199 in cross-spawn,
  whose waiver is gone. It came out on 2026-12-22 and skips the two-week wait: Ubuntu published
  the fixed headers that same day, and no older release has them. The settings of the module stay
  the same. For a Docker Hub image with more than 1000 tags Renovate now knows the push date of
  the newest ones, so `minimumReleaseAge` holds their updates back where they came at once before
  with `timestamp-optional`, and lets them through later where they waited for ever without it.
  Renovate now runs `./mvnw` of a repository only when its global `allowedUnsafeExecutions` names
  `mavenWrapper`, which the module does not set: an update of the Maven Wrapper itself still raises
  the version, but no longer regenerates `mvnw`, `mvnw.cmd`, the wrapper JAR and the checksums, so
  do that by hand on its branch ([docs](docs/modules.md#post-upgrade-commands)). An update of Maven
  alone works as before.

## [0.6.0] - 2026-12-24

### Upgrading from 0.5

1. Move the pin of the manifest to `ayeops: ">=0.6,<0.7"` and run `aye check` before anything
   else: several new rules refuse manifests that passed in 0.5, and `aye render` and `aye deploy`
   stop with them. The next four items name the ways out.
2. **Your own compose files** (`service-catalogued`, `compose-include`): give every service of a
   file listed under `compose` an entry under `services`, or a reason in the host's
   `uncatalogued`. Rename a service whose name another compose project or a module of the host
   uses, and keep the old name as a network alias. List a base file and its override with one
   project, `{file: compose.override.yaml, name: shop}`, and list every included file too, with
   the project of the file that includes it.
3. **Probes and checks of ingress routes** (`ingress-probe`, `check-route`): change an `http://`
   URL of an ingress name in `probes.http` to `https://`, and point an `http` check of a route
   behind the sign-in at `http://<service>:<port>` on the host of the ingress. Where a route
   without the sign-in redirects at its root, probe the page it leads to, such as
   `https://grafana.<domain>/login`: a redirect or a 401 counts as an answer.
4. **Backups and off-site copies** (`backup-rpo`, `backup-placement`): raise an `rpo` that left no
   room for the time from the start of the dump to its off-site copy. For a service with `offsite`
   in `copies`, the pattern in `offsite.source` has to match the `output` of its job, the file name
   included, and the dumps of no other job: where jobs share a pattern, give each its own entry in
   `offsite.source`. Let a job that writes a directory write one file and set its `output` to that
   file, or declare one job per dump.
5. **Intervals, retention, on-call and sentinel**: keep `metrics.scrape_interval` and
   `probes.internet_interval` within `1s` to `2m` (`scrape-interval`), and `metrics.retention` at
   `15d` or more with a baseline alert, better `29d` (`baseline-retention`). Give an
   `oncall.escalation` a step with `notify: person` (`oncall-person`), and set `twilio: false` or
   publish GoAlert on a public address when its ingress has a private one (`oncall-twilio`). Give
   a sentinel a `grafana` check, or drop it with `{name: grafana, enabled: false}`
   (`sentinel-checks`). When `root_url` is not set and the host of Grafana runs `auth`, that check
   asks `https://<route>.<domain>` of the ingress route, so the host of the sentinel has to resolve
   and reach that name. Without `auth` it needs an https `root_url` or an exposed port 3000.
6. A pipeline with `aye check --strict` also stops at the new warnings: `logs-ingest-auth`,
   `offsite-source`, `offsite-shared-key`, `baseline-retention` under `29d` and
   `metrics-ingest-auth` for a URL target with `token_env`, on a host that reports to no store of
   the manifest while another host runs `ingest_auth`. For the last one name the host in the
   `ingest_hosts` of the server the URL leads to, or, when it leads to another store, write
   `without_auth: <why>` in the `metrics` of the host that ships. `offsite-source` also comes for a
   daily dump of your own cron: declare its job, with its `schedule`, in `backups`, name it in
   `offsite.source`, such as `{acme-db: /var/backups/acme/*.dump}`, and let the cron line run the
   dump through `backup_run.sh`, or `backup-missing` (critical) fires. Such a job has no `output`:
   that key goes only with `command`, and then a timer of the kit runs the dump, so the cron line
   has to go. `offsite-shared-key` has no waiver: the way out is `provider: rest-server` or one
   client per Garage store.
7. Install `setsid` and `flock` (util-linux or busybox) where they are missing: **a deploy to a
   host without them is refused** before any file moves. `aye doctor` names such hosts in its
   `tools` row.
8. Run the `aye host-init` script again on every host deployed with `--helper`. Until then the
   deploy goes through and says that a lost connection can stop `docker compose up` half way.
9. Self-hosted Infisical: **`aye secrets pull` stops when the folder holds other values of the
   keys that open Infisical** than the `.env` of its host. Delete `AYE_SECRETS_ENCRYPTION_KEY`,
   `AYE_SECRETS_AUTH_SECRET`, `AYE_SECRETS_DB_PASSWORD` and `AYE_SECRETS_CACHE_PASSWORD` from the
   folder, and keep them in that `.env` and in a copy outside the host. A host that starts
   Infisical through `aye secrets run` needs them in its `.env` first. Take a dump before the
   deploy, since the migrations of the new version go only forward, and do not rotate the
   encryption key in the server console while you may still go back: the old version does not start
   with the longer key. Give hosts that share a project
   [one each](docs/runbooks/infisical.md#what-separates-the-hosts).
10. Off-site copies: **a source that is not a `pg_dump --format=custom` file is no longer copied
    until it sets `verify: none`**. A dump made less often than daily needs its job, with its
    `schedule`, in `backups`, and a key of its own in `offsite.source` unless the single pattern
    matches the `output` of that job alone. Otherwise a new file is expected every 24 hours and
    `offsite-stale` (critical) fires on the days between; `aye check` warns about such a pattern
    (`offsite-source`).
11. Backup commands with a pipe fail when any stage fails, `| head` included (code 141). Join the
    steps with `&&`, and install `bash` where `/bin/sh` has no `pipefail`.
12. Metrics servers with `ingest_auth: true`: **the shared `AYE_METRICS_INGEST_TOKEN` opens nothing
    any more.** Name hosts that ship through another URL or from another manifest in
    `ingest_hosts`, and set one `AYE_METRICS_INGEST_TOKEN_<HOST>` per agent on the server before
    the first agent is deployed. `aye secrets gen` makes them; do not copy the old value into them,
    since vmauth does not start with the same token twice. Put the copy of its own token into
    `AYE_METRICS_WRITE_TOKEN` of each agent, into `AYE_METRICS_MIRROR_TOKEN` where `mirror` names
    the server, and into the `token_env` variable of a URL target. Deploy the server last: until
    then every updated agent gets `401` and queues its samples. For the rollout silence, by the
    titles of the rules, `host-down` and the critical alerts that fire too when only such agents
    feed them: `backup-missing`, `offsite-stale`, `objectstore-down`, `reststore-down`
    ([steps](docs/modules.md#authenticated-ingest)) and those of your own `services`, which all
    fire on missing data.
13. Mark a host with the `node` module that is in the manifest but not installed yet
    `volatile: true` until it is, or `host-down` (critical) fires for it; a volatile one raises only
    `host-gone` (warning). A host without `node` needs nothing: `aye check` refuses `volatile`
    there.
14. `hygiene` with `volumes: true` needs Docker Engine 23: upgrade an older engine or set
    `volumes: false`, or `hygiene-stale` fires.
15. Allow more time for the rollout. `aye deploy` waits until no container is `starting`, up to
    `--health-timeout` (600 seconds) per host, and about 5 minutes on a host where a service with
    a 5 minute healthcheck is recreated. Raise the time limit of the CI job or `--parallel`.
    Grafana, the PostgreSQL and Valkey containers, Infisical and most agents and exporters of the
    kit are recreated once on new images. VictoriaMetrics, vmagent, vmauth, the vmalert of
    `delivery`, Loki and the Alloy of the log server are recreated on the same images with new flags
    or a new config, so the metrics and the log store restart once too. PostgreSQL needs no dump and
    restore; its [release notes](https://www.postgresql.org/docs/release/18.7/) name the kinds of
    index to `REINDEX`.
16. Status page: run `aye status deploy` once. It applies the migration `0004_snapshots.sql`, which
    the new Worker needs. With `status_page.notify` it ends by asking Telegram for the chat from
    the machine that deploys, and fails when Telegram refuses the bot or the chat; the Worker is
    deployed by then. On the free plan compare your components with the
    [budget](docs/status.md#free-tier-budget): each tenant writes about 1,464 more D1 rows a day.
17. Deploys that report from a GitHub-hosted runner on a tag or a release count under the tag and
    leave `deploy-failed`, `deploy-slow` and `delivery.expect`: run them on a branch of
    `delivery.branches`, or push the report from a runner on the private network
    ([delivery](docs/delivery.md#deploys-from-a-tag)).
18. On-call: open your GoAlert profile and verify the email and voice methods. The alert
    `oncall-method-disabled` fires 30 minutes after the upgrade for each one that is still
    disabled; `email: false` drops the email method.
19. Expect alerts that could not fire before, each on a fault that may be there already:
    `route-backend-down`, `status-notices-failing`, `ai-spend-spike`, `oncall-repeats-stalled` and
    the four `*-exporter-stale` alerts.

### Added

- `aye check` rule `service-catalogued`: every service of a compose file listed under a host's
  `compose` has an entry under `services` with that `host`, or a reason in the host's new
  `uncatalogued: {<service>: <reason>}` map, a waiver that can end like the others and that the
  portal shows. The rule also refuses one name for two containers of a host: the same service in
  two compose projects, or a compose service named like one of a module.
- `aye check` rule `compose-include`: a file that a listed compose file pulls in with `include` is
  a local file listed under `compose` too, with the same project `name`. `aye` reads the services
  of listed files only, so an included one stayed unseen.
- `aye check` rule `check-route`: an `http` check may not ask the URL of an ingress route behind
  the sign-in, where it reported the identity provider instead of the service. The check goes to
  `<service>:<port>` over the compose network ([checks](docs/checks.md)).
- `aye check` rules `scrape-interval` (`metrics.scrape_interval` and `probes.internet_interval`
  between `1s` and `2m`: with a longer one a host counts as down between two scrapes and its alerts
  never fire), `baseline-retention` (the store keeps at least 2 weeks plus the `window` of a
  baseline alert, with a warning under 4 weeks plus the window) and `alert-query-length` (no
  rendered alert query is longer than the 262144 bytes the store reads).
- `aye check` rules `oncall-person` (an `oncall.escalation` has a step with `notify: person`) and
  `oncall-twilio` (with `twilio: true` the ingress that serves `oncall.url` has a public address,
  since Twilio fetches every call from it).
- `logs`: `ingest_auth: true` on a `role: server` puts vmauth in front of Loki on port 3100, as the
  service `loki-auth`. Agents push with `AYE_LOGS_WRITE_TOKEN`, a copy of the server's
  `AYE_LOGS_INGEST_TOKEN`; Grafana and the autopilot on another host query with
  `AYE_LOGS_READ_TOKEN`, a copy of `AYE_LOGS_QUERY_TOKEN`; `aye report` pushes with
  `AYE_LOGS_TOKEN`, and `push: {url}` takes a `token_env`. Without a token only `/ready` answers.
  To turn it on, set the tokens, deploy the agents first and the server last: Alloy drops lines
  that are refused with `401`. It is off by default, and `aye check` warns (rule
  `logs-ingest-auth`) when 3100 is exposed on a non-loopback address without it, unless
  `without_auth: <why>` says why ([authenticated logs](docs/modules.md#authenticated-logs)).
- `offsite`: `source` takes a map of backup job to pattern, `{acme-db: /var/backups/acme/*.dump}`,
  each with its own `verify` when needed. One snapshot a day holds the newest dump of every job,
  the restore test reads each of them back, and `restore_drill.backup` names the one to drill.
  `ayeops_offsite_file_timestamp_seconds{backup}` is the time of the copied dump
  ([sources](docs/modules.md#sources)).
- `aye check` rule `offsite-source` also refuses a key that is no job of the host and two patterns
  that can match one file. It warns when the dumps of two jobs match one pattern, when a job writes
  a directory of which one file would be copied, and when no declared job is known to write the
  single pattern, since the agent then expects a new dump every 24 hours.
- `aye check` warning `offsite-shared-key`: more than one host copies to a Garage `objectstore`.
  They share one key, so whoever takes over one host can delete the off-site copies of all of
  them. `provider: rest-server` gives each host its own user and repository. `aye permissions`
  says the same next to the key.
- `backups`: `min_bytes` of a job is the smallest size of a good dump; a run that leaves less
  fails, whatever its command exits with. A script that your own cron runs through `backup_run.sh`
  passes it as `-m <bytes>`.
- Alert `reststore-suspect-snapshots` (critical, 5m): a client of the append-only store added
  snapshots that are older than the newest one seen before, more than an hour in the future, or
  more than one a day and two spare. The store removes nothing from that repository until every
  listed snapshot is removed or accepted
  ([runbook](docs/runbooks/reststore-suspect-snapshots.md)).
- Alert `route-backend-down` (warning, 5m): the service of an ingress route accepts no TCP
  connection. It covers the routes behind the sign-in and those to VictoriaMetrics, where Traefik
  answers a probe with a redirect whether the service runs or not, and needs a blackbox-exporter of
  `probes` on the host of the ingress ([probes](docs/modules.md#probes-of-ingress-routes)).
- Alerts `github-exporter-stale`, `cloudflare-exporter-stale`, `ai-usage-exporter-stale` and
  `rdap-exporter-stale` (warning, 10m): the exporter has completed no poll for three intervals and
  ten minutes, so its numbers are frozen. `/health` answers 503 in the same state.
- Alert `oncall-method-disabled` (warning, 30m): GoAlert keeps a contact method of the person on
  call disabled, so it notifies nobody until its code is entered. Alert `oncall-repeats-stalled`
  (warning, 5m): the bridge has not finished its repeat loop for 5 minutes, and its `/health`
  answers 503.
- Alert `status-notices-failing` (warning, 15m): Telegram refuses the bot or the chat of the
  status page notices, or no check has got through for 3 hours. The Worker asks for the chat once
  an hour, follows a group that became a supergroup, and gives the state to the reporter
  (`ayeops_status_notices_ok`) and in `GET /api/admin/notices`. A refused notice counts until a
  message gets through or the manifest names another chat ([notices](docs/status.md#notices)).
- `aye status deploy` ends with a check of the Telegram chat. `--test-notice` sends a real message,
  the only proof that the bot may write there; run it after every change of the chat. An accepted
  one also clears a refusal the Worker holds.
- `aye deploy --health-timeout <seconds>` (default `600`): how long the containers of a host may
  stay `starting` before the deploy fails.
- `aye doctor`: a `tools` row that fails a host without `setsid` or `flock`, and a warning for
  Docker older than 23, whose volume prune deletes named volumes.
- `generated` in `module.yaml` takes `each`, for one variable per item of a list, and `local: true`,
  for a value that stays in the host's `.env` because the secrets manager needs it to start. In a
  module of your own only `aye permissions` and `aye secrets gen --manifest` know that mark:
  `aye secrets push` stores such a key, and `pull` drops it when the folder lacks it
  ([write your own module](docs/modules.md#write-your-own-module)).

### Changed

- `host-down` names the hosts of the manifest that run `node` and ship to the store Grafana reads.
  It fires for a host that never reported and lasts until the host reports or leaves the manifest;
  in 0.5 it resolved by itself a day after the last sample. `host-gone` does the same for volatile
  hosts. The series of a declared host carry `host`, `project` and `group` and no `job` or
  `instance`, so a silence that matches on those two stops matching. The other hosts are judged as
  in 0.5, by the samples of the last day: one of another manifest, one removed from the manifest,
  and one that ships through a `url` other than the server's own address (a DNS name, a proxy, a
  tunnel). With `ingest_auth` on the server, naming a host of the manifest in `ingest_hosts` makes
  it count as declared.
- `aye deploy` calls a host deployed only when every container has left the health state
  `starting`; before, a service that had just been recreated passed unseen. The
  [deploy record](docs/deploy.md#deploy-record) keeps the time `docker compose up` returned, not
  the end of the wait.
- Probes of ingress routes do not follow redirects: 200, 204, a redirect and 401 count as an
  answer. For a route behind the sign-in `probe-failing` means that Traefik or the sign-in does not
  answer, `route-backend-down` watches the service, and the history of `probe_success` changes its
  meaning. A route to Grafana, one in `auth.open` or one of an ingress without `auth` still answers
  for its service, except at the root of a VictoriaMetrics route
  ([probes](docs/modules.md#probes-of-ingress-routes)). `ingress-probe` is satisfied by any
  `https://` page of a route, no longer only by its root, and refuses an `http://` URL of an
  ingress name, which Traefik answers with its redirect whatever the service does.
- `backup-rpo` adds the time from the start of the dump to its off-site copy, so an `rpo` that
  only just passed can fail; the example moved from `26h` to `27h`. `offsite-stale` fires at the
  `rpo` minus the age the dump already has when it is copied, when that is less than 26 hours.
- `backup-placement` compares the file name of a job's `output` with the pattern of
  `offsite.source`, not only the directory: a service with `offsite` in `copies` whose job writes
  `acme.sql.gz` next to a source of `*.dump` passed in 0.5, although its dump never left the host,
  and is refused. Correct the pattern or the `output`.
- `aye check` prints no warnings while an error stops it before the other rules run: an unknown
  profile or module, a module without the one it needs on the same host, or an error in a module of
  your own, in the YAML of a compose file or in the settings of a module. 0.5 printed them next to
  such an error; now they appear once it is fixed.
- `sentinel`: on a host with `auth` the default `grafana` check also comes from the ingress route
  when `root_url` is not set, and then uses HTTPS even when port 3000 is exposed. `sentinel-checks`
  refuses a sentinel whose watched host runs Grafana when no check named `grafana` comes out of the
  defaults or is listed; `{name: grafana, enabled: false}` drops it on purpose.
- `oncall-failing` also covers a bridge that cannot write its state (`op="state"`, usually a full
  disk), a failed run of the repeat loop (`tick`), a bundle whose alerts could not be read
  (`bundle`) and a GoAlert message of an unknown kind (`unknown`). The
  [runbook](docs/runbooks/oncall-failing.md) has rows for each; read those of `bundle` before you
  restart the bridge.
- `metrics`: with `ingest_auth` vmauth names its users `agent-<host>` instead of one `agents`, so
  `vmauth_user_requests_total` counts the writes of each host under its own `username`. Change a
  panel or an alert of your own that selects `username="agents"`.
- `github`: an imported report carries the branch or tag of its workflow run. `AYE_BRANCH` and a
  `branch` label in the report change nothing there, except for the `aye_pr_*` series, whose
  branch is the base of the pull request.
- `aye secrets pull` names every key whose value it changed or dropped and keeps the old file as
  `.env.previous`, mode 600, until a later pull changes or drops a value. That copy holds secrets:
  keep it out of git and delete it once the old values are not needed. `pull` also reads the old
  `.env` first and stops when that file is not UTF-8.
- `objectstore` with `provider: rest-server` keeps every snapshot of the last week, or of
  `keep_daily` days when that is more, not only the newest of each day, and counts days, weeks and
  months in UTC. The first pass that finds snapshots records them and removes none.
- Status page: the page and `GET /api/status` come from Cloudflare's edge cache for up to
  30 seconds, so a new state, an incident or a maintenance window can show that much later than it
  is saved. A changed title or component is on the page after the next cron minute and those
  30 seconds, no longer at once ([caching](docs/status.md#caching)).
- Status page: a cron run makes at most 18 D1 queries for all tenants and components together. It
  made two more per component before, so about 20 components reached the 50 queries a run that the
  free plan allows; the rows written a day are the limit that is left, about 22 probe-only or
  16 pushed components ([budget](docs/status.md#free-tier-budget)).
- `image-updates-proxy` is a small Python service of the kit with 48 MB and 0.25 CPU (was 32 MB and
  0.1); raise a `resources` override that is lower.
- Images: Infisical v0.167.14 -> v0.167.23, mcp-grafana 2.3.0 -> 2.5.0, Garage v2.5.0 -> v2.6.0,
  Trivy 0.76.2 -> 0.77.0, and Python 3.13.18 of the agents and exporters from Alpine 3.23 to
  Alpine 3.25, each pinned by the digest of its multi-arch index. Infisical also answers MCP
  clients at `<url>/api/mcp`, on by default; an organization admin can
  [turn it off](docs/runbooks/infisical.md#upgrades).
- `updates`: the documentation asks for a bot user behind `AYE_UPDATES_TOKEN`. The token of a
  GitHub App expires after an hour and the module does not renew it. It also names two exceptions a
  `minimumReleaseAge` over container images needs in the `renovate.json` of your own repositories:
  without them updates of GHCR and Quay images, which give no push date, and of official images,
  whose wait starts again with every rebuild, stay out without a pull request or an alert
  ([updates](docs/modules.md#updates)).
- `renovate.json` of this repository offers updates from GHCR and Quay, which give no push date,
  and those of the official images at once instead of holding them back without a word. A host that
  runs Renovate for this repository replaces its `allowed_commands` entry with the
  [two in the documentation](docs/modules.md#post-upgrade-commands), which install locked wheels
  and build no package next to the token.

### Fixed

- `aye deploy`: a cancelled CI job, Ctrl-C or a lost connection during `docker compose up` left a
  host between its old and its new containers. Compose runs detached from the ssh session and
  finishes on the host, the deploy connects again up to three times, and a second deploy waits up
  to 10 minutes for an earlier one ([a lost connection](docs/deploy.md#a-lost-connection)). A host
  whose logind has `KillUserProcesses=yes`, which is not the default, still ends Compose with the
  ssh session.
- `hygiene`: with `volumes: true` on a Docker Engine older than 23 the nightly prune deleted every
  volume without a container, named ones included. The runner refuses that step there, prunes the
  rest, sets `ayeops_hygiene_volume_prune_refused` and counts the run as failed. The dry run also
  counts the anonymous volumes of the containers it would prune.
- `backups`: a command with a pipe took the exit code of its last stage, so a refused `mysqldump`
  piped into `gzip` counted as a good dump of 20 bytes. Such a command runs with `pipefail`
  ([pipelines](docs/modules.md#pipelines)); a script that your own cron runs through the wrapper
  sets it itself. When the output of the job is a file, the one a failed run wrote moves to
  `<job>.failed` in the same directory, over the one of the failure before, and `offsite` does not
  copy it. That includes a good dump whose command failed in a later step, such as deleting old
  dumps: rename it back. A directory stays as it is: `offsite` may copy half a dump from it, and the
  [runbook](docs/runbooks/backup-failed.md) says how to tell that file from the last good dump.
- `offsite`: when dumps stopped, the agent sent yesterday's file again and called it a success, so
  `offsite-stale` never fired. A run counts only when the repository holds every dump due by the
  schedule of its job, and is tried again every `retry_minutes` until it does.
- `offsite`: only the newest file of one pattern left the host, so a second dump job had no
  off-site copy while its service claimed one. `backup-placement` refuses such a claim, and that of
  a job whose `output` is the directory of the pattern. A job that makes a new directory every run
  is not recognised: there the agent fails with `no settled file matches`
  ([sources](docs/modules.md#sources)).
- `offsite`: the agent copied the file of a failed dump. It passes over files that are empty,
  smaller than the job's `min_bytes` or, with `verify: pg_dump` (the default), not in the custom
  format, and over names that end in `.tmp` or `.failed`, and takes the newest good one. Let the
  `command` of a job dump into a `.tmp` name and rename it to `$AYE_BACKUP_OUTPUT` with `&& mv`, as
  the example does: a dump written straight to its final name stays there half done when the host
  goes down in the middle.
- `objectstore` with `provider: rest-server` did not start: `htpasswd` found no writable temporary
  directory in the read-only container.
- `oncall`: critical alerts that started together sent the person on call no Telegram message; only
  the ops channel got them. GoAlert merged them into one bundle, which the bridge dropped. The setup
  switches bundles off, so each alert gets its own message, button and repeats, and a bundle that
  still arrives is opened into its alerts. GoAlert's own limits, one email a minute, and one call a
  minute and three in 15 minutes, delay those two in a large outage.
- `oncall`: an escalation step with `webhook:` was refused by GoAlert's list of allowed addresses,
  and the setup took the policy left half-made for a good one when it tried again seconds later, so
  that step and those after it were missing. The setup allows the addresses of the steps, creates a
  policy with all its steps at once, repairs one that differs, and fails when no step notifies the
  person.
- `oncall`: a full disk ended the repeats of unacknowledged alerts until the bridge was restarted.
  It goes on from memory and writes its state again once it can. A GoAlert answer that is cut
  short no longer ends the setup.
- `oncall`: with GoAlert behind the sign-in, Twilio could not fetch what a voice call says. The
  ingress lets `POST` to the two callback paths of Twilio through without the sign-in, and GoAlert
  refuses a request without Twilio's signature.
- Telegram dropped a whole alert message over one `<` in a title, a summary or a label. Names,
  scopes, summaries, host names and link addresses are escaped, and long texts are shortened inside
  the text and below Telegram's limit, never inside a tag.
- Maintenance windows on several dozen hosts could make the alert queries longer than the 16384
  bytes VictoriaMetrics reads. Module alerts with such a query never fired, and those of `services`
  fired with nothing wrong. The rules name each window once, and the `metrics` module starts the
  store with `-search.maxQueryLen=262144`.
- `tls-expiring` watched the certificate of the identity provider for a route behind the sign-in,
  because the probe followed the redirect. It reads the certificate Traefik serves.
- `ai-spend-spike` could not fire: its expression compared the spend of the day with an empty
  result. A provider without cost on most of the last seven days raises it on any day above
  `spike_floor_usd`.
- A cut response ended the polls of the `cloudflare`, `ai-usage` and RDAP exporters,
  `grafana-reader` and the admin of a Garage `objectstore`, and a cut response or a network error
  froze the values of the `github` exporter, while `/health` stayed green and the last values were
  scraped as fresh. The failed query reports 0 and the next poll runs.
- `github`: an encrypted or damaged report archive could stop every later poll of the exporter, and
  an oversized one was downloaded and refused again at every poll. Such an archive is skipped for
  good, counted in `ayeops_github_reports_unreadable_total`, and keeps
  `ayeops_github_report_import_success` at 0 until a report made after it is imported or the
  archive is older than `lookback_hours`.
- `github`: one failed request for the visibility of a public repository counted its free Actions
  minutes against the included ones for a day, so `github-minutes-limit` could fire for nothing.
  The exporter keeps the visibility it knew and asks again on the next poll; only a 403 or 404 is
  remembered as unknown.
- Status page: every view read the history from D1, so page views could use up the daily quota
  that the pushes, the cron and the Telegram notices need. A view reads one stored row per tenant
  behind Cloudflare's edge cache. Anonymous traffic can still use up the 100,000 requests a day of
  the free plan; [status](docs/status.md#free-tier-budget) describes a rate limiting rule.
- `secrets`: `aye secrets gen --manifest` stored fresh values of the four keys that open a
  self-hosted Infisical, and the next `aye secrets pull` wrote them over the live ones. `gen`,
  `push` and `run` leave these keys out, and `pull` keeps those of the old `.env`, refuses other
  values, and warns when it takes one that the old file lacks. `aye permissions` lists them first
  and gives the order: `aye secrets push .env` before `gen` without `--env-file` and before `pull`
  ([runbook](docs/runbooks/infisical.md#first-run)).
- Portal: `aye render` stopped with `KeyError: 'n'` when a host probed a single URL.

### Security

- Grafana 13.2.7 -> 13.2.9 fixes CVE-2026-142621, through which a user with the role Viewer, or an
  anonymous visitor where that is enabled, could run code as the Grafana process, and the other
  vulnerabilities of 13.2.8 and 13.2.9. Deploy the Grafana host soon.
- PostgreSQL 18.6 -> 18.7, 17.11 -> 17.12, 16.15 -> 16.16, 15.19 -> 15.20, and 14.24 -> 14.25 for
  the dumps of `backups`: the security releases of 2026-11-12. Valkey 9.2.0 -> 9.2.2 in `errors`
  and `secrets` fixes eight vulnerabilities.
- `metrics`: with `ingest_auth` every agent host has its own write token,
  `AYE_METRICS_INGEST_TOKEN_<HOST>` on the server, and vmauth forces the `host` and `project` of
  its samples, and the `group` when the host has one. With the shared token, one host could write
  series of any other, its `host-down` and backup metrics included. `ingest_hosts` gives a token to
  a host of another manifest, whose `host` alone is forced, or to one of this manifest that ships
  through a DNS name, a proxy or a tunnel. `aye check` warns (rule `metrics-ingest-auth`) about a
  URL target with `token_env` that may need it, on a host that reports to no store of the manifest.
  No token limits how many series a host sends
  ([authenticated ingest](docs/modules.md#authenticated-ingest)).
- `probes`: only the hosts that declare `links` in the manifest can hold back `host-down` of a zone
  that does not answer. Before, the `blackbox-link` samples of any host that writes to the store
  could mute the alert of another host.
- `metrics`: vmagent reads the credentials of `remote_write` and `mirror` from its environment;
  they stood on its command line, where the process list of the host showed them. The profiler
  under `/debug/pprof/` of VictoriaMetrics, vmagent, vmauth and vmalert is closed to everyone.
- `logs`: Loki refuses delete requests in every install, which anyone who reached its port could
  send before; `retention` still removes old lines. Alloy on the log server drops the lines Loki
  logs about it for every query.
- `github`: the exporter imports report artifacts only from runs of the repository itself. A pull
  request from a fork could write samples, and a label `__name__` could rename a line to any
  series. Labels that start with `__` are rejected, and an artifact may add 1000 series, a branch
  10 000 new ones a day and a repository 50 000. Refused runs are counted in
  `ayeops_github_reports_refused_total`, and the lines past a limit, which are lost, in
  `ayeops_github_report_lines_rejected_total`. A repository that loses lines to its 50 000 also
  fires `github-report-import-failing` until the next UTC day or a restart of the exporter
  ([runbook](docs/runbooks/github-report-import-failing.md)).
- `image-updates`: the docker proxy answers the container list, an image inspect by id and a ping
  over a unix socket that only the agent shares. The TCP proxy it replaces let a process on the
  host read the environment, logs and files of containers.
- `objectstore` with `provider: rest-server`: a client that was taken over could add back-dated or
  excess snapshots until the retention dropped the real ones. The store checks what is new before it
  removes anything and removes exactly the snapshots it has checked. Good copies still age out by
  the policy, 29 to 62 days after the first bad one with the defaults
  ([append-only copies](docs/runbooks/offsite-append-only.md)).
- `secrets`: the runbook and `aye permissions` give each host an Infisical project of its own. It is
  the only boundary between hosts that Infisical keeps without a licence, so hosts that share a
  project can read each other's secrets. The trusted IPs that both asked for in 0.5 need a licence,
  as do a read-only custom role and the audit log: a client id and secret work from any
  address that reaches the `url`, and the role *Viewer* reads every environment and folder of its
  project. Keep the identity file at mode 600 and delete the client secret of a host you retire
  ([what separates the hosts](docs/runbooks/infisical.md#what-separates-the-hosts)).
- A label value could put a link into the Telegram or Slack alert chat; host names and summaries
  are escaped in both.
- `busybox:1.38.0`, `busybox:1.38.0-musl`, `postgres:19.0-alpine3.24` and `python:3.13.18-slim` are
  pinned to the digests their tags point to after the official-images rebuilds of 2026-12-14
  (busybox), 2026-12-16 (postgres) and 2026-12-23 (python).
- `ci/image_vulns_waivers.json`: CVE-2026-132092 in the Django of GlitchTip (the pinned 7.0.0 has
  6.1.1; 7.0.2 of 2026-12-20 is the first release with the fixed 6.1.4, too new for the two-week
  wait) and CVE-2026-137827 in the `apache2-utils` of `restic/rest-server` (`mod_http2` of a server
  the image does not have).
- The locked `vite` of the status Worker's tests moves from 8.3.4 to 8.4.1, out of the range of
  GHSA-p4f5-76q4-ffq7. The Worker itself does not ship it.
- Releases are built by a uv of a fixed version and checksum, with the build backend and its
  dependencies locked by hash, in a job that can only read the repository; a second job signs and
  publishes. An install with `uv tool install git+...` uses the same versions of the backend
  ([releasing](docs/releasing.md#what-the-workflow-does)).
- Every workflow that installs uv takes version 0.13.9 and checks its checksum, no longer the
  version `setup-uv` picks that day. Renovate proposes a new one after 30 days in a pull request
  named `uv`, where the uv image of `tests/e2e/box.sh` is moved by hand; a test fails while the two
  differ ([the box](docs/e2e.md#the-box)).
- The `image-tags` workflow fails every Monday when a pinned image has had a later patch release for
  more than four weeks, of the same variant or on one of the next two Alpine versions. Renovate
  never changes the suffix of a tag, so a move to a newer Alpine is made by hand.
  `ci/image_digest.py --overdue` runs the same check
  ([CONTRIBUTING](CONTRIBUTING.md#known-vulnerabilities)).

## [0.5.0] - 2026-12-10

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
- `autopilot`: `mode: act`, the first slice of autopilot level 2. Plain code restarts the
  container of the first hypothesis, `restart-container` only, for the cause classes listed in
  `actions` (each with `confirm: always`, `degraded` or `never`). It acts only while the class's
  rank-1 hit rate and precision from the journal are at least `hit_rate_floor` over
  `hit_rate_min_runs` labelled runs each, and within `actions_per_hour` and `actions_per_day`.
  The dossier is saved first. A confirmation is asked in the on-call chat, through a second
  Telegram bot with `confirm_bot` and `confirm_users`, or with `autopilot.py confirm` on the
  host. It is single-use, bound to its run and action, and expires after `confirm_minutes`.
  After the restart the agent watches the service's probes and alert rule for
  `health_window_seconds`, reports, and stops when that did not help; it never tries a second
  hypothesis. `autopilot.py pause` and `resume` hold every action, and the state survives a
  restart. Every refusal and action is written to the journal. Other actions, and services of
  other hosts, stay proposals. Shadow mode stays the default and renders no new variable,
  volume or endpoint ([autopilot](docs/autopilot.md)).
- `reconciler`: an executor for the autopilot. In act mode it listens on a Unix socket in the
  `autopilot-executor` volume, shared only with the autopilot. Each request must be
  HMAC-signed with `AYE_AUTOPILOT_EXECUTOR_SECRET`, generated by `aye secrets`, and no older
  than 60 seconds. Replays, unknown actions, undeclared services and services that are not
  targets are refused, and the executor keeps its own rate limits in its volume. The autopilot
  gets no Docker socket and no new capability.
- `aye check` rule `autopilot-act`: errors for an unknown class, an action that stays a
  proposal, act mode without the reconciler, with its `dry_run` or without oncall, and
  `confirm_bot` without `confirm_users`; warnings for each class that may act, for
  `confirm: never`, and for services of other hosts that stay proposals.
- Alerts `autopilot-action-unhealthy` and `autopilot-executor-failing` with runbooks. The
  metrics `ayeops_autopilot_actions_total`, `_actions_refused_total`,
  `_executor_failures_total`, `_confirmations_total`, `_confirmations_pending` and `_paused`
  show in a new "Autopilot actions" row of `AyeOps / Incidents`.
- Every `aye deploy` records itself on the host. A new `record` step writes
  `<dir>/.aye-deploys/ayeops_deploy.prom` with the time, commit, build time, who ran it
  (`AYE_DEPLOY_BY` or the login), the result, and the services whose image or config changed or
  that were removed; it keeps the last 20 deploys. node-exporter serves it as
  `ayeops_deploy_timestamp_seconds`, and `AyeOps / Hosts` draws each deploy as an annotation.
  Hosts set up by `aye host-init` before this need the script run again with `--helper`; until
  then the deploy goes through and says it was not recorded.
- `list_deploys` in the MCP `catalog` source: recent deploys per host from the metrics, on a
  hub host that runs the metrics server.
- The autopilot's dossier holds the deploys of the alert's host with the services each one
  changed, and the labeller counts an `aye deploy` that ended an incident as a `bad-change`
  fix.
- An alert drill: `drill: {at}` of the `grafana` module fires the rule `alert-drill` (label
  `drill="true"`, severity from `drill.severity`, default `warning`) for 10 minutes on the first
  `day` (default `mon`) of every month, or every week with `every: week`, at `at` UTC. It goes
  through the real notification policy and contact point, so a fleet proves its alert path end
  to end. `aye drill` prints the schedule, the next drill and the `curl` line that starts one
  now by pushing `ayeops_alert_drill_requested` into VictoriaMetrics. Alerts labelled
  `drill="true"` are not incidents: the `incidents` journal skips them (no downtime, degraded
  minutes, lost requests, cost or time to restore) and counts them in
  `ayeops_incidents_drills_total`. The oncall bridge marks a drill that pages as "Drill", and
  the autopilot ignores a drill even when it arrives outside its route.
- With a drill, `grafana-reader` records the last notification Grafana delivered to the contact
  point without an error, read from Grafana's contact point status and kept in its volume
  across restarts. `alert-delivery-stale` (warning) fires when nothing was delivered for the
  drill period plus a day (36 days monthly, 8 weekly), and `alert-delivery-failing` (critical)
  when the newest attempt failed. A sentinel watching the Grafana host adds the check
  `delivery` over the same record, so a lost alert path is also reported outside Grafana and
  stops its dead-man ping. Catalog rule `alert-drill`: a drill needs an `alerting.contact`
  other than `none`.
- A service's `cost`: `{monthly_revenue: <number>}` or `{value_query: <PromQL>}`, held by the
  rule `service-cost` (one of the two, a revenue above 0, a query that parses). The `incidents`
  journal prices each downtime incident with it, per service: `estimated` from
  `monthly_revenue`, spread by the share of the four weeks' successful requests the incident
  lost when the service is behind the ingress and evenly over the minutes of the month
  otherwise; `measured` from `value_query`, two hours after the end, as the median of the same
  minutes of the last four weeks minus what was earned and minus what came back in the two
  hours after, one line per incident in `costs.jsonl`. Degraded incidents cost no money and no
  currency is converted. New metrics `ayeops_incident_cost_total`,
  `ayeops_incident_priced_total`, `ayeops_service_cost_basis`, `ayeops_incidents_cost_pending`
  and `ayeops_incidents_value_queries_total`; the `Incidents` dashboard shows the cost in the
  range by basis, per week and per service with the cost per incident, and
  `AyeOps / Reliability` the cost per service over 30 days.
- `backups`: a job may name a PostgreSQL datasource of Grafana with `database` (its `uid`) and
  `version` (14 to 19) instead of a `command`, and the kit writes the dump. A timer runs
  `pg_dump --format=custom` in `backup-dumps`, a new idle container on the pinned
  `postgres:<version>-alpine` image, through the same wrapper, metrics and alerts. Each dump
  goes to `<directory>/<name>-<YYYYmmddTHHMMZ>.dump` (default `/var/backups/<name>`) through a
  hidden temporary file renamed on success, and the job's dumps older than `keep_days`
  (default 14) are deleted. The login is the datasource's, or the job's own `user` and
  `password_env`. Compose passes the password from the host `.env`, so it appears in
  `.env.example` and in `aye permissions` with the `pg_read_all_data` grant, and never in a
  rendered file.
- Rule `backup-database`: a database job names a `postgres` datasource that some `grafana`
  declares and whose `url` its host can reach as written (not `localhost` or `127.x`, and a
  bare compose name only on the Grafana host), and the database jobs of one host share one
  `version`.
- `secrets`: `provider: sops`, a secrets store with no server. Each host's `.env` lives in the
  manifest's repository as a SOPS-encrypted dotenv file, `secrets/<host>.env`, encrypted through
  `.sops.yaml` to that host's age key and the operators'. The host decrypts its own file with
  `aye secrets pull --provider sops --file <file>` and writes `.env` exactly as from Infisical:
  sorted, quoted, mode 600, one rename, nothing written on a failure. `gen`, `set`, `push` and
  `run` take `--provider sops` too (`gen` defaults to the host's file next to the manifest), pipe
  the plaintext to `sops encrypt` on stdin and replace the file only with output whose every
  value is encrypted. No container, volume, dump or required module is rendered for it. Needs
  `sops` 3.9 or newer, which AyeOps does not vendor; `age-keygen` makes each host's key once.
- Rules `secrets-sops-file` (the host's file exists, is UTF-8 and every value is encrypted),
  `secrets-sops-keys` (it holds every variable the host's compose requires) and
  `secrets-provider` (no Infisical setting with `provider: sops`), and the warning
  `secrets-sops-unused`; `aye check` reads the plaintext key names and needs neither `sops` nor
  a key. `aye doctor` checks `sops` (present, 3.9 or newer) and the age key file on hosts with
  `provider: sops`.
- `requires_when` in `module.yaml`: a Jinja expression over the module's settings that applies
  `requires` only while it holds.
- Private registries: the manifest's `registries`, fleet-wide or per host, names the `.env`
  keys of a pull-only user and token per registry, and `aye deploy` logs each host in to the
  registries it pulls from before the pull, in a docker config of its own
  (`<dir>/.aye-docker`) that only the deploy's pull and `aye doctor` read. An unchanged
  credential is kept without a registry request; a failed login is reported and the pull
  decides. `aye doctor` checks, per declared registry, that the host's login still reads an
  image, and fails a host where compose is missing with the dedicated docker config.
  `aye check` rules `registry-credential` and `registry-keys`, and the warning `registry-used`.
  `aye permissions` lists each host's registries with the pull-only grant for GHCR, GitLab and
  Docker Hub, and the rendered `.env.example` lists the credential keys. `aye host-init`
  installs the `login` step: the sudoers rule now has nine lines; run host-init again on hosts
  that use `--helper` with a private registry. With the SOPS provider the registry credential
  keys are required in `secrets/<host>.env` (`secrets-sops-keys`) and never warned as unused
  (`secrets-sops-unused`).
- `metrics`: a store budget. `budget: {disk: 40GB, series: 300000}` on `role: server` declares
  the room the store may take. The store's vmagent renames its `vm_app_version` series to
  `ayeops_metrics_store_info`, carrying `retention_seconds` and the declared budgets as labels,
  which alerts and panels read with MetricsQL `label_value()`. `metrics-store-budget` (warning,
  30m) fires per budget (`budget="disk"` from the sum of `vm_data_size_bytes`,
  `budget="series"` from `vm_cache_entries{type="storage/hour_metric_ids"}`) and is rendered
  only when a budget is declared. `metrics-store-forecast` (warning, 6h) needs nothing
  declared: bytes per stored sample times the last day's ingest rate times retention plus 31
  days, the store's peak by the VictoriaMetrics docs, against the disk budget or else the store
  size plus the free room on its disk. `aye check` refuses a budget on an agent (rule
  `metrics-budget`). The Health dashboard draws a "Metrics store" row: size against budget,
  room on disk and the peak at full retention, active series against the series budget, and
  new series per hour.
- `metrics`: a `drop` list of metric name patterns, or `{metric, labels}` entries, rendered as
  relabeling rules into `metrics/relabel.yaml`. On a server VictoriaMetrics applies them to
  everything it ingests (`-relabelConfig`); vmagent drops before shipping
  (`-remoteWrite.relabelConfig`) whenever it ships to `remote_write` or a mirror. `aye check`
  refuses a pattern RE2 reads otherwise than Python, and an entry that drops a metric or label
  an alert, a dashboard panel or a portal query of the fleet reads (rule `metrics-drop`).
- `metrics`: `ingest_auth: true` on a `role: server` puts vmauth in front of VictoriaMetrics on
  port 8428. Agents write to `/api/v1/write` only with `AYE_METRICS_INGEST_TOKEN`, delivery
  reports import only with `AYE_METRICS_REPORT_TOKEN`, and reads stay open while admin, delete
  and snapshot calls are closed from outside. Both tokens are generated on the server; agents
  copy the ingest token as `AYE_METRICS_WRITE_TOKEN` (or `AYE_METRICS_MIRROR_TOKEN`), which
  `aye permissions` and `aye secrets gen` name with its source. `aye check` warns (rule
  `metrics-ingest-auth`) when a metrics server exposes 8428 on a non-loopback address without
  `ingest_auth`; `without_auth: <why>` or `{reason, until}` waives it like other waivers, and
  `ingest_auth` on an agent is an error.
- `metrics`: `mirror` ships every sample to a second store, a host or a URL with `token_env`
  or `user`/`password_env`, through its own on-disk queue, so one target being down does not
  stall the other.
- `AyeOps / Hosts` draws a Vulnerabilities row (critical and high findings per image, how many
  have a fix, failed scans, the age of the last scan) and an End of support row (days left of
  security support and of support per component, soonest first, the components past it or of
  an unknown cycle, the age of the endoflife.date data). Each row appears only when its module
  runs on some host, and says so on a host without it. Every alert of `vulns` and `eol` now
  links to the panel that draws it.
- `eol` tracks the base system Trivy finds inside each image when `vulns` runs on the same
  host, so `redis:7`, `nginx:latest` and other images whose tag says nothing still count down
  to the end of their Debian, Alpine or Ubuntu base. `vulns` writes it as
  `ayeops_vulns_image_os{image,family,version}`.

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
- `gpu`: nvidia_gpu_exporter 2.0.0 (from 1.19.0), started with `--collect.backend=exec`.
  Exporter 2.0.0 reads the driver library through NVML by default, which exits at startup when
  `libnvidia-ml.so.1` cannot be loaded and renames the collection status metric to
  `nvidia_smi_nvml_return_code`; on the `nvidia-smi` backend the metrics, alerts and the
  `gpu-collect-failing` page stay as they were.
- `updates`: Renovate 45.6.3 (from 44.264.1). Renovate 45 drops the `docker` CLI from its image,
  needs Node 24.22.3 or 26, which the image ships, and its onboarding pull request now proposes a
  config that extends `config:recommended`; nothing in the module or in `renovate.json` changes.
- Images: cAdvisor v0.60.6 -> v0.61.1, Loki 3.7.8 -> 3.7.10, nginx-unprivileged
  1.31.5-alpine3.24 -> 1.31.7-alpine3.24, oauth2-proxy v7.15.5 -> v7.15.6, PostgreSQL of the 14
  restore drill 14.24 -> 14.25, Traefik v3.7.14 -> v3.7.20, VictoriaMetrics, vmagent and vmalert
  v1.153.0 -> v1.157.0, each pinned by the digest of its multi-arch index. The PostgreSQL
  `19.0-alpine3.24` image is pinned to its new digest; the official image was rebuilt on
  2026-12-08 when it added Alpine 3.25.
- CI: astral-sh/setup-uv v10.3.3 -> v10.4.0; the status Worker's `@cloudflare/workers-types`
  5.20261120.1 -> 5.20261125.1 and `@types/node` 26.6.6 -> 26.6.7.
- `ci/image_vulns_waivers.json`: CVE-2026-126837 in the MongoDB driver of Infisical (6.8.1,
  fixed in 7.8.0) is waived until 2027-02-01, because no Infisical release ships the fix yet;
  Infisical reaches the driver only through MongoDB app connections, dynamic secrets and
  credential rotation, and the forged SRV answer the advisory describes matters only for a host
  given without a port, which the `secrets` documentation now tells you to avoid. The waiver of
  the docker CLI's Go in Renovate is gone with Renovate 45, whose image has no docker CLI.
- The sudoers rule of `aye host-init` lists nine steps: `record` and `login` are new.
- `metrics-shipping-backlog`, `metrics-shipping-dropped` and the "Metrics waiting to be
  shipped" panel are per target (`url` label: `1:secret-url` remote_write, `2:secret-url`
  mirror).
- `secrets`: the dump job, `secrets/backup.sh`, the generated `AYE_SECRETS_*` variables, the
  Infisical permissions and the `metrics`, `node` and `backups` requirements apply only with
  `provider: infisical`, and `url` is required only there. `aye secrets gen` and
  `aye permissions` run despite `secrets-sops-file` and `secrets-sops-keys` findings, which
  `gen` fixes.
- `autopilot`: the hit-rate labeller credits a run to `source: autopilot` when the autopilot's
  own action left the service healthy. The verdict says "Nothing was run" only in shadow mode.
  The catalog's `secret_names` lists the two new act-mode secrets, and `rules.yaml` carries the
  two new alerts, which stay quiet without act mode.
- The autopilot route of the Grafana notification policy skips alerts labelled `drill="true"`.
- The PromQL reader of the tests and checks knows MetricsQL `label_value`.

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
- `aye deploy`: the registry token goes to `docker login` on stdin through the shell's builtin
  `printf`, never in an argument list, a log or the deploy record. The helper reads only
  `AYE_REGISTRY_*` keys of `.env`, and a `docker login` error that echoes the token is withheld.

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
