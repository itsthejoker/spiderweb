import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import spiderweb
from spiderweb import SpiderwebRouter


def launch_app():
    root = Path.cwd()
    assert Path(spiderweb.__file__).resolve().is_relative_to(sys.prefix)
    app = SpiderwebRouter(media_dir="uploads")
    assert app.BASE_DIR == root
    assert app.media_dir == root / "uploads"
    assert Path(app.db_engine.url.database) == root / "spiderweb.db"
    with app.db_engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE marker (owner TEXT)")
        connection.exec_driver_sql("INSERT INTO marker VALUES (?)", (root.name,))
    (app.media_dir / "marker.txt").write_text(root.name)


def check_isolation():
    with TemporaryDirectory() as directory:
        roots = [Path(directory) / name for name in ("first", "second")]
        for root in roots:
            root.mkdir()
            subprocess.run(
                [sys.executable, "-I", __file__, "launch"], cwd=root, check=True
            )
        for root in roots:
            assert (root / "uploads" / "marker.txt").read_text() == root.name
            with sqlite3.connect(root / "spiderweb.db") as connection:
                assert connection.execute("SELECT owner FROM marker").fetchall() == [
                    (root.name,)
                ]


if __name__ == "__main__":
    if sys.argv[1:] == ["launch"]:
        launch_app()
    else:
        check_isolation()
