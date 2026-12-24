# Off-site copy stale

For 26 hours no run of the agent has left every dump due in the off-site repository. The time is
shorter when a service whose [`data`](../manifest.md#data) copies its dump off-site has a short
`rpo` (`ayeops_offsite_max_age_seconds` holds the threshold). Or no `ayeops_offsite_last_success_timestamp_seconds` reaches the metrics store
at all. The local dumps may be fine; what is missing is the copy in
another place. Setup and commands: [offsite](offsite.md).

## What to do

1. `docker compose ps offsite offsite-restic` on the host with the dumps: both up?
2. `docker compose logs --tail 50 offsite`. The agent names the cause of every failed run:
   - `the repository does not exist yet: run restic init`: the first run was skipped, see
     [first run](offsite.md#first-run), step 4.
   - `wrong AYE_OFFSITE_RESTIC_PASSWORD`: the `.env` does not hold the password the repository
     was created with. Take it from the password manager; never `restic init` a second time
     over a repository that has data.
   - `restic snapshots failed (1): ... connection refused` or a timeout: the objectstore or the
     private network is down, see [objectstore-down](objectstore-down.md). From the agent host,
     `curl -s -o /dev/null -w '%{http_code}' http://<objectstore address>:3900/` must answer.
   - `no settled file matches <source>`: the local dump did not run, wrote elsewhere or wrote a
     directory, or every match was skipped (the line before says why). Check the host's own backup
     job first.
   - `skipped <file>: <n> bytes, less than <n>`: the newest dump is empty or smaller than the job's
     `min_bytes`, the file of a failed run; the agent took the newest good one instead. Repair the
     job ([backup-failed](backup-failed.md)) and run it again.
   - `skipped <file>: it does not start with the pg_dump custom-format header PGDMP`: the dump is
     broken, or it is no `pg_dump --format=custom` file at all (a `.sql.gz`, a tar). For those set
     `verify: none` on the source and deploy.
   - `no dump newer than <time> matches <source>, the newest settled one is ...`: tonight's dump
     is missing, late or still being written, and the one named is already off-site or older than
     its schedule allows. Check the job of that dump ([backup-failed](backup-failed.md),
     [backup-missing](backup-missing.md)); the agent looks again every `retry_minutes` and the
     other dumps are copied meanwhile. When the dump finishes after the slot every night, move
     `schedule` later. A dump that is made less than daily needs its job, with its schedule, in
     `backups` and as a key of `source` ([sources](../modules.md#sources)).
   - `restic backup failed` with `Quota exceeded` or `403`: the bucket is full, see
     [objectstore-quota](objectstore-quota.md).
   - `changed while it was backed up`: the dump was still being written; raise
     `settle_minutes` or move `schedule` later.
3. No log line for a day: the agent sleeps between slots and runs one pass a minute.
   `cat <textfile dir>/ayeops_offsite.prom` shows `last_attempt_timestamp_seconds`; a fresh file
   with a stale metric in Grafana means node-exporter does not read that directory
   (`textfile_dir` of the node module).
4. To retry now instead of after `retry_minutes`:
   `docker compose exec offsite rm /state/state.json`; the next pass, within a minute, copies.
5. How old is what a restore would bring back? `ayeops_offsite_file_timestamp_seconds` in the
   same file is the modification time of the copied dump of every job.

The alert clears once every dump due is copied and node-exporter has scraped the textfile.
