---
icon: arrow-up
order: 875
---

# upgrading to v3

Coming from Spiderweb 2.8.1 or earlier? Follow this to make sure that we get you
upgraded as smoothly as possible!

## before you switch versions

> [!warning] Make sure you back up your data!
> Prior to 3.0, spiderweb used your app directory to keep its database in. Now
> it's a relative path based on where you started the server from; if you start
> the server after the upgrade and it looks like all your data's gone, make sure
> it's pointing at the right db first!

`SpiderwebRouter` now accepts a parameter called `base_dir` that is used as the
working directory for managed folders and files. This can be used to override
the relative path behavior.

Use absolute paths to keep using files in their current locations. If everything
belongs under your app's directory, set `base_dir=Path(__file__).resolve().parent`
(import `Path` from `pathlib`). SQLAlchemy engines and database URLs are still
handled like they were, and a URL like `sqlite:///local.db` is still relative to
the working directory. See [application paths](quickstart.md#application-paths)
for an example.

Pin `spiderweb-framework==3.0.0` in a test environment first, keeping any extras
you already use. Run `web version` to make sure you're using the right install.
For the commands below, [point `web` at your app](management.md#pointing-the-cli-at-your-app) and double-check its
database setting each time you switch databases.

## pick your database path

Creating a router no longer creates tables, and starting the server doesn't run
migrations. For a **disposable development or test database without migrations**,
run `web initdb` or call `app.create_tables()` explicitly in test setup. Neither
is a substitute for migrations. If your app doesn't use the database at all, you
can skip the setup.

For an existing database you want to keep, first rehearse on a restored copy
using the same database backend. The only new built-in table is
`spiderweb_cache_entries`, with an index on `expires_at`. The built-in user,
permission (including user assignments), and session schemas are unchanged from
2.8.1. View caching is [opt-in](caching.md), but you'll still see a migration for it.
The steps below were tested on SQLite using a populated database created by the
published 2.8.1 package. Rehearse them on your own backend before deploying.

### already using Alembic?

Keep your migration files and revision history. Confirm that the copied database
matches its recorded revision and bring it up to your app's existing head if
needed. With 3.0 installed and all your managed models imported, generate the new
revision against that copy:

```shell
web makemigrations -m "add Spiderweb 3 cache table"
```

Check that the new revision follows your existing head. If nothing else in your
app's schema changed, it should only add the cache table and its index. If Alembic
sees other differences, check for missing model imports, separate model bases, or
tables owned by another app before proceeding. See [makemigrations](management.md#makemigrations) for how
to configure those. Review the upgrade _and_ downgrade, test with `web migrate`
on the copy, and ship the reviewed revision with your app. Don't start fresh with
a new database or run `web initdb` on this database.

### existing databases without migration history

Make two revisions: one that can recreate the **existing 2.8.1 schema**, and one
that brings it up to 3.0. The first revision is your baseline -- the idea is to
record what you already have, not to recreate your tables on top of your data.

1. **Build the baseline.** With 3.0 installed, point `db` at a separate, empty 
  scratch database on the same backend. Run `web makemigrations -m "2.8.1 baseline"`.
  Edit the generated revision to match the schema in your 2.8.1 database: remove
  the creation of `spiderweb_cache_entries` and its index from `upgrade()`, and
  remove their drop operations from `downgrade()`. Keep only the tables and
  definitions that were actually present and that your app manages, including
  your own models. If the generated revision is a poor match, start with
  `web makemigrations --empty -m "2.8.1 baseline"` instead and write the operations
  to match the old schema. Don't use the 2.8.1 CLI to autogenerate from an empty
  database: importing the app there can create tables before Alembic looks.
2. **Verify the baseline.** Run `web migrate <baseline-id>` on the scratch
  database, replacing `<baseline-id>` with the revision ID in the generated file.
  Compare its managed tables, columns, types, constraints, and indexes with those 
  in the populated 2.8.1 database. If they don't match, fix the baseline and try
  again on a fresh scratch database. Don't deploy something that isn't right.
3. **Generate the 3.0 revision.** While the scratch database is still at the
  baseline, run `web makemigrations -m "add Spiderweb 3 cache table"`. Review the
  revision, then run `web migrate` on scratch. For an otherwise unchanged app,
  this revision should only create the new table and its index. Keep both revision
  files.
4. **Rehearse on the populated copy.** Point `db` at the restored copy of your
  2.8.1 database. Once you've confirmed it matches the baseline, record that exact
  revision and then apply the actual upgrade:

   ```shell
   web migrate <baseline-id> --fake
   web migrate
   ```

   `--fake` records migration history without applying schema changes. Don't fake
    `head`: that would say the new table already exists without creating it.
    Confirm the copy is at the new revision, the cache table and index exist,
    and your application rows, users, permissions, and sessions are still there.
    Try replaying both revisions on another empty database, too.

> [!WARNING]
> If the database already has Alembic history, use that history. An empty or
> unexpected `alembic_version` table doesn't confirm that everything is working
> properly; investigate before applying anything.

### deploy and keep a way back

Stop the old workers and other writers, take a fresh backup, then run the
reviewed steps on the real database before starting the 3.0 workers. For an
unmanaged database, that means applying the verified baseline once and then
running the real migration. For a managed database, just apply the pending
revisions. Run `web check`, then try your app with real routes, a login, a form
submission, and an upload if you use them. `web check` alone doesn't verify the
schema or data.

To undo just the cache migration, stop the workers and run `web migrate -1`
with 3.0 still installed, but only if the cache revision is the current revision.
This removes the cache table and its contents, leaving your existing tables and
rows in place. Never roll back the baseline on a populated database: its
`downgrade()` drops the tables you adopted. Keep the pre-upgrade backup until
verification is complete.

## check your views and templates

### let Jinja escape text

Both file and string templates now escape values by default. If you were escaping
text yourself, check for double escaping. If a value really is trusted HTML, mark
just that value with `markupsafe.Markup` or use `|safe` where it belongs. Don't
use either on untrusted input. The built-in `{{ csrf_token }}` already renders
as a hidden input, so that one doesn't need a filter.

## check hosts, forms, and sessions

- **Host rules:** Replace old prefix or regex-like string rules with exact hosts,
  a leading `*.` for subdomains, or a compiled regex that matches the whole host
  and any port. List the base hostname separately if you want it as well as its
  subdomains. `allowed_hosts=[]` now rejects everything; even `"*"` requires a 
  valid `Host` header. Make sure proxies and health checks send the real `Host`,
  not just `X-Forwarded-Host`. See [allowed hosts](quickstart.md#allowed-hosts).
- **CSRF:** If you use CSRF middleware, every method except `GET`, `HEAD`, `OPTIONS`,
  and `TRACE` needs a session-bound token, even from a trusted origin. Keep the
  session cookie and send `X-CSRF-Token`, or include `csrf_token` in a `POST` form.
  Use complete HTTP(S) origins in `csrf_trusted_origins`, with any non-default port
  and no path. A supplied `Origin` has to match the request's own origin or a
  trusted origin. On HTTPS, a request without `Origin` needs a matching HTTPS
  `Referer`. CORS is separate: if cross-origin browser code sends `X-CSRF-Token`,
  include `x-csrf-token` in `cors_allow_headers`, and add `X-CSRF-Token` to
  `cors_expose_headers` if the code reads it from a response. See [CSRF](middleware/csrf.md) and
  [CORS](middleware/cors.md).
- **Proxies and cookies:** Spiderweb uses the scheme and client address reported
  by your server, not raw forwarding headers. Configure the server to accept
  forwarding information only from trusted proxies. Sessions are tied to the
  client address, so some users may need to sign in again after an upgrade. HTTPS
  requests now get `Secure` session cookies automatically. If your proxy ends TLS
  and your app server still sees HTTP, set `session_cookie_secure=True` for an
  HTTPS-only deployment. That setting doesn't fix the scheme for CSRF.
- **Keys and accounts:** Keep your existing valid `secret_key`, or set a
  [persistent `SPIDERWEB_SECRET_KEY`](middleware/csrf.md#sharing-a-key-across-workers) and use the same key and session
  database across workers. An empty key is now an error; changing keys means
  users need to reload open forms. Inactive users can no longer sign in or resume
  authenticated sessions, and logging in or out revokes the old session key.

## a few more things to test if you use them

- **Uploads and debug file serving:** Make sure you're using the path returned
  by `MediaFile.save()` rather than guessing from the original filename. The rules 
  for what is rejected have been expanded as well: unsafe names rules have been
  hardened, debug media URLs look in `media_dir` and not the static directories, 
  and additional hardening has been applied to malicious requests for files 
  outside the configured roots. See [uploads](file_uploads.md) and [static files](static_files.md).
- **HTTP clients:** `HEAD`, `1xx`, `204`, and `304` responses no longer send
  bodies. `HEAD` still needs to be enabled on the route. ASGI now reads bodies 
  without `Content-Length`; if you send that header, it must match the actual 
  byte count. Check clients that send malformed lengths or expect a body from a
  bodyless response. See [request body limits](asgi.md#request-body-size-limit).
- **Custom middleware:** WSGI response hooks no longer run twice when request
  middleware returns a response early. Response hooks can still run for middleware 
  whose request hook was skipped, so don't assume request-hook state exists. Put
  `CorsMiddleware` ahead of `SessionMiddleware` so browser preflights can finish
  without starting a session.
- **Management scripts:** Use full option names such as `--app`, and remove flags 
  that aren't listed by `web migrate --help` or `web makemigrations --help`. The
  migration commands now reject unknown options instead of ignoring them.
