# Secrets manager (Infisical)

Operating the [secrets](../modules.md#secrets) module: first run, moving `.env` files in,
deploys, Google sign-in, restore and upgrades. Alerts that lead here: `target-down` and
`probe-failing` on `infisical`; the dump reports as the backup job `secrets`, see
[backup-failed](backup-failed.md#built-in-dumps) and [backup-missing](backup-missing.md).

## First run

1. Generate the four variables into the host's `.env` next to `compose.yaml` and keep a copy of
   `AYE_SECRETS_ENCRYPTION_KEY` outside the host:

   ```sh
   echo "AYE_SECRETS_ENCRYPTION_KEY=$(openssl rand -hex 16)" >> .env
   echo "AYE_SECRETS_AUTH_SECRET=$(openssl rand -base64 32)" >> .env
   echo "AYE_SECRETS_DB_PASSWORD=$(openssl rand -hex 24)" >> .env
   echo "AYE_SECRETS_CACHE_PASSWORD=$(openssl rand -hex 24)" >> .env
   chmod 600 .env
   ```

   Or let AyeOps write them, with every other generated secret of the host:
   `aye secrets gen --manifest <file> --host <host> --env-file .env`. Do either once, before the
   first start: when `infisical-db` already has data and the keys are lost, put the copy back, a
   new key never opens the old database. The other secrets in that file are live from the first
   start, and the folder does not have them: do step 8 before any `gen` without `--env-file` and
   before any `pull`.

   These four stay in the host's `.env`: the secrets manager cannot hold the keys that open it.
   `aye secrets gen`, `push` and `run` leave them out of the folder and of the child process, and
   `aye secrets pull` keeps the ones the old `.env` has.
2. `aye dns <manifest> --apply` for the `secrets` record, render, copy, `docker compose up -d`.
   The first start runs the migrations; `docker compose ps infisical` turns healthy after one
   to three minutes.
3. Open the `url` (`https://secrets.<domain>`) at once: the first visitor creates the instance
   admin. Then *Server Admin*, *General*: turn off sign-ups, so nobody else can register.
4. Create the organization, then **one project per host** (`central`, `edge`, ...) with the
   environments that host deploys (`prod`). Folders per stack of the host: `/web`, `/bot`,
   `/shared`. A folder can import another of the same project (`/shared` into `/web`); the
   importing folder's own keys win on pull. A value two hosts need is stored in both projects.
   Keys that only operators use (a DNS token for `aye dns`) go into a project of their own.
5. One machine identity per host: *Organization*, *Access Control*, *Identities*, *Create*,
   role *No Access*, then *Create client secret* under *Universal Auth*. Add the identity to the
   project of its host, and to no other, under *Access Control* with the role *Viewer*. Use a
   separate identity with the role *Member* for `push` and `gen`, and do not leave it on the host.

   The project is the boundary, see [what separates the hosts](#what-separates-the-hosts):
   *Viewer* reads every environment and folder of its project.
6. On the host, the identity file, mode 600:

   ```sh
   install -d -m 700 ~/.config/ayeops
   umask 077
   cat > ~/.config/ayeops/identity.env <<'END'
   AYE_SECRETS_URL=https://secrets.ops.acme.example
   AYE_SECRETS_CLIENT_ID=...
   AYE_SECRETS_CLIENT_SECRET=...
   AYE_SECRETS_PROJECT_ID=...
   AYE_SECRETS_ENVIRONMENT=prod
   END
   ```

   The project id is under *Project settings*; it is the project of this host.
7. Check the boundary from the host, with the project id of another host:

   ```sh
   aye secrets pull --identity ~/.config/ayeops/identity.env --project <other project id> -o /tmp/foreign.env
   ```

   It must fail with `HTTP 403: You are not a member of this project` and leave no
   `/tmp/foreign.env`. If it writes one, delete the file and take the identity out of that
   project. Any other failure proves nothing. `HTTP 404: Project with ... not found` is a wrong
   project id. `HTTP 404: Folder with path ... was not found` means that the identity **is** a
   member and the other project only lacks this environment or folder: take the identity out of
   it. Repeat the check until it answers 403.
8. The `.env` of the host that runs Infisical has values already, so `push` it into the project
   of that host before the first `gen --manifest` or `pull`: `gen` then adds only what the folder
   lacks. The four keys of step 1 stay behind. Without the `push`, `gen` stores a second set of
   values and `pull` replaces the live ones with it, database passwords and the encryption key of
   [oncall](../modules.md#oncall) among them, see
   [below](#a-pull-replaced-live-values).

## What separates the hosts

The module runs Infisical without a licence, and `v0.167.23` then refuses these:

| Refused without a licence | What it means here |
|---|---|
| custom roles | only the built-in *Admin*, *Member*, *Viewer* and *No Access*; none is limited to a folder or an environment |
| folder-level access | no grant on one folder |
| trusted IPs of Universal Auth | a client id and secret work from any address that reaches the `url`; keep `~/.config/ayeops/identity.env` mode 600 and delete the client secret of a host you retire |
| imports from another project | a shared value is stored once per project |
| the audit log | nobody can look up who read a secret; after a leak rotate everything in the project |

Additional privileges are no way around it: Infisical refuses them in any project created on this
release and keeps them only in projects that are older. What remains is membership: an identity
reads the projects it belongs to and no other, and the number of projects is not limited. So a
host that leaks gives away everything in its own project, and nothing of the other hosts.

**Hosts that share a project** can read each other's secrets. To separate them, for each host:
create its project, `aye secrets push` its `.env` there with a *Member* identity, add the host's
identity to it as *Viewer*, change `AYE_SECRETS_PROJECT_ID` in the host's identity file, run the
check of step 7 and only then remove the identity from the shared project. Treat a host that was
compromised before that as having read the whole shared project, and rotate all of it.

## Moving an existing .env in

```sh
aye secrets push --identity ~/.config/ayeops/push.env --path /web /srv/web/.env
aye secrets pull --identity ~/.config/ayeops/identity.env --path /web -o /tmp/web.env
diff <(sort /srv/web/.env | grep -v '^#' | grep .) <(sort /tmp/web.env); rm /tmp/web.env
```

`push` adds only keys the folder lacks and prints their names, never values. The diff shows
quoting differences only; a key missing on the right means it did not arrive. Delete the
push identity's client secret afterwards.

## Deploying from it

Fetch the `.env` right before compose reads it, and stop the deploy when the fetch fails, so a
stack never starts on stale or empty secrets:

```sh
aye secrets pull --identity ~/.config/ayeops/identity.env --path /web -o .env || exit 1
docker compose up -d
```

To rotate a secret, change it in the UI and redeploy; pushing a file never overwrites a value.

On the host that runs Infisical `pull` keeps the four keys of the [first run](#first-run) that
the old `.env` holds. When the folder holds another value of one, `pull` writes nothing, exits 1
and names the key: delete it from the folder, and check that the `.env` still has the value that
Infisical runs with. An older `aye secrets gen --manifest` stored such values; when a `pull`
already replaced the live ones, put the encryption key back into `.env` from the copy outside the
host, and give the database the password that `.env` now has with
`ALTER USER infisical PASSWORD '...'` inside `infisical-db`.

When the folder holds one of the four and the old `.env` does not, or there is no old `.env`,
`pull` writes the folder's value and warns `<KEY> taken from <folder>`. That value may be a stray
one of an older `gen --manifest`: before `docker compose up -d` compare it with the copy outside
the host or the `.env` you moved away, correct `.env`, then delete the key from the folder.

### A pull replaced live values

`pull` names the keys whose value it `changed` or `dropped`, and keeps the old file as
`.env.previous`, mode 600. After a rotation that is expected. When the old values are the live
ones, as after `gen --env-file`, `gen --manifest` and `pull` without a `push` in between, do not
run `docker compose up -d`, and copy `.env.previous` aside first, since the next pull that changes
a value replaces it. Then, with the *Member* identity:

1. For each key named as `changed`, `aye secrets set <KEY> --replace` with the value from the
   copy: `push` never overwrites a value in the folder.
2. `aye secrets push <copy>` for the keys named as `dropped`.
3. `aye secrets pull` again, `diff` the new `.env` with the copy, and delete the copy and
   `.env.previous`.

## Google sign-in

Once the admin exists, people can sign in with Google instead of a password:

1. In the Google Cloud console, the OAuth client of type *Web application* needs the redirect
   URI `<url>/api/v1/sso/google`, e.g. `https://secrets.ops.acme.example/api/v1/sso/google`.
2. Set `google_login: true` in the module settings and add `AYE_SECRETS_GOOGLE_CLIENT_ID` and
   `AYE_SECRETS_GOOGLE_CLIENT_SECRET` to the host's folder, or to its `.env` when it is not
   pulled; render and `docker compose up -d`.
3. The login page shows *Continue with Google*. An existing user signs in with the Google
   account of the same email; with sign-ups off, nobody new gets in that way either. Keep the
   admin password as the fallback for when Google is unreachable.

## Infisical down

1. `docker compose ps`: `infisical-db` and `infisical-cache` must be healthy first, `infisical`
   waits for both.
2. `docker compose logs --tail 100 infisical`: a migration error after an upgrade, a wrong
   `AYE_SECRETS_DB_PASSWORD`, or an `ENCRYPTION_KEY` that differs from the one the database was
   created with. The last one is never fixed by a new key: restore the old key.
3. Out of memory shows as `OOMKilled` in `docker inspect infisical`; raise
   `resources.infisical.memory`.

Running stacks are unaffected while it is down; only deploys that pull stop.

## Restore

The dump holds ciphertext; it needs the `AYE_SECRETS_ENCRYPTION_KEY` it was taken with.

```sh
docker compose stop infisical infisical-backup
docker compose exec infisical-db dropdb -U infisical infisical
docker compose exec infisical-db createdb -U infisical infisical
docker compose exec -T infisical-db pg_restore -U infisical -d infisical --no-owner < infisical-<stamp>.dump
docker compose start infisical infisical-backup
```

Copy the dump out of the `secrets-backups` volume first, e.g.
`docker compose cp infisical-backup:/backups/infisical-<stamp>.dump .`. Sign in and pull one
folder to check the values decrypt.

## Upgrades

Bump the image in `src/ayeops/modules/secrets/compose.yaml.j2`, take a dump first
([backup-failed](backup-failed.md#built-in-dumps), step 3), then `docker compose up -d
infisical`. Migrations run on start and go only forward: going back means the dump from before
the upgrade.

From `v0.167.17` on Infisical also answers MCP clients at `<url>/api/mcp`: a person who signs in
there lets an AI agent work with their own rights. It is on for every organization; when nobody
is meant to use it, an organization admin turns off *Allow MCP Clients* in *Organization
Settings*, *General* (`v0.167.18` and later). From `v0.167.18` on a rotation of the encryption
key in the server console makes a longer key that older versions cannot start with, so do not
rotate it while you may still go back.

A new PostgreSQL major for `infisical-db` is not a bump of the image but a
[major upgrade](postgres-major-upgrade.md).
