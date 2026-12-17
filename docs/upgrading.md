---
icon: arrow-up
order: 875
---

# upgrading to v3

Coming from Spiderweb 2.8.1? The two things to check first are where your app keeps its data and whether your views return bare dictionaries. After that, the rest of this page is a checklist for the bits of Spiderweb you actually use. You'll still need Python 3.11 or newer.

## before you switch versions

Find the database and uploads your app is **actually using** and back them up. In 3.0, relative SQLite filenames (including the default `spiderweb.db`), media directories, and template and static directories use the working directory when the router is created, unless you set `base_dir`. Nothing moves automatically. If your upgraded app looks like it forgot all your users, check that it's pointing at the same database before creating any tables!

Use absolute paths to keep using files in their current locations. If everything belongs under your app's directory, set `base_dir=Path(__file__).resolve().parent` (import `Path` from `pathlib`). SQLAlchemy engines and database URLs are passed through as before; a URL like `sqlite:///local.db` is still relative to the working directory. See [application paths](quickstart.md#application-paths) for an example.

Pin `spiderweb-framework==3.0.0` in a test environment first, keeping any extras you already use. Run `web version` to make sure you're using the right install. For the commands below, [point `web` at your app](management.md#pointing-the-cli-at-your-app) and double-check its database setting each time you switch databases.

## pick your database path

Creating a router no longer creates tables, and starting the server doesn't run migrations. For a **disposable development or test database without migrations**, run `web initdb` or call `app.create_tables()` explicitly in test setup. Neither is a substitute for migrations. If your app doesn't use the database at all, you can skip setup.

For an existing database you want to keep, first rehearse on a restored copy using the same database backend. The only new built-in table is `spiderweb_cache_entries`, with an index on `expires_at`. The built-in user, permission, and session schemas haven't changed. View caching is [opt-in](caching.md), but the cache table is part of the default migration metadata even if you haven't enabled it. Spiderweb doesn't ship a migration chain for your app.

### already using Alembic?

Keep your migration files and revision history. Confirm that the copied database matches its recorded revision and bring it up to your app's existing head if needed. With 3.0 installed and all your managed models imported, generate the new revision against that copy:

```shell
web makemigrations -m "add Spiderweb 3 cache table"
```

Check that the new revision follows your existing head. If nothing else in your app's schema changed, it should only add the cache table and its index. If Alembic sees other differences, check for missing model imports, separate model bases, or tables owned by another app before proceeding. See [makemigrations](management.md#makemigrations) for how to configure those. Review the upgrade **and** downgrade, test with `web migrate` on the copy, and ship the reviewed revision with your app. Don't stamp a new baseline or run `web initdb` on this database.

### existing databases without migration history

Make two revisions: one that can recreate the **existing 2.8.1 schema**, and one that brings it up to 3.0. The first revision is your *baseline*. The point is to record what you already have, not to recreate your tables on top of your data.

1. **Build the baseline.** With 3.0 installed, point `db` at a separate, empty scratch database on the same backend. Run `web makemigrations -m "2.8.1 baseline"`. Edit the generated revision to match the schema in your 2.8.1 database: remove the creation of `spiderweb_cache_entries` and its index from `upgrade()`, and remove their drop operations from `downgrade()`. Keep only the tables and definitions that were actually present and that your app manages, including your own models. If the generated revision is a poor match, start with `web makemigrations --empty -m "2.8.1 baseline"` instead and write the operations to match the old schema. Don't use the 2.8.1 CLI to autogenerate from an empty database: importing the app there can create tables before Alembic looks.
2. **Verify the baseline.** Run `web migrate <baseline-id>` on the scratch database, replacing `<baseline-id>` with the revision ID in the generated file. Compare its managed tables, columns, types, constraints, and indexes with those in the populated 2.8.1 database. If they don't match, fix the baseline and try again on a fresh scratch database. Don't stamp a mismatch.
3. **Generate the 3.0 revision.** While the scratch database is still at the baseline, run `web makemigrations -m "add Spiderweb 3 cache table"`. Review the revision, then run `web migrate` on scratch. For an otherwise unchanged app, this revision should only create the new table and its index. Keep both revision files.
4. **Rehearse on the populated copy.** Point `db` at the restored copy of your 2.8.1 database. Once you've confirmed it matches the baseline, record that exact revision and then apply the actual upgrade:

   ```shell
   web migrate <baseline-id> --fake
   web migrate
   ```

   `--fake` records migration history without applying schema changes. Don't fake `head`: that would say the new table already exists without creating it. Confirm the copy is at the new revision, the cache table and index exist, and your application rows, users, permissions, and sessions are still there. Try replaying both revisions on another empty database, too.

> [!WARNING]
> If the database already has Alembic history, use that history. An empty or unexpected `alembic_version` table isn't proof that a baseline matches. Investigate before stamping anything.

