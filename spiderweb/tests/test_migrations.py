import ast
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
APPLICATION_TABLES = {
    "migration_records",
    "spiderweb_users",
    "spiderweb_permissions",
    "spiderweb_user_permissions",
    "spiderweb_cache_entries",
    "spiderweb_sessions",
}
MODELS_SOURCE = """\
import os

from sqlalchemy import Column, Integer, String

from spiderweb.db import Base


class Record(Base):
    __tablename__ = "migration_records"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    if os.environ.get("F08_EVOLVED") == "1":
        note = Column(String(100), nullable=True)
"""
APP_SOURCE = """\
import os
from pathlib import Path

from migration_models import Record
from spiderweb import SpiderwebRouter
from spiderweb.response import HttpResponse


app = SpiderwebRouter(
    base_dir=Path(__file__).resolve().parent,
    db=os.environ["F08_DATABASE"],
    middleware=["spiderweb.middleware.sessions.SessionMiddleware"],
)


@app.route("/migration-regression")
def index(request):
    return HttpResponse("migration regression")
"""


@dataclass
class MigrationProject:
    directory: Path
    database: Path

    def run(self, *arguments, database=None, evolved=False, success=True):
        environment = os.environ.copy()
        environment.update(
            PYTHONPATH=os.pathsep.join((str(REPO_ROOT), str(self.directory))),
            F08_DATABASE=str(database if database is not None else self.database),
            F08_EVOLVED="1" if evolved else "0",
        )
        result = subprocess.run(
            [sys.executable, *arguments],
            cwd=self.directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if success:
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            assert result.returncode != 0, result.stdout + result.stderr
        return result

    def cli(self, *arguments, **kwargs):
        return self.run(
            "-m", "spiderweb.cli", "--app", "migration_app:app", *arguments, **kwargs
        )

    def python(self, source="from migration_app import app", **kwargs):
        return self.run("-c", source, **kwargs)

    def bootstrap(self, method, **kwargs):
        if method == "api":
            return self.python(
                "from migration_app import app; app.create_tables()", **kwargs
            )
        return self.cli("initdb", **kwargs)

    def revisions(self):
        revisions = {}
        for path in (self.directory / "migrations" / "versions").glob("*.py"):
            fields = {
                node.target.id: ast.literal_eval(node.value)
                for node in ast.parse(path.read_text()).body
                if isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id in {"revision", "down_revision"}
            }
            revisions[fields["revision"]] = (fields["down_revision"], path)
        return revisions


@pytest.fixture
def migration_project(tmp_path):
    (tmp_path / "migration_models.py").write_text(MODELS_SOURCE)
    (tmp_path / "migration_app.py").write_text(APP_SOURCE)
    (tmp_path / "pyproject.toml").write_text(
        '[tool.spiderweb]\napp = "migration_app:app"\n'
    )
    return MigrationProject(tmp_path, tmp_path / "application.sqlite3")


def _rows(database, statement, parameters=()):
    with closing(
        sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    ) as connection:
        return connection.execute(statement, parameters).fetchall()


def _execute(database, statement, parameters=()):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(statement, parameters)
        connection.commit()


def _schema(database):
    tables = _rows(
        database,
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name",
    )
    return {
        name: {
            "columns": _rows(database, f'PRAGMA table_info("{name}")'),
            "foreign_keys": sorted(
                foreign_key[1:]
                for foreign_key in _rows(database, f'PRAGMA foreign_key_list("{name}")')
            ),
            "indexes": [
                (
                    index[1:],
                    _rows(database, f'PRAGMA index_info("{index[1]}")'),
                )
                for index in _rows(database, f'PRAGMA index_list("{name}")')
            ],
        }
        for (name,) in tables
    }


def _created_tables(revision_path):
    return {
        ast.literal_eval(node.args[0])
        for node in ast.walk(ast.parse(revision_path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create_table"
    }


def _seed_legacy_table(database):
    _execute(
        database,
        "CREATE TABLE migration_records "
        "(id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL)",
    )
    _execute(
        database,
        "INSERT INTO migration_records (id, name) VALUES (?, ?)",
        (1, "keep this row"),
    )


def test_autogenerate_refuses_to_drop_unregistered_table(migration_project):
    project = migration_project
    project.cli("makemigrations", "-m", "initial schema")
    project.cli("migrate")
    _execute(project.database, "CREATE TABLE unrelated (value TEXT)")
    _execute(project.database, "INSERT INTO unrelated VALUES ('keep this row')")
    revisions = project.revisions()

    result = project.cli("makemigrations", evolved=True, success=False)

    assert "unrelated" in result.stderr
    assert "--empty" in result.stderr
    assert project.revisions() == revisions
    assert _rows(project.database, "SELECT value FROM unrelated") == [
        ("keep this row",)
    ]

    project.cli("makemigrations", "--empty", "-m", "reviewed change", evolved=True)
    assert len(project.revisions()) == len(revisions) + 1


def test_real_migrations_generate_evolve_replay_and_roll_back(migration_project):
    project = migration_project
    database = project.database
    project.python()
    assert not database.exists()

    project.cli("makemigrations", "-m", "initial schema")
    revisions = project.revisions()
    assert len(revisions) == 1
    initial_revision, (parent, initial_path) = next(iter(revisions.items()))
    assert parent is None
    assert _created_tables(initial_path) == APPLICATION_TABLES
    assert set(_schema(database)) <= {"alembic_version"}

    project.cli("migrate")
    initial_schema = _schema(database)
    assert set(initial_schema) == APPLICATION_TABLES | {"alembic_version"}
    assert _rows(database, "SELECT version_num FROM alembic_version") == [
        (initial_revision,)
    ]
    _execute(
        database,
        "INSERT INTO migration_records (id, name) VALUES (?, ?)",
        (1, "keep this row"),
    )

    project.cli("makemigrations", "-m", "add nullable note", evolved=True)
    revisions = project.revisions()
    assert len(revisions) == 2
    next_revision = next(
        revision for revision in revisions if revision != initial_revision
    )
    assert revisions[next_revision][0] == initial_revision
    assert _schema(database) == initial_schema

    project.cli("migrate", evolved=True)
    evolved_schema = _schema(database)
    columns = {
        column[1]: column for column in evolved_schema["migration_records"]["columns"]
    }
    assert set(columns) == {"id", "name", "note"}
    assert columns["note"][3] == 0
    assert _rows(database, "SELECT id, name, note FROM migration_records") == [
        (1, "keep this row", None)
    ]
    assert _rows(database, "SELECT version_num FROM alembic_version") == [
        (next_revision,)
    ]

    fresh_database = project.directory / "fresh.sqlite3"
    project.cli("migrate", database=fresh_database, evolved=True)
    assert _schema(fresh_database) == evolved_schema
    assert _rows(fresh_database, "SELECT * FROM migration_records") == []
    assert _rows(fresh_database, "SELECT version_num FROM alembic_version") == [
        (next_revision,)
    ]

    project.cli("migrate", evolved=True)
    assert _schema(database) == evolved_schema
    assert _rows(database, "SELECT id, name, note FROM migration_records") == [
        (1, "keep this row", None)
    ]
    project.cli("migrate", "-1", evolved=True)
    assert _schema(database) == initial_schema
    assert _rows(database, "SELECT id, name FROM migration_records") == [
        (1, "keep this row")
    ]
    assert _rows(database, "SELECT version_num FROM alembic_version") == [
        (initial_revision,)
    ]
    project.cli("migrate", evolved=True)
    assert _schema(database) == evolved_schema
    assert _rows(database, "SELECT id, name, note FROM migration_records") == [
        (1, "keep this row", None)
    ]

    project.cli("migrate", "zero", database=fresh_database, evolved=True)
    assert set(_schema(fresh_database)) == {"alembic_version"}
    assert _rows(fresh_database, "SELECT * FROM alembic_version") == []
    snapshot = fresh_database.read_bytes()
    project.python(database=fresh_database, evolved=True)
    project.cli("routes", database=fresh_database, evolved=True)
    project.cli("check", database=fresh_database, evolved=True)
    project.cli("migrate", "zero", database=fresh_database, evolved=True)
    assert fresh_database.read_bytes() == snapshot


@pytest.mark.parametrize("operation", ["import", "routes", "check"])
@pytest.mark.parametrize("state", ["missing", "existing", "unavailable"])
def test_import_routes_and_checks_do_not_touch_schema(
    migration_project, operation, state
):
    project = migration_project
    database = project.database
    configured_database = database
    if state == "existing":
        _seed_legacy_table(database)
        snapshot = database.read_bytes()
    elif state == "unavailable":
        database = project.directory / "missing-parent" / "unavailable.sqlite3"
        configured_database = f"sqlite:///{database}"

    if operation == "import":
        project.python(database=configured_database, evolved=True)
    else:
        result = project.cli(operation, database=configured_database, evolved=True)
        expected = "/migration-regression" if operation == "routes" else "passed"
        assert expected in result.stdout

    if state == "existing":
        assert database.read_bytes() == snapshot
        assert _rows(database, "SELECT id, name FROM migration_records") == [
            (1, "keep this row")
        ]
    else:
        assert not database.exists()
        if state == "unavailable":
            assert not database.parent.exists()
            project.python(
                "from migration_app import app\n"
                "from sqlalchemy.exc import OperationalError\n"
                "try:\n"
                "    app.db_engine.connect()\n"
                "except OperationalError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('database unexpectedly available')\n",
                database=configured_database,
            )


def test_passed_engine_does_not_connect_during_router_construction(migration_project):
    migration_project.python("""\
import os

from sqlalchemy import create_engine, event

from spiderweb import SpiderwebRouter


engine = create_engine("sqlite:///" + os.environ["F08_DATABASE"])
connections = []


@event.listens_for(engine, "do_connect")
def reject_connection(*args):
    connections.append(True)
    raise AssertionError("database connection attempted")


app = SpiderwebRouter(
    db=engine,
    middleware=["spiderweb.middleware.sessions.SessionMiddleware"],
)
assert app.db_engine is engine
assert connections == []
try:
    engine.connect()
except AssertionError as exc:
    assert str(exc) == "database connection attempted"
else:
    raise AssertionError("connection listener did not run")
assert connections == [True]
""")
    assert not migration_project.database.exists()


def test_create_tables_includes_models_imported_after_router_construction(
    migration_project,
):
    migration_project.python("""\
import os
from pathlib import Path

from spiderweb import SpiderwebRouter
from spiderweb.db import Base


app = SpiderwebRouter(
    db=os.environ["F08_DATABASE"],
    middleware=["spiderweb.middleware.sessions.SessionMiddleware"],
)
assert not Path(os.environ["F08_DATABASE"]).exists()
assert "migration_records" not in Base.metadata.tables

from migration_models import Record

assert Record.__table__.metadata is Base.metadata
app.create_tables()
""")
    assert set(_schema(migration_project.database)) == APPLICATION_TABLES
    assert {
        column[1]
        for column in _schema(migration_project.database)["migration_records"][
            "columns"
        ]
    } == {"id", "name"}


@pytest.mark.parametrize("method", ["api", "cli"])
def test_explicit_bootstrap_is_repeat_safe_and_does_not_stamp(
    migration_project, method
):
    project = migration_project
    database = project.database
    project.python()
    assert not database.exists()

    project.bootstrap(method)
    assert set(_schema(database)) == APPLICATION_TABLES
    _execute(
        database,
        "INSERT INTO migration_records (id, name) VALUES (?, ?)",
        (1, "keep this row"),
    )
    snapshot = database.read_bytes()
    project.bootstrap(method)
    project.bootstrap(method, evolved=True)
    assert database.read_bytes() == snapshot
    assert _rows(database, "SELECT id, name FROM migration_records") == [
        (1, "keep this row")
    ]


@pytest.mark.parametrize(
    "migrations_directory", [None, "custom_migrations"], ids=["default", "configured"]
)
def test_initdb_refuses_an_existing_empty_migrations_directory(
    migration_project, migrations_directory
):
    project = migration_project
    _seed_legacy_table(project.database)
    snapshot = project.database.read_bytes()
    if migrations_directory is not None:
        (project.directory / "pyproject.toml").write_text(
            '[tool.spiderweb]\napp = "migration_app:app"\n'
            f'migrations_dir = "{migrations_directory}"\n'
        )
    (project.directory / (migrations_directory or "migrations")).mkdir()

    result = project.cli("initdb", success=False)

    assert "migrations directory" in result.stderr
    assert "migrate" in result.stderr
    assert "Traceback" not in result.stderr
    assert project.database.read_bytes() == snapshot

    unavailable_database = project.directory / "missing-parent" / "unavailable.sqlite3"
    result = project.cli(
        "initdb", database=f"sqlite:///{unavailable_database}", success=False
    )
    assert "migrations directory" in result.stderr
    assert "Traceback" not in result.stderr
    assert not unavailable_database.parent.exists()


def test_initdb_is_registered_and_listed_in_cli_help(migration_project):
    migration_project.python(
        "from spiderweb.cli import _BUILTIN_COMMANDS, _build_parser, _cmd_initdb\n"
        "assert _BUILTIN_COMMANDS['initdb'] is _cmd_initdb\n"
        "assert 'initdb' in _build_parser().format_help()\n"
    )
    assert not migration_project.database.exists()


@pytest.mark.parametrize("method", ["api", "cli"])
@pytest.mark.parametrize("stamped", [False, True], ids=["empty-version", "stamped"])
def test_bootstrap_refuses_any_alembic_version_table(
    migration_project, method, stamped
):
    project = migration_project
    database = project.database
    _seed_legacy_table(database)
    _execute(
        database,
        "CREATE TABLE alembic_version "
        "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)",
    )
    if stamped:
        _execute(database, "INSERT INTO alembic_version VALUES ('existing_revision')")
    snapshot = database.read_bytes()

    if method == "api":
        project.python(
            "from migration_app import app\n"
            "from spiderweb.exceptions import ConfigError\n"
            "try:\n"
            "    app.create_tables()\n"
            "except ConfigError as exc:\n"
            "    assert 'migrate' in str(exc)\n"
            "else:\n"
            "    raise AssertionError('bootstrap accepted an Alembic database')\n",
            evolved=True,
        )
    else:
        result = project.bootstrap(method, evolved=True, success=False)
        assert "migrate" in result.stderr
        assert "Traceback" not in result.stderr
    assert database.read_bytes() == snapshot
    assert _rows(database, "SELECT id, name FROM migration_records") == [
        (1, "keep this row")
    ]


def _revision_operations(source, direction):
    function = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == direction
    )
    return [
        statement
        for statement in function.body
        if isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Attribute)
        and isinstance(statement.value.func.value, ast.Name)
        and statement.value.func.value.id == "op"
    ]


def test_populated_2_8_1_database_can_adopt_and_upgrade_to_3(migration_project):
    project = migration_project
    legacy_database = project.database
    fixture = Path(__file__).with_name("spiderweb_2_8_1.sqlite.sql")
    with closing(sqlite3.connect(legacy_database)) as connection:
        connection.executescript(fixture.read_text())
    legacy_schema = _schema(legacy_database)
    cache_table = "spiderweb_cache_entries"
    assert set(legacy_schema) == APPLICATION_TABLES - {cache_table}

    def legacy_rows():
        return {
            table: _rows(legacy_database, f'SELECT * FROM "{table}" ORDER BY rowid')
            for table in legacy_schema
        }

    original_rows = legacy_rows()
    assert all(original_rows.values())

    scratch = project.directory / "baseline.sqlite3"
    project.cli("makemigrations", "-m", "2.8.1 baseline", database=scratch)
    ((baseline, (parent, path)),) = project.revisions().items()
    assert parent is None
    assert _created_tables(path) == APPLICATION_TABLES
    source = path.read_text()
    lines = source.splitlines(keepends=True)
    cache_operations = [
        operation
        for direction in ("upgrade", "downgrade")
        for operation in _revision_operations(source, direction)
        if repr(cache_table) in ast.get_source_segment(source, operation)
    ]
    assert [operation.value.func.attr for operation in cache_operations] == [
        "create_table",
        "create_index",
        "drop_index",
        "drop_table",
    ]
    for operation in sorted(
        cache_operations, key=lambda node: node.lineno, reverse=True
    ):
        del lines[operation.lineno - 1 : operation.end_lineno]
    path.write_text("".join(lines))

    project.cli("migrate", baseline, database=scratch)
    scratch_schema = _schema(scratch)
    assert scratch_schema.pop("alembic_version")
    assert scratch_schema == legacy_schema

    project.cli("makemigrations", "-m", "add Spiderweb 3 cache table", database=scratch)
    upgrade, (parent, path) = next(
        item for item in project.revisions().items() if item[0] != baseline
    )
    assert parent == baseline
    assert _created_tables(path) == {cache_table}
    source = path.read_text()
    assert [op.value.func.attr for op in _revision_operations(source, "upgrade")] == [
        "create_table",
        "create_index",
    ]
    assert [op.value.func.attr for op in _revision_operations(source, "downgrade")] == [
        "drop_index",
        "drop_table",
    ]
    project.cli("migrate", database=scratch)
    upgraded_schema = _schema(scratch)
    assert {
        tuple(column[2] for column in columns)
        for _, columns in upgraded_schema[cache_table]["indexes"]
    } == {("expires_at",), ("key",)}
    assert {
        table: schema
        for table, schema in upgraded_schema.items()
        if table not in {cache_table, "alembic_version"}
    } == legacy_schema

    project.cli("migrate", baseline, "--fake")
    stamped_schema = _schema(legacy_database)
    assert stamped_schema.pop("alembic_version")
    assert stamped_schema == legacy_schema
    version_query = "SELECT version_num FROM alembic_version"
    assert _rows(legacy_database, version_query) == [(baseline,)]
    assert legacy_rows() == original_rows

    project.cli("migrate")
    assert _schema(legacy_database) == upgraded_schema
    assert _rows(legacy_database, version_query) == [(upgrade,)]
    assert legacy_rows() == original_rows

    fresh = project.directory / "fresh.sqlite3"
    project.cli("migrate", database=fresh)
    assert _schema(fresh) == upgraded_schema
    assert _rows(fresh, version_query) == [(upgrade,)]

    project.cli("migrate", "-1")
    assert _rows(legacy_database, version_query) == [(baseline,)]
    rolled_back_schema = _schema(legacy_database)
    assert rolled_back_schema.pop("alembic_version")
    assert rolled_back_schema == legacy_schema
    assert legacy_rows() == original_rows
    project.cli("migrate")
    project.cli("migrate")
    assert _schema(legacy_database) == upgraded_schema
    assert _rows(legacy_database, version_query) == [(upgrade,)]
    assert legacy_rows() == original_rows
