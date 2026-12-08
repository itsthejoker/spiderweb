# spiderweb

<p align="center">
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/build.svg"
        alt="Build status"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/coverage.svg"
        alt="Coverage"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/pypi-version.svg"
        alt="Version"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/pypi-downloads-monthly.svg"
        alt="Downloads"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/stars.svg"
        alt="Stars"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/repo-size.svg"
        alt="Repo Size"
    />
    <img
        src="https://github.com/itsthejoker/spiderweb/raw/main/badges/forks.svg"
        alt="Forks"
    />
    <img
        src="https://img.shields.io/badge/gitmoji-%20😜%20😍-FFDD67.svg?style=for-the-badge"
        alt="Gitmoji"
    />
    <img 
        src="https://img.shields.io/badge/code%20style-black-000000.svg?style=for-the-badge"
        alt="Code style: Black"
    />
</p>

As a professional web developer focusing on arcane uses of Django for arcane purposes, it occurred to me a little while ago that I didn't actually know how a web framework _worked_.

So I built one.

`spiderweb` is a small web framework, just big enough to hold a spider. Getting started is easy:

```shell
uv add spiderweb-framework
# or
pip install spiderweb-framework
```

Create a new file and drop this in it:

```python
from spiderweb import SpiderwebRouter
from spiderweb.response import HttpResponse

app = SpiderwebRouter()

@app.route("/")
def index(request):
    return HttpResponse("HELLO, WORLD!")

if __name__ == "__main__":
    app.start()
```

## [View the docs here!](https://itsthejoker.github.io/spiderweb/#/)

### Development (using uv)

This repository uses uv for local development and testing.

- Create a virtual environment: `uv venv`
- Activate it (Windows): `.venv\Scripts\activate`
- Activate it (POSIX): `source .venv/bin/activate`
- Install deps (editable + dev): `uv sync`
- Run tests in parallel: `make test` or `uv run python -m pytest -n auto`
- Choose a worker count: `make test PYTEST_WORKERS=4` or `uv run python -m pytest -n 4`
- Run serially for debugging: `make test PYTEST_WORKERS=0` or `uv run python -m pytest -n 0`
- Lint/format: `uv run ruff check .` and `uv run black .`

Pytest uses `--dist loadgroup` by default. Tests that share `spiderweb-tests.db`
carry `xdist_group(name="shared_db")` and `usefixtures("db")` marks, keeping their
schema changes, session rows, and database cleanup on one worker. Give new tests
using that database both marks too. Tests with their own temporary databases or
no database can run independently. HTTP transports and fake servers do not need
a separate networking group because they do not bind shared ports. Do not use
`--dist load`, `loadfile`, `loadscope`, or `worksteal` for the whole suite; they
ignore these explicit cross-module groups. Separate pytest runs should not share
a checkout at the same time because the grouped database is still shared.

The dev dependencies currently constrain pytest to versions below 9.2. With
pytest-xdist 3.8, pytest 9.2 silently ignores the group suffixes and schedules
marked tests separately. Keep that bound until a compatible xdist release is
verified, rather than working around it with private pytest internals.

My goal with this framework was to do three things:

  1. Learn a lot
  2. Create an unholy blend of Django and Flask
  3. Not look at any existing code. Go off of vibes alone and try to solve all the problems I could think of in my own way

And, honestly, I think I got there. Here's a non-exhaustive list of things this can do:

- Function-based views
- Optional Flask-style URL routing
- Optional Django-style URL routing
- URLs with variables in them a lá Django
- Full middleware implementation
- Limit routes by HTTP verbs
- Custom error routes
- Built-in dev server
- Gunicorn support
- HTML templates with Jinja2
- Static files support
- Cookies (reading and setting)
- Optional append_slash (with automatic redirects!)
- CSRF middleware
- CORS middleware
- Optional POST data validation middleware with Pydantic
- Session middleware with built-in session store
- [Opt-in view caching with memory, file, database, Redis, and Memcached backends](docs/caching.md)
- Database support (using SQLAlchemy, but you can use whatever you want as long as there's a SQLAlchemy driver for it)
- Tests (currently roughly 89% coverage)
