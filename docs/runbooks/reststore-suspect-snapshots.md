# Off-site snapshots on the store look forged

`reststore-suspect-snapshots`: since the last pass of `reststore-admin` the client in the `repo`
label added snapshots that a daily copy does not explain: dated before the newest one the store
had seen, more than an hour in the future, or more than one per day and two spare. This is how
someone who took over the client makes a retention policy drop the real copies. The store has
removed nothing from that repository and will not until every listed snapshot is removed or
accepted, however much time passes;
`reststore-maintenance` fires with it. Setup and commands:
[append-only off-site copies](offsite-append-only.md).

Harmless causes: the clock of the client jumped, someone ran several copies by hand, the copy
failed and was repeated all day, or `restic copy` brought an old history.

## What to do

The commands run on the store host in its rendered directory, with `edge` as the client.

1. List the snapshots and the ids in question:

   ```sh
   docker compose exec reststore-admin cat /state/suspect-edge
   docker compose exec reststore-admin sh -c \
     'RESTIC_PASSWORD="$AYE_RESTSTORE_EDGE_RESTIC_PASSWORD" /opt/restic/restic -r /data/edge snapshots'
   ```

2. Look at the client before anything else: logins, the log of its `offsite` service, its clock
   (`timedatectl`). A snapshot its log does not mention was not made by the agent.
3. **Not explained:** treat the client as taken over. Take it off the network, and stop its access
   to the store: change `AYE_RESTSTORE_EDGE_PASSWORD` in the `.env` of the store host and
   recreate `rest-server`. The real copies are still there; restore from one made before the
   intrusion.
4. **Forged or wrongly dated:** remove those snapshots by id on the store. Always do this with one
   in the future: accepted, it would make every later copy look old.

   ```sh
   docker compose exec reststore-admin sh -c \
     'RESTIC_PASSWORD="$AYE_RESTSTORE_EDGE_RESTIC_PASSWORD" /opt/restic/restic -r /data/edge forget <id> <id>'
   ```

   When there were too many new snapshots, the list holds all of them, the real ones too: accept
   the rest with step 5.

5. **Explained and wanted:** accept exactly the ids you reviewed. Copy the list first, since the
   next pass may add to it, and append it to the ids accepted before:

   ```sh
   docker compose exec reststore-admin cp /state/suspect-edge /state/review-edge
   docker compose exec reststore-admin cat /state/review-edge
   docker compose exec reststore-admin sh -c \
     'cat /state/review-edge >> /state/accepted-edge && rm /state/review-edge'
   ```

   The policy then treats them like any other snapshot, and may drop a copy of the same day or
   week in favour of an accepted one.

The admin tries again an hour after a refusal. The alert clears after the next pass that finds
every listed snapshot removed or accepted and no new one to question.
