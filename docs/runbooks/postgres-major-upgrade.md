# PostgreSQL major upgrade

Moving the database of a module to a new PostgreSQL major: `glitchtip-db` of
[errors](../modules.md#errors), `infisical-db` of [secrets](../modules.md#secrets) and
`goalert-db` of [oncall](../modules.md#oncall). No alert leads here; the page is for the
release that changes the major.

## Why majors are held back

The three databases run the official `postgres` image with the volume mounted at
`/var/lib/postgresql`. From 18 on, the image keeps its cluster in
`/var/lib/postgresql/<major>/docker`. An image of the next major finds no cluster of its own
there, sees the old one in `/var/lib/postgresql/18/docker` and exits before it starts, by design
([docker-library/postgres#1259](https://github.com/docker-library/postgres/pull/1259)): the
data of one major needs `pg_upgrade` or a dump and restore to reach the next. A plain bump of
the image therefore takes the module down at the next deploy, and the backup services
(`glitchtip-backup`, `infisical-backup`) must stay on their database's major, since a
`pg_dump` older than its server refuses to dump it.

So Renovate never proposes a `postgres` major, in any file (`renovate.json`); minor versions
and new digests of the same major arrive as usual. A new major comes as a deliberate change of
the module that moves the database and its backup service together; the
[CHANGELOG](../../CHANGELOG.md) of that release says so and points here.

## The upgrade: dump and restore

`pg_upgrade` needs the binaries of both majors in one container, which no pinned image has;
AyeOps upgrades by dump and restore. The old cluster stays on the volume, set aside, until the
new one has proved itself, so the volume needs room for both and the dump.

Run it on the host, in the rendered directory of the host, before the release with the new
major is deployed there: `aye deploy` would start the new image on the old volume. The names
for each module:

| Module | Database | Application to stop | Database name and user | Dump |
|---|---|---|---|---|
| errors | `glitchtip-db` | `glitchtip glitchtip-worker` | `glitchtip` | `glitchtip-backup` |
| secrets | `infisical-db` | `infisical` | `infisical` | `infisical-backup` |
| oncall | `goalert-db` | `goalert oncall-bridge` | `goalert` | none, see step 2 |

The commands below are for secrets on 18; replace the names for the other two and `18` with
the major the database runs now.

1. Stop the application, so nothing writes after the dump:
   `docker compose stop infisical`.
2. Take a fresh dump and copy it off the volume:

   ```sh
   docker compose exec infisical-backup sh -c 'rm -f /backups/infisical-$(date -u +%Y%m%d)T*.dump'
   docker compose exec -e AYE_BACKUP_ONCE=1 -e AYE_BACKUP_HOUR=0 infisical-backup sh /backup.sh
   docker compose cp infisical-backup:/backups/infisical-<stamp>.dump .
   ```

   The second command prints `backup: wrote infisical-<stamp>.dump`. oncall has no dump
   service; dump from the database container instead:
   `docker compose exec -T goalert-db pg_dump -U goalert --format=custom goalert > goalert.dump`.
   The dump comes from the old major's `pg_dump`. That loads into a newer server as long as
   `standard_conforming_strings` is on, the default the modules keep; dumps made with it off do
   not load properly into PostgreSQL 19.
3. Stop the database and its dump service, and set the old cluster aside on the volume. The
   new image looks for old clusters in `/var/lib/postgresql/*/docker`, so it is the `docker`
   directory that gets another name:

   ```sh
   docker compose stop infisical-backup infisical-db
   docker compose run --rm --no-deps --entrypoint mv infisical-db \
     /var/lib/postgresql/18/docker /var/lib/postgresql/18/before-upgrade
   ```

4. Put the rendered files of the new release in place without starting everything (copy them,
   do not run `aye deploy` yet), then start the database alone. It creates an empty cluster of
   the new major with the user, database and password of `.env`:
   `docker compose up -d infisical-db`, and wait until `docker compose ps infisical-db` says
   healthy.
5. Restore the dump into it, as the module's restore does:

   ```sh
   docker compose exec -T infisical-db pg_restore -U infisical -d infisical --no-owner < infisical-<stamp>.dump
   ```

   For errors, `glitchtip-db pg_restore -U glitchtip -d glitchtip --no-owner`; for oncall,
   `goalert-db pg_restore -U goalert -d goalert --no-owner < goalert.dump`. Watch for errors;
   `--no-owner` makes the module's user own everything, as before.
6. `docker compose up -d`, then check the application as its runbook does after a restore:
   [infisical](infisical.md#restore) (pull one folder), [glitchtip](glitchtip.md#restore)
   (the issues are there), oncall (the alert history is in GoAlert, the bridge reports
   `ayeops_oncall_setup_ok 1`). A later `aye deploy` of the same release has nothing left to
   recreate for the module.
7. A host with an off-site copy of the dump and a [restore drill](../modules.md#restore-drill)
   on it: raise `restore_drill.version` to the new major in the same change, since a dump
   never restores into an older one.
8. Once the application has run on the new major for a while (a backup cycle at least), delete
   the old cluster:
   `docker compose run --rm --no-deps --entrypoint rm infisical-db -rf /var/lib/postgresql/18`.

**Going back** before step 8: stop the stack, move the old cluster back with
`mv /var/lib/postgresql/18/before-upgrade /var/lib/postgresql/18/docker` as in step 3, then put
the previous release's files in place and `docker compose up -d`. The old image finds its own
cluster and starts; whatever was written on the new major after the upgrade is lost, unless
you dump it and restore it there.

**oncall without the dump.** The bridge writes the whole GoAlert setup from the manifest at
every start (person, contact methods, policy, service, keys), so GoAlert also comes back on an
empty database: skip steps 2 and 5. Lost are the alert history and the email verification,
which the person repeats.

## PostgreSQL 19

From the [release notes](https://www.postgresql.org/docs/19/release-19.html), what the modules
need when they move to 19:

- `max_locks_per_transaction` counts differently: the lock table is sized so that a setting
  must be doubled to give the capacity it gave before. `glitchtip-db` runs with
  `max_locks_per_transaction=512`, as GlitchTip asks, so it becomes `1024` in the change that
  moves it to 19. The other two keep the default, which 19 raises from 64 to 128 itself.
- Dumps made by a `pg_dump` older than 19 with `standard_conforming_strings` off do not load
  properly into 19 (step 2 above).

The [restore drill](../modules.md#restore-drill) already offers `version: 19`; a drill of
dumps from an 18 database stays on 18 until the database moves.
