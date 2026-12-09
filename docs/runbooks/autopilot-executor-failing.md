# Autopilot executor refused or unreachable

In [act mode](../autopilot.md#level-2-first-slice-restart-a-container) the autopilot sends each
action it decided on to the executor inside the [reconciler](../modules.md#reconciler) of the
same host, over the Unix socket `/executor/executor.sock` in the `autopilot-executor` volume. In
the last hour that request could not be delivered (`reason="unreachable"`), or the executor
refused it (`reason="refused"`). Nothing ran either way; the original alert keeps paging.

## What to do

1. The autopilot's journal has the reason:

   ```sh
   docker compose exec autopilot sh -c 'grep "\"status\":\"failed\"" /tmp/journal.jsonl | tail -n 3'
   ```

2. `executor unreachable: ...`: the reconciler is not listening.
   - `docker compose ps reconciler`: is it running and healthy?
   - `docker compose logs --tail 50 reconciler | grep executor`: at start it logs
     `executor-start` with the socket, the actions and the targets; `executor-error` says why the
     socket could not be opened, or that `AYE_AUTOPILOT_EXECUTOR_SECRET` is missing or shorter
     than 32 characters (`aye secrets` generates one). Without `executor-start` the reconciler did not get
     `AYE_RECONCILER_ACTIONS`: render and deploy again (`aye render`, `aye deploy`).
   - The reconciler with `dry_run: true` refuses act mode in `aye check`; a hand-edited compose
     file may still have it.
3. `executor refused: <reason>`: the reconciler checked the request and said no. Its own log
   line is `"event": "action-refused"` with the same reason:

   | Reason | Means |
   |---|---|
   | `bad-signature` | the request was not signed with `AYE_AUTOPILOT_EXECUTOR_SECRET`: the two containers hold different values. Both read it from the same `.env`; recreate both after changing it |
   | `stale` | the request was more than 60 seconds old when it arrived: the clocks of the containers differ (they share the host's clock, so this points at a very slow host) |
   | `replay` | the same request id arrived twice; the second one was refused. Expected only when something replays requests on the socket |
   | `unknown-action` | the action is not in the executor's own allowlist. Render and deploy again, so both containers carry the same settings |
   | `undeclared`, `not-a-target` | the compose project or service is not one the render declares for this host, or not a target of the autopilot. Render and deploy again |
   | `rate-limit-hour`, `rate-limit-day` | the executor already ran `actions_per_hour` or `actions_per_day` actions on that service; the autopilot counts the same, so this means its own count was lost (a new volume) |
   | `bad-request` | not a well-formed request: something else than the autopilot writes to the socket |
   | `no-container` | the service has no container to restart; the reconciler's own pass starts exited ones, and `aye deploy` creates missing ones |
   | `restart-failed` | Docker refused the restart of at least one container; the `errors` of the journal line say why |

4. A request that someone else sent (`bad-signature`, `bad-request`, `replay`) is a reason to
   look at who can mount the `autopilot-executor` volume on this host.

The alert clears an hour after the last failure.
