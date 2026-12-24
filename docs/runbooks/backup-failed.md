# Backup job failed

The last run of a dump job (label `backup`) exited with an error, or exited 0 without leaving
a fresh, non-empty file at its output. The previous dump is still there; what is at risk is
today's copy, here and off-site. When the output of the job is a file, the one the failed run left
is not taken for a dump: the wrapper moves it to `<backup>.failed` beside the output, and the
[offsite](../modules.md#offsite) agent passes over it, waits for a good one and does not count
yesterday's file as a copy. When the output is a **directory**, nothing is moved: the newest file in
it may be half a dump, and the agent may have copied it already (step 4). Setup:
[backups](../modules.md#backups).

The label names either a job of the manifest (`backups.jobs.<name>`, run by its systemd timer
or by your own cron) or a built-in dump: `secrets` (the `infisical-backup` service), `errors`
(`glitchtip-backup`) or `metrics` (`victoriametrics-backup`), see
[Built-in dumps](#built-in-dumps).

## What to do

1. On the host, `cat /var/lib/ayeops/textfile/ayeops_backup_job_<backup>.prom` (the node
   `textfile_dir`; for a built-in dump on a host without one,
   `docker compose exec node-exporter cat /textfile/ayeops_backup_job_<backup>.prom`):
   `ayeops_backup_last_exit_code` is the exit code of the dump command, `0` with
   `last_size_bytes 0` means it wrote nothing, `0` with a size means the output was not newer
   than the start of the run (the command wrote somewhere else) or smaller than the job's
   `min_bytes`; the wrapper's line in the journal says which.
2. The command's own output: `journalctl -u ayeops-<host>-backup-<backup>.service` for a job
   with a `command` in the manifest, the cron mail or `grep CRON /var/log/syslog` for your own
   cron line. The wrapper adds `backup_run.sh: <backup> failed with exit code <n>`, and
   `backup_run.sh: moved <output> of the failed run to <backup>.failed` when the run left a file.
   The next failure replaces that file, a success leaves it: delete it once you have looked at it.
   When the dump itself was fine and only a later step of the command failed, such as deleting old
   dumps, rename it back.
3. Usual causes: the database refused the login (a changed password), the disk is full
   (`df -h` and the `disk-full` alert), the job ran as a user that cannot write the output
   directory, the dump tool is a major version older than the server. The code of a `command`
   with a pipe is the one of its last failed stage: `141` is a stage whose reader stopped early
   (`| head`), `127` a tool that is missing, `bash` included when `/bin/sh` has no `pipefail`
   ([pipelines](../modules.md#pipelines)).
4. Only for a job whose output is a directory: each failed run may have left half a dump there, or
   nothing at all, as after a refused login, and several runs may have failed in a row. Compare
   every file, not only the newest, with the end of the last good run:
   `ayeops_backup_last_success_timestamp_seconds` in the file of step 1, which a failed run leaves
   as it is. `stat -c '%Y %n' <output>/*` prints the times of the files in the same seconds.
   - A file **newer** than the last success comes from a failed run: delete every such file before
     the next copy takes it, unless its dump was fine (step 2).
   - Of the rest, the newest is the dump of the last good run, unless a failed run has written over
     that one: keep it. An older one may still be the half of an earlier failure.
   - Without that metric no run is known to have succeeded, so no file there is known to be good.

   Then see what went off-site: `last_file` in `docker compose exec offsite cat /state/state.json`,
   or the newest [snapshot](offsite.md). When it is one of the files you deleted, today's copy is
   worthless, and the snapshots before it may hold another of them: until the next daily copy,
   restore from the newest snapshot whose file is not newer than the last success.
5. Run the job once: `systemctl start ayeops-<host>-backup-<backup>.service` for a job with a
   timer, the same line as the cron otherwise. Do not run the cron line by hand while the scheduled
   run is still active: two runs that overlap and write the same file spoil it, and when one of them
   fails, the wrapper sets aside the file the other is still writing or has just written. Give runs
   that can overlap different output names. systemd starts no second run of an active service. The
   wrapper writes the metrics again, and a success clears the alert at the next scrape. When the
   off-site copy of today failed for want of this dump, the agent copies the new one within
   `retry_minutes` plus `settle_minutes`.

The alert clears once a run of the job succeeds. If the job left the manifest, its old file is
ignored: alerts only cover declared jobs. If it fails again by the next scheduled run,
[backup-missing](backup-missing.md) follows after the job's `grace`.

## Built-in dumps

`infisical-backup` and `glitchtip-backup` look for today's dump every 5 minutes and retry a
failed one on the next pass, so one failure right after a restart of the database is normal.

1. `docker compose ps infisical-backup infisical-db` (or `glitchtip-backup glitchtip-db`): both
   up and healthy?
2. `docker compose logs --tail 50 infisical-backup`: the output of `pg_dump` and of the
   wrapper. A wrong `AYE_SECRETS_DB_PASSWORD` (`AYE_ERRORS_DB_PASSWORD`) in `.env`, changed
   after the volume was created, is the usual lasting cause; the password of an existing volume
   changes only with `ALTER USER infisical PASSWORD '...'` inside `infisical-db`.
3. To dump now instead of waiting for the next pass:
   `docker compose exec -e AYE_BACKUP_ONCE=1 -e AYE_BACKUP_HOUR=0 infisical-backup sh /backup.sh`
   writes a dump only when today has none; delete today's file first to force one. Restore:
   [infisical](infisical.md#restore), [glitchtip](glitchtip.md#restore).

## The metrics store

`victoriametrics-backup` archives a snapshot of VictoriaMetrics once a day, see
[backup of the store](../modules.md#backup-of-the-store), and retries a failed run on the next
pass, 5 minutes later.

1. `docker compose logs --tail 50 victoriametrics-backup`: every failure is a `backup:` line.
   - `/snapshot/create answered without a snapshot` or a `wget` error: the store did not take a
     snapshot. `docker compose ps victoriametrics` must be healthy; with `-snapshotAuthKey` set
     by hand the API refuses the call. A store whose disk is full cannot snapshot either.
   - `tar of the snapshot <name> failed`: usually `No space left on device` on `backup_dir`
     (`df -h /var/backups/ayeops/metrics`): an archive needs room for a full copy of the store.
     Lower `backup_keep_days`, or give `backup_dir` a larger disk.
   - `cannot delete the snapshot <name> yet`: the archive may be fine; the snapshot stays until
     a later pass deletes it, or VictoriaMetrics after `-snapshotsMaxAge`. `vm_snapshots` above
     1 for a day means they pile up: `curl -s http://127.0.0.1:8428/snapshot/list` on the host
     and `curl -s 'http://127.0.0.1:8428/snapshot/delete?snapshot=<name>'` for each. With
     `ingest_auth` the port is vmauth, which refuses them: run the same URLs with
     `docker compose exec victoriametrics wget -qO-` instead of `curl -s`.
2. To archive now: `docker compose restart victoriametrics-backup` takes one 2 minutes later
   when today has none; delete today's file in `backup_dir` first to force one.
