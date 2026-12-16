import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import URL, Column, Float, MetaData, create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql.mariadb import MariaDBDialect
from sqlalchemy.orm import sessionmaker

from spiderweb.cache_backends import DatabaseCache
from spiderweb.models.cache import CacheEntry


@pytest.mark.parametrize("dialect", [mysql.dialect(), MariaDBDialect()])
def test_cache_timestamp_migration(dialect):
    context = MigrationContext.configure(dialect=dialect)
    for name in ("expires_at", "created_at", "updated_at"):
        column = CacheEntry.__table__.c[name]
        assert column.type.compile(dialect=dialect) == "DOUBLE"
        assert context.impl.compare_type(Column(mysql.FLOAT()), column)
        assert not context.impl.compare_type(Column(mysql.DOUBLE()), column)


def test_cache_timestamp_round_trip(monkeypatch):
    driver = os.environ.get("SPIDERWEB_CACHE_TEST_DRIVER", "sqlite")
    if driver == "sqlite":
        url = URL.create(driver)
    else:
        url = URL.create(
            driver,
            username="cache_test",
            password="cache_test",
            host="127.0.0.1",
            database="cache_test",
        )
    engine = create_engine(url)
    now = 1796073600.125
    monkeypatch.setattr(
        "spiderweb.cache_backends.time", SimpleNamespace(time=lambda: now)
    )
    with engine.connect() as connection:
        table = CacheEntry.__table__.to_metadata(MetaData())
        if engine.dialect.name in ("mysql", "mariadb"):
            for name in ("expires_at", "created_at", "updated_at"):
                table.c[name].type = Float()
            table.create(connection)
            connection.execute(
                table.insert().values(
                    key="legacy",
                    value=b"legacy",
                    created_at=128,
                    updated_at=256,
                    expires_at=384,
                )
            )
            migration = Path(__file__).parents[2] / "tools/mysql_cache_timestamps.sql"
            connection.exec_driver_sql(migration.read_text())
            assert connection.execute(select(table)).one() == (
                "legacy",
                b"legacy",
                384,
                128,
                256,
            )
        else:
            table.create(connection)
        connection.commit()
        sessions = sessionmaker(bind=connection)
        cache = DatabaseCache(ttl=1, max_size=2)
        cache.init_app(SimpleNamespace(db_session_factory=sessions))
        cache.set("first", b"first")
        now += 0.125
        cache.set("second", b"second")
        now += 0.125
        cache.set("first", b"updated")
        with sessions() as session:
            entry = session.scalar(
                select(CacheEntry).where(CacheEntry.value == b"updated")
            )
            assert entry.created_at == now - 0.25
            assert entry.updated_at == now
            assert entry.expires_at == now + 1
        now += 0.125
        cache.set("third", b"third")
        assert cache.get("second") is None
        now += 0.75
        assert cache.get("first") == b"updated"
        now += 0.125
        assert cache.get("first") is None
        assert cache.get("third") == b"third"
    engine.dispose()
