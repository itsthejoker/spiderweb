---
icon: database
order: 800
---

# databases

Spiderweb is intentionally ORM-agnostic. Internally, it now uses Advanced Alchemy (built on SQLAlchemy) to persist first‑party data like sessions. You can choose one of the following approaches for your application data:

- Option 1: Use the built‑in Advanced Alchemy/SQLAlchemy setup
- Option 2: Bring your own ORM and manage its lifecycle
- Option 3: Use separate databases for Spiderweb internals and your app data

## Option 1: Use the built‑in Advanced Alchemy/SQLAlchemy setup

By default, Spiderweb is configured to use `spiderweb.db` under `base_dir`, which defaults to the working directory at router construction. SQLite filename strings are also relative to that root; absolute filenames are preserved. Database URLs and SQLAlchemy engines are passed through unchanged. See [Application paths](quickstart.md#application-paths) for configuration and upgrade guidance; existing databases are never relocated automatically.

Constructing `SpiderwebRouter` or starting a server does not create database tables.

You can change the database by passing the `db` argument to `SpiderwebRouter` as any of the following:

- A SQLAlchemy Engine instance
- A database URL string (e.g., `sqlite:///path/to.db`, `postgresql+psycopg://user:pass@host/db`)
- A filesystem path string for SQLite (e.g., `my_db.sqlite`)

Examples:

```python
from sqlalchemy import create_engine
from spiderweb import SpiderwebRouter

# Use a SQLite file by passing a path
app = SpiderwebRouter(db="my_db.sqlite")

# Or pass a SQLAlchemy engine
engine = create_engine("postgresql+psycopg://user:pass@localhost/myapp")
app = SpiderwebRouter(db=engine)

# Or pass a full URL string
app = SpiderwebRouter(db="sqlite:///./local.db")
```

### setting up tables

Choose one setup path before making database queries or starting workers:

- **Migration-managed databases:** run `web makemigrations`, review the generated migration, then run `web migrate`. Apply migrations once before starting WSGI or ASGI workers, not in each worker's startup code.
- **Disposable development or test databases without migrations:** run [`web initdb`](management.md#initdb) once. In a test or one-time setup script, you can call `app.create_tables()` explicitly instead.

`app.create_tables()` creates missing tables for models registered with `spiderweb.db.Base`, including application models. Import your models before running setup. It does not alter or drop existing tables or record migration history. Both setup methods refuse migration-managed databases; `web initdb` also refuses apps whose configured migrations directory exists.

Do not put `app.create_tables()` at module scope or in worker startup hooks. If an existing database has no migration history, follow [adopting an existing database](management.md#adopting-an-existing-database) rather than trying to bootstrap it again.

## Option 2: Bring your own ORM

If you are using another ORM or data layer, create and manage it as you normally would. If you need per‑request access to a connection or session, you can attach it via custom middleware:

```python
from spiderweb.middleware import SpiderwebMiddleware
from sqlalchemy import create_engine


class SQLAlchemyMiddleware(SpiderwebMiddleware):
    engine = None

    def process_request(self, request) -> None:
        if not self.engine:
            self.engine = create_engine("sqlite:///spiderweb.db")
        request.engine = self.engine
```

Now any view that receives the incoming request object can access `request.engine` and interact with the database as needed.

> See [Writing Your Own Middleware](middleware/custom_middleware.md) for more information.

## Option 3: Use two databases

If your application requires a database not supported by SQLAlchemy or you prefer to keep concerns separated, you can run two databases: one for Spiderweb internals (sessions, etc.) and one for your application logic.

## Migrations

Migrations are handled using `alembic`, which is already installed for you. Use `web makemigrations` to generate changes and `web migrate` to apply them before starting your workers. Importing the app and starting a server never apply migrations or automatically stamp an existing database.

[!ref `makemigrations` management command](/management.md#makemigrations)
[!ref `migrate` management command](/management.md#migrate)

Notes:
- If you define your own SQLAlchemy models, make sure they inherit from `spiderweb.db.Base` (or include their metadata in `target_metadata`) so Alembic can discover them.
- For multi-database setups, you can configure multiple Alembic contexts or run Alembic separately per database.
- Advanced Alchemy provides additional helpers on top of SQLAlchemy; you can use them freely alongside the guidance above.
