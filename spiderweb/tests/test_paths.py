import runpy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, text

from spiderweb import SpiderwebRouter
from spiderweb.files import MediaFile
from spiderweb.response import HttpResponse, TemplateResponse


@pytest.mark.parametrize("base_kind", ["default", "relative", "absolute", "string"])
def test_application_root_is_captured_at_construction(tmp_path, monkeypatch, base_kind):
    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    application_dir = launch_dir / "nested" / "application"
    application_dir.mkdir(parents=True)
    monkeypatch.chdir(launch_dir)
    options = {}
    expected = application_dir
    if base_kind == "default":
        expected = launch_dir
    elif base_kind == "relative":
        options["base_dir"] = Path("nested/application")
    elif base_kind == "absolute":
        options["base_dir"] = application_dir
    else:
        options["base_dir"] = str(application_dir)

    app = SpiderwebRouter(**options)
    try:
        monkeypatch.chdir(tmp_path)
        assert app.BASE_DIR == expected.resolve()
        assert Path(app.db_engine.url.database) == expected / "spiderweb.db"
        with app.db_engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar() == 1
        assert not (tmp_path / "spiderweb.db").exists()
    finally:
        app.db_engine.dispose()


@pytest.mark.parametrize("router_kind", ["factory", "subclass"])
def test_application_root_does_not_depend_on_call_stack(
    tmp_path, monkeypatch, router_kind
):
    monkeypatch.chdir(tmp_path)

    class CustomRouter(SpiderwebRouter):
        def __init__(self):
            super().__init__(db="sqlite:///:memory:")

    def create_app():
        return SpiderwebRouter(db="sqlite:///:memory:")

    app = CustomRouter() if router_kind == "subclass" else create_app()
    try:
        assert app.BASE_DIR == tmp_path
    finally:
        app.db_engine.dispose()


def test_application_module_can_select_its_own_directory(tmp_path, monkeypatch):
    application_dir = tmp_path / "nested" / "application"
    application_dir.mkdir(parents=True)
    module_path = application_dir / "app.py"
    module_path.write_text(
        "from pathlib import Path\n"
        "from spiderweb import SpiderwebRouter\n"
        "app = SpiderwebRouter(base_dir=Path(__file__).resolve().parent)\n"
    )
    monkeypatch.chdir(tmp_path)
    app = runpy.run_path(str(module_path))["app"]
    try:
        assert app.BASE_DIR == application_dir
        assert not (application_dir / "spiderweb.db").exists()
        app.create_tables()
        assert (application_dir / "spiderweb.db").is_file()
        assert not (tmp_path / "spiderweb.db").exists()
    finally:
        app.db_engine.dispose()


@pytest.mark.parametrize("absolute_paths", [False, True])
@pytest.mark.parametrize("static_kind", ["list", "tuple", "string", "path"])
def test_configured_paths_are_anchored_once(
    tmp_path, monkeypatch, absolute_paths, static_kind
):
    application_dir = tmp_path / "application"
    application_dir.mkdir()
    asset_root = tmp_path / "assets" if absolute_paths else application_dir
    static_dir = asset_root / "static"
    static_dir.mkdir(parents=True)
    template_dir = asset_root / "templates"
    template_dir.mkdir()
    media_dir = asset_root / "uploads"
    db_path = asset_root / "application.db"
    static_path = static_dir if absolute_paths else Path("static")
    static_options = {
        "list": [static_path],
        "tuple": (static_path,),
        "string": str(static_path),
        "path": static_path,
    }
    monkeypatch.chdir(tmp_path)
    app = SpiderwebRouter(
        base_dir=application_dir,
        db=str(db_path) if absolute_paths else "application.db",
        templates_dirs=[template_dir if absolute_paths else "templates"],
        staticfiles_dirs=static_options[static_kind],
        media_dir=media_dir if absolute_paths else "uploads",
    )
    try:
        assert app.templates_dirs == [template_dir]
        assert app.staticfiles_dirs == [static_dir]
        assert app.media_dir == media_dir
        assert media_dir.is_dir()
        assert Path(app.db_engine.url.database) == db_path
        assert not db_path.exists()
        app.create_tables()
        assert db_path.is_file()
    finally:
        app.db_engine.dispose()


