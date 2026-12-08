import pytest

from spiderweb.exceptions import ConfigError
from spiderweb.tests.helpers import setup

pytestmark = [pytest.mark.xdist_group(name="shared_db"), pytest.mark.usefixtures("db")]


def test_staticfiles_dirs_option():
    app, _environ, _start_response = setup(
        staticfiles_dirs="spiderweb/tests/staticfiles"
    )

    assert app.staticfiles_dirs == [app.BASE_DIR / "spiderweb/tests/staticfiles"]


def test_staticfiles_dirs_not_found():
    with pytest.raises(ConfigError):
        _app, _environ, _start_response = setup(staticfiles_dirs="not/a/real/path")
