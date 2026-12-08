from pathlib import Path

from pytest import fixture


@fixture(scope="session")
def db():
    database = Path(__file__).with_name("spiderweb-tests.db")
    database.unlink(missing_ok=True)
    yield
    database.unlink(missing_ok=True)
