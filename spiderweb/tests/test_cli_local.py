import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from spiderweb.cli import main


def run_web(directory, *args):
    executable = Path(sysconfig.get_path("scripts")) / (
        "web.exe" if os.name == "nt" else "web"
    )
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("SPIDERWEB_APP", None)
    result = subprocess.run(
        [executable, *args],
        cwd=directory,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_installed_web_loads_scaffold_from_root_and_nested_directory(tmp_path):
    run_web(tmp_path, "new", "project")
    project = tmp_path / "project"
    assert "index" in run_web(project, "routes")
    nested = project / "nested"
    nested.mkdir()
    (nested / "app.py").write_text('raise AssertionError("wrong app")')
    assert "index" in run_web(nested, "routes")


def test_installed_web_imports_local_modules_during_command(tmp_path):
    (tmp_path / "local_app.py").write_text(
        "from spiderweb import SpiderwebRouter\n"
        "app = SpiderwebRouter()\n"
        "@app.command('show')\n"
        "def show(app, args, extra):\n"
        "    from local_settings import message\n"
        "    print(message)\n"
    )
    (tmp_path / "local_settings.py").write_text('message = "local settings"')
    assert "local settings" in run_web(tmp_path, "--app", "local_app:app", "show")


def test_web_restores_import_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = sys.path.copy()
    monkeypatch.setenv("SPIDERWEB_APP", "local_project_app:app")
    monkeypatch.delitem(sys.modules, "local_project_app", raising=False)
    (tmp_path / "local_project_app.py").write_text(
        "from spiderweb import SpiderwebRouter\napp = SpiderwebRouter()\n"
    )
    try:
        main(["routes"])
    finally:
        sys.modules.pop("local_project_app", None)
    assert sys.path == original
    with pytest.raises(SystemExit):
        main(["--app", "missing_local_module:app", "routes"])
    assert sys.path == original