### deploy and keep a way back

Stop the old workers and other writers, take a fresh backup, then run the reviewed steps on the real database before starting the 3.0 workers. For an unmanaged database, that means stamping the verified baseline once and then running the real migration. For a managed database, just apply the pending revisions. Run `web check`, then try your app with real routes, a login, a form submission, and an upload if you use them. `web check` alone doesn't verify the schema or data.

Keep the 2.8.1 app and config and the pre-upgrade backup until you're happy with the result. If you need to restore the backup, stop the new workers first and account for any writes made since the backup before replacing the database. Don't use `web migrate zero` as a rollback shortcut: it can drop the tables the baseline describes.

## check your views and templates

### return a response, not a dictionary

A bare `dict` no longer turns into JSON. It returns a 500 in both WSGI and ASGI, even on a cached view. Use `JsonResponse` instead:

```python
from spiderweb.response import JsonResponse

@app.route("/status")
def status(request):
    return JsonResponse(data={"status": "all good"})
```

Look at custom error views, too. See [responses](responses.md) for the other response types.

### let Jinja escape text

Both file and string templates now escape values by default. If you were escaping text yourself, check for double escaping. If a value really is trusted HTML, mark just that value with `markupsafe.Markup` or use `|safe` where it belongs. Don't use either on untrusted input. The built-in `{{ csrf_token }}` already renders as a hidden input, so that one doesn't need a filter.

## check hosts, forms, and sessions

- **Host rules:** Replace old prefix or regex-like string rules with exact hosts, a leading `*.` for subdomains, or a compiled regex that matches the whole host and any port. List the base hostname separately if you want it as well as its subdomains. `allowed_hosts=[]` now rejects everything; even `"*"` requires a valid `Host` header. Make sure proxies and health checks send the real `Host`, not just `X-Forwarded-Host`. See [allowed hosts](quickstart.md#allowed-hosts).
- **CSRF:** If you use CSRF middleware, every method except `GET`, `HEAD`, `OPTIONS`, and `TRACE` needs a session-bound token, even from a trusted origin. Keep the session cookie and send `X-CSRF-Token`, or include `csrf_token` in a `POST` form. Use complete HTTP(S) origins in `csrf_trusted_origins`, with any non-default port and no path. A supplied `Origin` has to match the request's own origin or a trusted origin. On HTTPS, a request without `Origin` needs a matching HTTPS `Referer`. CORS is separate: if cross-origin browser code sends `X-CSRF-Token`, include `x-csrf-token` in `cors_allow_headers`, and add `X-CSRF-Token` to `cors_expose_headers` if the code reads it from a response. See [CSRF](middleware/csrf.md) and [CORS](middleware/cors.md).
- **Proxies and cookies:** Spiderweb uses the scheme and client address reported by your server, not raw forwarding headers. Configure the server to accept forwarding information only from trusted proxies. Sessions are tied to the client address, so some users may need to sign in again after an upgrade. HTTPS requests now get `Secure` session cookies automatically. If your proxy ends TLS and your app server still sees HTTP, set `session_cookie_secure=True` for an HTTPS-only deployment. That setting doesn't fix the scheme for CSRF.
- **Keys and accounts:** Keep your existing valid `secret_key`, or set a [persistent `SPIDERWEB_SECRET_KEY`](middleware/csrf.md#sharing-a-key-across-workers) and use the same key and session database across workers. An empty key is now an error; changing keys means users need to reload open forms. Inactive users can no longer sign in or resume authenticated sessions, and logging in or out revokes the old session key.

## a few more things to test if you use them

- **Uploads and debug file serving:** Use the path returned by `MediaFile.save()` rather than guessing from the original filename. Client directory components are discarded, and unsafe names can be rejected. Debug media URLs look in `media_dir`, not the static directories. Files outside their configured roots aren't served. See [uploads](file_uploads.md) and [static files](static_files.md).
- **HTTP clients:** `HEAD`, `1xx`, `204`, and `304` responses no longer send bodies. `HEAD` still needs to be enabled on the route. ASGI now reads bodies without `Content-Length`; if you send that header, it must match the actual byte count. Check clients that send malformed lengths or expect a body from a bodyless response. See [request body limits](asgi.md#request-body-size-limit).
- **Custom middleware:** WSGI response hooks no longer run twice when request middleware returns a response early. Response hooks can still run for middleware whose request hook was skipped, so don't assume request-hook state exists. Put `CorsMiddleware` ahead of `SessionMiddleware` so browser preflights can finish without starting a session.
- **Management scripts:** Use full option names such as `--app`, and remove flags that aren't listed by `web migrate --help` or `web makemigrations --help`. The migration commands now reject unknown options instead of ignoring them.
