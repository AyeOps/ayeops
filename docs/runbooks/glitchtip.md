# Error tracker (GlitchTip)

Operating the [errors](../modules.md#errors) module: first run, the DSN for services, restore
and upgrades. Alerts that lead here: `target-down` and `container-restarting` on `glitchtip`,
`container-restarting` on its database and cache; the dump reports as the backup job `errors`, see
[backup-failed](backup-failed.md#built-in-dumps) and [backup-missing](backup-missing.md).

## First run

1. Generate the three variables into the host's `.env` next to `compose.yaml`:

   ```sh
   echo "AYE_ERRORS_SECRET_KEY=$(openssl rand -hex 32)" >> .env
   echo "AYE_ERRORS_DB_PASSWORD=$(openssl rand -hex 24)" >> .env
   echo "AYE_ERRORS_CACHE_PASSWORD=$(openssl rand -hex 24)" >> .env
   chmod 600 .env
   ```

2. Route `errors: glitchtip:8000` in ingress, `aye dns <manifest> --apply` for the record if
   the domain has no wildcard, render, copy, `docker compose up -d`. The first start runs the
   migrations before the server listens; `docker compose ps glitchtip` turns healthy after that.
   The background tasks run in the same process, so there is no worker container to wait for.
3. Create the owner account from the host, so nobody can take it through the web form first:

   ```sh
   docker compose exec -e DJANGO_SUPERUSER_EMAIL=you@example.com \
     -e DJANGO_SUPERUSER_PASSWORD="$(openssl rand -base64 24)" \
     glitchtip python manage.py createsuperuser --noinput
   ```

   Keep the password in the secrets manager. Sign-ups are off, so this stays the only account
   until you invite people from the UI.
4. Sign in at the `url`, create the organization and one project per product.

## DSN for services

The DSN in the project settings points at the `url`, which is behind the browser sign-in, and an
SDK cannot pass that. Services use the same key with the private address and the exposed port:

```text
http://<public key>@<public_bind>:8095/<project id>
```

for example `http://0123…cdef@10.8.0.1:8095/1`. The public key is the part before `@` in the
project's DSN, the project id the number after the last `/`. Treat the DSN as a secret: anyone
on the private network who has it can send events.

Check from a service host:

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://<public_bind>:8095/_health/
```

`200` means the port answers; an SDK event shows as an issue within seconds.

## Restore

1. `docker compose stop glitchtip`.
2. Copy the dump out of the `errors-backups` volume, or take one from the off-site copy.
3. `docker compose exec -T glitchtip-db pg_restore --clean --if-exists -U glitchtip -d glitchtip < glitchtip-<stamp>.dump`
4. `docker compose up -d`: `glitchtip` runs the migrations of its version over the restored
   schema before it serves.

## Upgrades

Bump the pinned image in the module and render. `glitchtip` migrates on start; read the
GlitchTip changelog for a major version first and take a fresh dump
(`docker compose exec -e AYE_BACKUP_ONCE=1 -e AYE_BACKUP_HOUR=0 glitchtip-backup sh /backup.sh`
after deleting today's file). A new PostgreSQL major for `glitchtip-db` is not a bump of the
image but a [major upgrade](postgres-major-upgrade.md).

### From 6.2.6 to 7.0.0

GlitchTip supports this step directly (an install older than 6.0.9 goes to 6.2.6 first). What
changes and what to do:

1. Take the fresh dump above.
2. Deploy with `aye deploy`, or by hand with `docker compose up -d --remove-orphans`. The
   render has no `glitchtip-worker` any more; `--remove-orphans` removes its container. A plain
   `docker compose up -d` leaves the 6.2.6 worker running against the 7.0 schema: remove it
   with `docker compose rm -sf glitchtip-worker`.
3. `glitchtip` migrates and turns healthy, then serves and runs the background tasks. Tasks
   that waited in Valkey carry over (the same queue keys in both versions, and the cache
   container is not recreated). The tasks the old worker held when it stopped are not: a few
   events or an alert mail at most.
4. Organizations whose slug is all digits are renamed to the first free `<slug>-N`
   (`2024` becomes `2024-1`), and nothing redirects from the old slug: fix bookmarks, links and
   the `sentry-cli` or CI settings that name it. DSNs name the project id, not the slug, so
   SDKs keep sending.
5. API tokens whose scopes go beyond the role of their owner stop working; mint them again
   from an account with the role. Some actions (deleting an organization, changing projects,
   creating client keys) now need the Admin or Owner role.
6. The process reports more memory than before, since GlitchTip 7 no longer restarts it when
   it grows; `container-restarting` with `OOMKilled` true means the 1280 MiB limit is too low
   for the load, raise it in `resources`.

### From 7.0.0 to 7.0.1

No migration, so the pin can go back to 7.0.0 without a restore. What to expect:

1. Ignored issues no longer send alerts, and an alert on one event within a minute, the default,
   no longer misses events.
2. An organization invite link stops working once it is accepted.
3. Source maps of a build with files of the same name in different directories stay paired wrongly
   until that build is uploaded again.
4. A service or proxy that passes the client address to GlitchTip has to send `X-Forwarded-For`
   from a private address; `X-Real-IP` and the headers of a CDN are no longer read. Behind a
   proxy with public addresses, such as Cloudflare, events show the address of that proxy.
5. Mail gives up on an SMTP server after 10 seconds.
   `docker compose exec glitchtip python manage.py send_test_email you@example.com` checks the
   mail settings.
