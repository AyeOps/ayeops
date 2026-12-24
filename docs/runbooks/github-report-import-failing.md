# aye report artifacts not imported

The exporter could not list or import the `aye-report*` artifacts of a repository for 30
minutes, or dropped a part of them, so CI metrics of its GitHub-hosted runners are missing.

## What to do

1. `docker logs github-exporter` shows `artifacts-failed`, `import-failed`,
   `import-unreadable` or `import-limited`. The first two are tried again on every poll.
2. `404` on the artifact list: the token cannot read the repository; it needs `repo` for a
   private one.
3. `import-failed` with a storage error: VictoriaMetrics on the same host is down or full.
4. `import-unreadable`: the archive of that artifact is damaged, encrypted, compressed in another
   way than deflate, over 4 MiB or holds more than 100 files. It is skipped for good and counted
   in `ayeops_github_reports_unreadable_total`; the reports of that run are lost. The alert
   resolves when a report made after it is imported from the repository, or when the artifact is
   older than `lookback_hours`; a restart of the exporter does not clear it. Look at what the workflow run uploaded under that name.
5. `import-limited`: the branches of the repository together added 50 000 new series in this UTC
   day, and the new series past that were dropped (`dropped`) and are lost. Series already
   imported today still go through. The log names the branch and the run: look for a report whose
   label values change with every run, such as a commit or a time, and for branches made in bulk.
   The alert resolves at the next UTC day.
6. `import-refused` is not a failure: the run belongs to another repository, a fork whose pull
   request ran the workflow, and its reports are never imported.
7. Lines that do not look like `aye report` output are counted in
   `ayeops_github_report_lines_rejected_total` and dropped; they do not fail the import.