def test_database_urls_and_engines_are_not_rebased(tmp_path, monkeypatch):
    application_dir = tmp_path / "application"
    application_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    engine_app = SpiderwebRouter(base_dir=application_dir, db=engine)
    url_app = SpiderwebRouter(base_dir=application_dir, db="sqlite:///url.db")
    try:
        assert engine_app.db_engine is engine
        assert str(url_app.db_engine.url) == "sqlite:///url.db"
        assert not (tmp_path / "url.db").exists()
        url_app.create_tables()
        assert (tmp_path / "url.db").is_file()
        assert not (application_dir / "url.db").exists()
    finally:
        engine_app.db_engine.dispose()
        url_app.db_engine.dispose()


def test_existing_database_is_not_moved(tmp_path):
    old_root = tmp_path / "old"
    old_root.mkdir()
    new_root = tmp_path / "new"
    new_root.mkdir()
    old_database = old_root / "spiderweb.db"
    engine = create_engine(f"sqlite:///{old_database}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE preserved (value TEXT)"))
        connection.execute(text("INSERT INTO preserved VALUES ('original')"))
    engine.dispose()
    app = SpiderwebRouter(base_dir=new_root, db=str(old_database))
    try:
        with app.db_engine.connect() as connection:
            assert (
                connection.execute(text("SELECT value FROM preserved")).scalar()
                == "original"
            )
        assert old_database.is_file()
        assert not (new_root / "spiderweb.db").exists()
    finally:
        app.db_engine.dispose()


@pytest.fixture(params=[False, True], ids=["default-root", "explicit-root"])
def rooted_app(tmp_path, monkeypatch, request):
    application_dir = tmp_path / "nested" / "application"
    application_dir.mkdir(parents=True)
    static_dir = application_dir / "static"
    static_dir.mkdir()
    (static_dir / "asset.txt").write_text("static asset")
    template_dir = application_dir / "templates"
    template_dir.mkdir()
    (template_dir / "page.html").write_text("Hello {{ name }}")
    monkeypatch.chdir(tmp_path if request.param else application_dir)
    options = {"base_dir": application_dir} if request.param else {}
    app = SpiderwebRouter(
        **options,
        staticfiles_dirs=["static"],
        templates_dirs=["templates"],
        media_dir="uploads",
        debug=True,
    )

    @app.route("/")
    def index(view_request):
        return TemplateResponse(
            view_request, "page.html", context={"name": "Spiderweb"}
        )

    @app.route("/upload", allowed_methods=["POST"])
    def upload(view_request):
        saved = view_request.FILES["file"].save()
        return HttpResponse(str(saved))

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)
    try:
        yield app
    finally:
        app.db_engine.dispose()


def test_wsgi_paths_survive_working_directory_changes(rooted_app):
    with httpx.Client(
        transport=httpx.WSGITransport(app=rooted_app), base_url="http://testserver"
    ) as client:
        page = client.get("/")
        asset = client.get("/static/asset.txt")
        upload = client.post("/upload", files={"file": ("upload.txt", b"uploaded")})
    assert page.status_code == 200
    assert page.text == "Hello Spiderweb"
    assert asset.status_code == 200
    assert asset.text == "static asset"
    assert upload.status_code == 200
    saved = rooted_app.BASE_DIR / "uploads" / "upload.txt"
    assert upload.text == str(saved)
    assert saved.read_bytes() == b"uploaded"


@pytest.mark.asyncio
async def test_asgi_paths_survive_working_directory_changes(rooted_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=rooted_app.asgi_app),
        base_url="http://testserver",
    ) as client:
        page = await client.get("/")
        asset = await client.get("/static/asset.txt")
        upload = await client.post(
            "/upload", files={"file": ("upload.txt", b"uploaded")}
        )
    assert page.status_code == 200
    assert page.text == "Hello Spiderweb"
    assert asset.status_code == 200
    assert asset.text == "static asset"
    assert upload.status_code == 200
    saved = rooted_app.BASE_DIR / "uploads" / "upload.txt"
    assert upload.text == str(saved)
    assert saved.read_bytes() == b"uploaded"


def test_upload_storage_uses_anchored_media_directory(rooted_app):
    part = SimpleNamespace(
        filename="direct.txt",
        content_type="text/plain",
        size=4,
        name="file",
        charset="utf-8",
        headerlist=[],
        memfile_limit=1024,
        buffer_size=1024,
        file=BytesIO(b"data"),
        save_as=lambda path: Path(path).write_bytes(b"data"),
    )
    saved = MediaFile(rooted_app, part).save()
    assert saved == rooted_app.BASE_DIR / "uploads" / "direct.txt"
    assert saved.read_bytes() == b"data"
