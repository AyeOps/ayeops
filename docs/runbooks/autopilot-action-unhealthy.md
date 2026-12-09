# Autopilot action did not make the service healthy

In [act mode](../autopilot.md#level-2-first-slice-restart-a-container) the autopilot ran an
action in the last hour, and either the action failed (`result="failed"`: the executor refused
it, could not be reached, or Docker returned an error) or the service was still not healthy at
the end of the health window (`result="unhealthy"`). The autopilot stops after one action: it
tries no second hypothesis and runs nothing more for this alert, so the incident is a person's
now. The original critical alert keeps paging as before.

## What to do

1. Read what the autopilot did, in the journal of the agent on the host of Grafana:

   ```sh
   docker compose exec autopilot sh -c 'grep "\"kind\":\"action\"" /tmp/journal.jsonl | tail -n 5'
   ```

   The line with `"status":"done"` or `"status":"failed"` has the `service`, the `compose_service`
   and `project` it restarted, `confirmed_by`, `before` and `after` (the status, exit code, error
   and health of each container as the reconciler saw them), `healthy_after_seconds` or `null`,
   and for a failure the `reason`. The evidence of the run is in `/tmp/dossiers/<run>.json`; the
   restart kept the container, so `docker logs <container>` still holds the lines from before it.
2. `failed` with `executor unreachable` or `executor refused: ...`: see
   [autopilot-executor-failing](autopilot-executor-failing.md).
3. `failed` with `restart-failed`: Docker refused the restart; the reconciler's log line of the
   action (`docker compose logs --tail 50 reconciler`, `"event": "action"`) has the error.
4. `unhealthy`: a restart was not the fix. Read the hypotheses of the run
   (`docker compose exec autopilot python -I /app/autopilot.py runs 5`), work the incident as
   usual, and record what fixed it, so the hit rate counts a miss and not a hit:

   ```sh
   docker compose exec autopilot python -I /app/autopilot.py outcome <run> 0 --cause <class> [what was done]
   ```

5. If the autopilot should not act again until you know more, pause it; this needs no deploy and
   survives restarts of the agent:

   ```sh
   docker compose exec autopilot python -I /app/autopilot.py pause "<why>"
   docker compose exec autopilot python -I /app/autopilot.py resume
   ```

The alert clears an hour after the action. A restart cannot be undone and needs none: the
container runs the same image and configuration as before it.
